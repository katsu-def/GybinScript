#!/usr/bin/env python3

# (C) 2025 - 2026 Kātsu D. <jensaki152@gmail.com>

from __future__ import annotations
# ALL:
# Este es el motor del lenguaje.
# He aquí la memoria, errores, valores de usuario, evaluacion AST,
# ejecucion de bloques y carga de modulos.
# La configuracion compartida viene de `runtime.py`.
# Las funciones nativas de archivos vienen de `native_io.py`.
# Las utilidades puras de sintaxis vienen de `source_tools.py`.
# `Parser.py` es el entrypoint de consola y llama a este motor.
# La compilacion a ejecutable queda aislada en `compiler.py`.
#
# Sistema de punteros (`$$target` -> clase `Pointer`, ver mas abajo):
# `$$target` es la UNICA forma de obtener una referencia a una variable,
# constante, funcion o clase sin ejecutarla/copiar su contenido; referenciar
# una funcion/clase por su nombre solo (sin `$$`, sin parentesis de llamada)
# ahora es un error (ver evaluate_expression). Un Pointer expone `.call`,
# `.value`, `.name`, `.is_callable`, `.is_mutable`, `.size` y `.ref` en vez
# de filtrar el objeto interno (FunctionDefinition/ClassDefinition) o su
# contenido de bloque. Asignar con `$nombre = valor` sobre un slot que ya
# contiene un Pointer desreferencia (muta el objetivo); `$$nombre = valor`
# sigue re-asignando el slot en si (para re-apuntar el puntero). La
# anotacion de tipo "ptr" (ver runtime/source_tools) exige que el valor sea
# un Pointer. Los objetivos marcados `#reserved` nunca pueden mutarse via
# puntero, sin importar quien llame.

import ast
import builtins
import os
import re
import struct
import sys
import threading
import time
from collections import deque
import importlib.util
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from Core.compiler import compile_to_executable
from Core.foreign import NATIVE_EXTENSIONS, load_foreign_module, set_blocking_runner
from Core.native_io import BUILTIN_FUNCTIONS, read_file, read_lines
from Core.runtime import (
    EXTFILE,
    MAX_MEMORY_SLOTS,
    PTR_KIND_KEYWORDS,
    SUPPORTED_IMPORT_EXTS,
    TYPE_MAP,
    Value,
    find_libs_dir,
    get_resource_path,
    keys,
)
from Core.source_tools import (
    is_blank,
    is_comment,
    parse_annotation,
    parse_annotation_legacy,
    parse_class_header,
    parse_constant_declaration,
    parse_event_header,
    parse_for_header,
    parse_function_header,
    parse_variable_declaration,
    remove_comments,
    replace_pointer_syntax,
    split_call_arguments,
    is_escaped_at,
    strip_comments,
)


@dataclass
class MemorySlot:
    name: str
    type_name: str
    value: Value
    immutable: bool = False
    max_size: int | None = None
    element_type: str | None = None
    is_ready: bool = False
    previous_value: Value = None
    allowed_types: list[str] | None = None  # Multi-type support: list of allowed types
    used_types: set[str] | None = None  # Track which types are actually used
    accessed: bool = False           # True once the symbol is read (not just written)
    defined_line: int | None = None  # Source line where this slot was first declared
    assign_count: int = 0            # Number of times the value has been re-assigned
    is_reserved: bool = False        # True if declared with #reserved (private to the class)
    mutable_via_pointer: bool = False  # True if declared with #inmutable: acts like a const for
                                        # direct `$name = ...` assignment (immutable=True enforces
                                        # that), but a pointer's .set()/.value= is still allowed
                                        # through — see Pointer.set()/_kind() and assign().
    inmutable_pending: bool = False    # True for a #inmutable slot that was declared with NULL:
                                        # stays freely writable (direct assignment included, not
                                        # just through a pointer) until the first time it's set to
                                        # a non-NULL value — at that point assign() locks it
                                        # (immutable=True, inmutable_pending=False) for good. Lets
                                        # an #inmutable variable wait on a value that loads from
                                        # somewhere else without needing pointer gymnastics just to
                                        # set it that one first time.


class MemoryError(Exception):
    pass


class ReturnSignal(Exception):
    def __init__(self, value: Value) -> None:
        self.value = value


class BreakSignal(Exception):
    pass


class ContinueSignal(Exception):
    pass


class LoopSignal(Exception):
    """Raised by 'loop' keyword to restart the current while/for iteration from the top."""
    pass

class Interrupt(Exception):
    pass


class GybinError(Exception):
    """Common base for every GybinScript-*feature*-specific error below (EventError,
    PointerError, BitWidthError) — as opposed to the plain Python exceptions
    (NameError, TypeError, ValueError, ...) already raised throughout this file for
    ordinary mistakes (undeclared variable, wrong argument count, ...). Lets a script
    catch `except GybinError -> e` to mean specifically "something about an event,
    pointer, or bit-width-typed value went wrong", without also swallowing every
    other kind of error the same broad `except TypeError`/`except ValueError` would.
    Each subclass below still also inherits the closest matching plain Python type
    (TypeError/ValueError), so an existing `except TypeError -> e` written before
    these subclasses existed keeps catching exactly what it always caught."""


class EventError(GybinError, TypeError):
    """`.connect()`/`.disconnect()`/`.reconnect()` called with something other than a
    `$$function_name` pointer, or with a pointer to something that isn't callable."""


class PointerError(GybinError, TypeError):
    """Pointer (`$$target`) misuse: assigning through a pointer to a function, class,
    constant, or `#reserved` name; calling a pointer to something not callable;
    constructing a pointer with neither a target expression nor a raw address."""


class BitWidthError(GybinError, ValueError):
    """`int[N]`/`float[N]` misuse: a value that doesn't fit the declared bit width
    (overflow), or an implicit int<->float coercion across two DIFFERENT declared
    widths (e.g. assigning a float[32] into an int[64] slot with no explicit convert)."""


class ParserError(Exception):
    def __init__(self, message: str, file_path: Path | None = None, line: int | None = None, column: int | None = None, original: Exception | None = None) -> None:
        self.file_path = file_path
        self.line = line
        self.column = column
        self.original = original
        super().__init__(message)

    def __str__(self) -> str:
        location = ""
        if self.file_path is not None:
            location = str(self.file_path)
        if self.line is not None:
            location += f":{self.line}"
        if self.column is not None:
            location += f":{self.column}"
        if location:
            return f"{location}: {self.args[0]}"
        return self.args[0]


def _guess_error_column(line: str) -> int:
    stripped = line.lstrip(" \t")
    if not stripped:
        return 1
    return line.index(stripped) + 1


def print_warning(message: str, file_path: Path | None = None, line: int | None = None) -> None:
    """Print a warning message following parser format. Shown in yellow when stderr is
    an interactive terminal (same isatty() guard as format_error_display(), so a
    redirected/piped run never gets raw escape codes in its output)."""
    if not WARNINGS:
        return
    location = ""
    if file_path is not None:
        location = str(file_path)
    if line is not None:
        location += f":{line}"
    text = f"Warning: {location}: {message}" if location else f"Warning: {message}"
    if sys.stderr.isatty():
        text = f"{_ANSI_YELLOW}{text}{_ANSI_RESET}"
    print(text, file=sys.stderr)


def _wrap_parser_error(exc: Exception, file_path: Path | None = None, line: int | None = None, column: int | None = None) -> ParserError:
    if isinstance(exc, ParserError):
        return exc
    message = str(exc) or type(exc).__name__
    if isinstance(exc, SyntaxError) and getattr(exc, "offset", None) is not None:
        column = column or exc.offset
    if column is None:
        column = 1
    return ParserError(message, file_path=file_path, line=line, column=column, original=exc)


# Control-flow signals `return`/`break`/`continue`/`loop` use ordinary Python
# exceptions internally (see ReturnSignal/BreakSignal/ContinueSignal/LoopSignal above),
# which makes them `Exception` subclasses like any real error. A `try`/`catch` must
# never intercept these — a `return` written inside a `try` block should still return,
# not get silently swallowed and treated as an error the `catch` suppressed.
_CONTROL_FLOW_SIGNALS = (ReturnSignal, BreakSignal, ContinueSignal, LoopSignal)


def _underlying_error(exc: Exception) -> Exception:
    """The real error a wrapped ParserError carries (see process_source_lines, which
    wraps every statement-level exception into one, tagging file/line/column), for
    error-type matching and reporting. Anything not a ParserError is already the
    real thing (e.g. a raw exception surfaced before it reached that wrapping point)."""
    if isinstance(exc, ParserError) and exc.original is not None:
        return exc.original
    return exc


def _error_type_name(exc: Exception) -> str:
    """The GBN-facing name for an error's type — just the underlying Python
    exception class's own name (NameError, ValueError, TypeError, ...), so the
    names already used throughout this file to raise real errors ARE the names a
    script matches against in `except SomeType -> e` and sees printed for an
    uncaught error, with no separate name mapping to keep in sync."""
    return type(_underlying_error(exc)).__name__


_CUSTOM_ERROR_TYPES: dict[str, type[BaseException]] = {
    "GybinError": GybinError,
    "EventError": EventError,
    "PointerError": PointerError,
    "BitWidthError": BitWidthError,
}


def _error_type_matches(exc: Exception, requested_name: str) -> bool:
    """True if `exc` (a possibly-ParserError-wrapped exception) should be caught by
    an `except requested_name -> ...` / `catch requested_name -> ...` clause.
    `requested_name` is resolved first against GybinScript's own feature-specific
    error classes (GybinError/EventError/PointerError/BitWidthError — not in Python's
    `builtins`, so they need their own lookup here), then against Python's own builtin
    exception hierarchy (e.g. `except LookupError` catches both IndexError and
    KeyError, since both are real subclasses of LookupError) — not just an exact name
    match — so catching a whole family of errors works the same way it does in Python
    itself. A name that isn't a recognized type either way falls back to a plain name
    comparison instead of raising, so an unrecognized/typo'd type name just never
    matches rather than crashing the catch machinery itself.
    """
    real = _underlying_error(exc)
    candidate = _CUSTOM_ERROR_TYPES.get(requested_name) or getattr(builtins, requested_name, None)
    if isinstance(candidate, type) and issubclass(candidate, BaseException):
        return isinstance(real, candidate)
    return type(real).__name__ == requested_name


def format_error(exc: Exception) -> str:
    """The top-level message shown for an uncaught error — e.g.
    'NameError: script.gbn:12:3: Variable not declared: x' — using the real error's
    own type name instead of the generic word 'Error', so which of GybinScript's
    error classes actually happened is visible at a glance, not just that
    *something* went wrong. `str(exc)` still carries the file:line:column prefix
    when `exc` is the usual ParserError wrapper (see ParserError.__str__).

    Deliberately PLAIN (no color/ANSI codes) — this is also what `catch -> e` stores
    into the script's own variable (see execute_try_block), and a caught error is
    exactly the kind of string a script might print, write to a file, or compare
    against; escape codes have no business leaking into that. Use
    format_error_display() instead for anything meant for a human reading the
    terminal directly (the uncaught-error path in Gybin.py).
    """
    return f"{_error_type_name(exc)}: {exc}"


_ANSI_RESET = "\033[0m"
_ANSI_UNDERLINE = "\033[4m"
_ANSI_RED = "\033[31m"
_ANSI_YELLOW = "\033[33m"

# Palette used for error TYPE NAMES specifically — red and yellow are deliberately
# excluded here: red is reserved for the error MESSAGE itself, yellow for warnings,
# so a type name is never visually confused with either.
_ERROR_TYPE_PALETTE: tuple[str, ...] = (
    "\033[36m",    # cyan
    "\033[35m",    # magenta
    "\033[34m",    # blue
    "\033[32m",    # green
    "\033[96m",    # bright cyan
    "\033[95m",    # bright magenta
    "\033[94m",    # bright blue
    "\033[92m",    # bright green
    "\033[37m",    # white
    "\033[97m",    # bright white
)

# Hand-picked for the error types this interpreter actually raises on purpose (see
# the §14 table in the README) — chosen so related types read as related (IndexError/
# KeyError/LookupError share a color family; the three GybinScript-specific types
# under GybinError share another). Anything NOT listed here — any other builtin
# Python exception type that ends up surfacing — still gets a color, just picked
# deterministically from _ERROR_TYPE_PALETTE by _error_type_color() below, rather
# than left uncolored.
_ERROR_TYPE_COLORS: dict[str, str] = {
    "NameError": "\033[96m",       # bright cyan
    "TypeError": "\033[95m",       # bright magenta
    "ValueError": "\033[94m",      # bright blue
    "SyntaxError": "\033[32m",     # green
    "AttributeError": "\033[35m",  # magenta
    "IndexError": "\033[34m",      # blue
    "KeyError": "\033[34m",        # blue
    "LookupError": "\033[34m",     # blue
    "GybinError": "\033[92m",      # bright green
    "EventError": "\033[92m",      # bright green
    "PointerError": "\033[92m",    # bright green
    "BitWidthError": "\033[92m",   # bright green
}


def _error_type_color(type_name: str) -> str:
    """ANSI color for an error type name: the curated table above for the types this
    interpreter is actually designed to raise, or — for anything else — a color
    picked deterministically (a stable character-sum, NOT Python's hash(), which is
    randomized per-process for strings) from the same palette, so an uncommon error
    type still gets a consistent, distinct-looking color across runs rather than no
    color at all."""
    known = _ERROR_TYPE_COLORS.get(type_name)
    if known is not None:
        return known
    index = sum(ord(c) for c in type_name) % len(_ERROR_TYPE_PALETTE)
    return _ERROR_TYPE_PALETTE[index]


def format_error_display(exc: Exception) -> str:
    """Colorized counterpart to format_error(), for a human reading the terminal
    directly: the TYPE NAME in a color specific to that type (_error_type_color),
    the FILE:LINE:COLUMN underlined, and the MESSAGE itself in red. Falls back to
    plain format_error() when stderr isn't an interactive terminal (redirected to a
    file, piped, ...) so escape codes never pollute a log."""
    if not sys.stderr.isatty():
        return format_error(exc)

    type_name = _error_type_name(exc)
    color = _error_type_color(type_name)

    if isinstance(exc, ParserError):
        location = ""
        if exc.file_path is not None:
            location = str(exc.file_path)
        if exc.line is not None:
            location += f":{exc.line}"
        if exc.column is not None:
            location += f":{exc.column}"
        message = str(exc.args[0]) if exc.args else ""
    else:
        location = ""
        message = str(exc)

    pieces = [f"{color}{type_name}{_ANSI_RESET}:"]
    if location:
        pieces.append(f"{_ANSI_UNDERLINE}{location}{_ANSI_RESET}:")
    pieces.append(f"{_ANSI_RED}{message}{_ANSI_RESET}")
    return " ".join(pieces)


def parse_catch_header(header: str) -> tuple[list[str], str | None]:
    """Parse a `catch`/`except` header line into (error_type_names, capture_var).

    Accepted forms (the bare keyword alone, or followed by any combination of a
    comma-separated type list and a `-> name` capture clause). Each error type is
    written as a POINTER (`$$TypeName`) — the same `$$name` convention used
    everywhere else in the language to mean "this name itself", never its value —
    so a type name here can never collide with an ordinary variable/function of the
    same name in scope, and reads consistently with `event.connect($$handler)`,
    `free($$x)`, etc.:
      catch                                         -> ([], None)            -- suppresses everything
      catch -> e                                    -> ([], "e")             -- suppresses everything, captures it
      except $$ValueError                           -> (["ValueError"], None)
      except $$SyntaxError, $$ValueError -> e       -> (["SyntaxError", "ValueError"], "e")

    An empty type list means "suppress every error type" (the original, untyped
    behavior) — only a non-empty list restricts what gets caught.
    """
    rest = header.strip()
    for keyword in ("except", "catch"):
        if rest == keyword:
            rest = ""
            break
        if rest.startswith(keyword + " "):
            rest = rest[len(keyword):].strip()
            break
    capture_var: str | None = None
    if "->" in rest:
        types_part, _, var_part = rest.partition("->")
        capture_var = var_part.strip() or None
        rest = types_part.strip()
    error_types_raw = [t.strip() for t in rest.split(",") if t.strip()] if rest else []
    error_types: list[str] = []
    for raw in error_types_raw:
        if not raw.startswith("$$"):
            raise SyntaxError(
                f"Invalid error type '{raw}' in catch/except: error types are given as a "
                f"pointer, e.g. 'except $$ValueError -> e' (found bare '{raw}', missing '$$')"
            )
        name = raw[2:].strip()
        if not name:
            raise SyntaxError("Invalid error type '$$' in catch/except: missing a type name after '$$'")
        error_types.append(name)
    return error_types, capture_var


# int[N] / float[N] (see source_tools.parse_annotation): the declared bit width
# reuses the same `max_size` slot field that str[N]/array[T][N]/dict[V][N] use for
# a count — for numeric types it means "range/precision this value must fit in"
# instead. Ranges are signed two's-complement, matching how every other language
# that offers explicit-width integers defines them.
_INT_BIT_RANGES: dict[int, tuple[int, int]] = {
    bits: (-(2 ** (bits - 1)), 2 ** (bits - 1) - 1) for bits in (8, 16, 32, 64)
}
# float[N] widths map onto IEEE-754 half/single/double precision — exactly the
# formats Python's own `struct` module already knows how to pack ('e'/'f'/'d'),
# so overflow (magnitude too large to represent) is detected for free instead of
# hand-rolling exponent-range math.
_FLOAT_STRUCT_CODE: dict[int, str] = {16: "e", 32: "f", 64: "d"}


def _smallest_int_bits_for(value: int) -> int | None:
    """Smallest supported int[N] width that can hold `value`, or None if it doesn't
    fit even int[64] — used only to build a helpful error message."""
    for bits in (8, 16, 32, 64):
        low, high = _INT_BIT_RANGES[bits]
        if low <= value <= high:
            return bits
    return None


def _effective_numeric_bits(max_size: int | None) -> int:
    """int[N]/float[N] declared bit width, or the language's implicit default (64)
    when no width was given — used on both sides of an int<->float coercion so the
    comparison always has a concrete number to compare, never None vs None."""
    return max_size if max_size is not None else 64


class MemoryManager:
    def __init__(self, parent: MemoryManager | None = None, max_slots: int = MAX_MEMORY_SLOTS) -> None:
        self.parent = parent
        self.max_slots = max_slots
        self._slots: dict[str, MemorySlot] = {}

    def allocate(self, name: str, type_name: str, value: Value, immutable: bool = False, max_size: int | None = None, element_type: str | None = None, is_ready: bool = False, defined_line: int | None = None, is_reserved: bool = False, source_bits: int | None = None, mutable_via_pointer: bool = False, inmutable_pending: bool = False) -> None:
        if len(self._slots) >= self.max_slots and name not in self._slots:
            raise MemoryError("Memory limit reached")

        if name in self._slots and not is_ready:
            raise NameError(f"Variable already declared: {name}")

        normalized_type = self._validate_type_name(type_name)

        # `ptr` accepts a bare integer literal (hex or decimal, e.g. `0x7fff5fbff80c`) as a
        # raw memory address — see Pointer(raw_address=...). This wraps it in the same
        # Pointer interface a named `$$target` reference uses, but with no backing script
        # value: only .ref/.name/.is_callable/.is_mutable are meaningful for it, and
        # .value/.set()/.call() raise a clear error rather than attempting to actually
        # dereference an arbitrary process address (unsafe and not something a tree-walking
        # interpreter can do without ctypes-level risk — deliberately not implemented).
        if normalized_type == "ptr" and isinstance(value, int) and not isinstance(value, bool) and not isinstance(value, Pointer):
            value = Pointer(raw_address=value)

        # Track multi-type info for later warning analysis
        allowed_types = None
        if "," in normalized_type:
            allowed_types = [t.strip() for t in normalized_type.split(",")]

        # Intentar coerción automática entre int y float cuando el tipo objetivo lo permite.
        # This must run BEFORE _validate_size(): for int[N]/float[N] the size check needs
        # to see the final, coerced value (e.g. `var x: int[8] = 200.0` should be range-
        # checked as the int 200, not skipped because it was still a float at this point).
        #
        # This coercion only fires across matching bit widths: the target's declared
        # width (int[N]/float[N], or the implicit 64 if unannotated) must equal the
        # source's own declared width (also 64 if the source isn't itself a declared
        # int/float variable — e.g. a literal or a computed expression). A mismatch is
        # a hard error here, never a silent narrowing/widening.
        if "," not in normalized_type:
            if normalized_type == "int" and isinstance(value, float):
                target_bits = _effective_numeric_bits(max_size)
                source_eff_bits = _effective_numeric_bits(source_bits)
                if target_bits != source_eff_bits:
                    raise BitWidthError(
                        f"Cannot implicitly convert a {source_eff_bits}-bit float to int[{target_bits}] "
                        f"for '{name}': bit widths differ (use matching widths, e.g. int[{source_eff_bits}], "
                        f"or convert explicitly)."
                    )
                if value.is_integer():
                    value = int(value)
                else:
                    raise BitWidthError(f"Cannot assign float with fractional part to {name}: {normalized_type}")
            if normalized_type == "float" and isinstance(value, int):
                target_bits = _effective_numeric_bits(max_size)
                source_eff_bits = _effective_numeric_bits(source_bits)
                if target_bits != source_eff_bits:
                    raise BitWidthError(
                        f"Cannot implicitly convert a {source_eff_bits}-bit int to float[{target_bits}] "
                        f"for '{name}': bit widths differ (use matching widths, e.g. float[{source_eff_bits}], "
                        f"or convert explicitly)."
                    )
                value = float(value)

        if max_size is not None:
            self._validate_size(normalized_type, value, max_size)

        if not self._type_matches(normalized_type, value) and normalized_type != "any":
            raise TypeError(f"Cannot assign {type(value).__name__} a {name}: {normalized_type}")

        if element_type is not None:
            self._validate_element_type_spec(element_type)
            self._validate_element_types(normalized_type, value, element_type)

        # Track the type that is actually used (defer infer_type call to avoid circular dependency)
        used_types = set()
        if value is not None and hasattr(value, '__class__') and value.__class__.__name__ not in ('builtin_function_or_method', 'method'):
            try:
                # Only infer type if infer_type is available (it's defined later in the module)
                if 'infer_type' in globals():
                    used_types = {infer_type(value)}
            except Exception:
                # BUGFIX (reported by Katsuo, confirmed by regression test below): this was
                # a bare `except:`, which — unlike `except Exception:` — also catches
                # BaseException subclasses like SystemExit and KeyboardInterrupt. Since
                # this runs inside allocate(), called for essentially every `var`/`const`
                # and every function return value, a bare `except:` anywhere in that path
                # silently swallowed `$exit()`/`$_sys_exit()` (sys.exit() raises SystemExit)
                # the instant it propagated up through whatever allocate() call happened to
                # be next on the stack — the program just kept running as if exit() had
                # never been called, with no error, no trace, nothing. `except Exception:`
                # still catches anything infer_type() could legitimately raise here, without
                # ever intercepting a real exit or a Ctrl+C.
                used_types = set()

        self._slots[name] = MemorySlot(name=name,type_name=normalized_type, value=value, immutable=immutable, max_size=max_size, element_type=element_type, is_ready=is_ready, previous_value=value, allowed_types=allowed_types, used_types=used_types, defined_line=defined_line, is_reserved=is_reserved, mutable_via_pointer=mutable_via_pointer, inmutable_pending=inmutable_pending)

        # Suspicious conversion warning
        if globals().get("WARNINGS") and "," not in normalized_type and value is not None:
            declared = normalized_type
            actual = infer_type(value) if 'infer_type' in globals() else None
            # Only compare against primitive declared types: class-name/enum-name
            # annotations are validated precisely via _type_matches/_validate_class_annotation,
            # and their runtime representation (dict/int) never matches the declared name itself.
            if actual and declared in TYPE_MAP and declared != "any" and actual != declared:
                # int->float coercion is intentional and silent; report others
                if not (declared == "float" and actual == "int"):
                    print_warning(
                        f"'{name}' declared as '{declared}' but initial value is '{actual}'",
                        line=defined_line,
                    )

    def assign(self, name: str, value: Value, type_name: str | None = None, bypass_type_check: bool = False, source_bits: int | None = None) -> None:
        if name in self._slots:
            slot = self._slots[name]
            if slot.immutable:
                # #inmutable variables behave like a const for direct assignment, but are
                # allowed through when the write is coming from a pointer (bypass_type_check
                # is only ever set by Pointer.set()) — a true `const` never allows this.
                if not (bypass_type_check and slot.mutable_via_pointer):
                    if slot.mutable_via_pointer:
                        raise TypeError(f"'{name}' is #inmutable: cannot be reassigned directly (only through a pointer)")
                    raise TypeError(f"Immutable constant: {name}")
            elif slot.inmutable_pending and value is not None:
                # A #inmutable slot declared with NULL stays freely writable (this direct
                # path included) until its first non-NULL value — this IS that first real
                # value, so lock it now, same as if it had been declared #inmutable with a
                # real value from the start. Reassigning NULL -> NULL below doesn't reach
                # here (value is None), so it stays pending/writable until something real
                # actually arrives.
                slot.immutable = True
                slot.inmutable_pending = False
            target_type = type_name or slot.type_name
            normalized_type = self._validate_type_name(target_type)

            # See allocate() for the rationale: a bare int assigned to a `ptr`-typed slot
            # is treated as a raw memory address, not a type mismatch.
            if normalized_type == "ptr" and isinstance(value, int) and not isinstance(value, bool) and not isinstance(value, Pointer):
                value = Pointer(raw_address=value)

            # Track the type being used for this variable
            if slot.used_types is None:
                slot.used_types = set()
            actual_type = infer_type(value)
            slot.used_types.add(actual_type)

            # Suspicious conversion warning
            if globals().get("WARNINGS") and "," not in normalized_type and value is not None:
                declared = slot.type_name
                if declared in TYPE_MAP and declared != "any" and actual_type != declared:
                    if not (declared == "float" and actual_type == "int"):
                        print_warning(
                            f"Suspicious assignment to '{name}': declared '{declared}', assigning '{actual_type}'",
                            line=slot.defined_line,
                        )

            # Too-many-types warning (multi-type vars)
            if globals().get("WARNINGS") and slot.allowed_types and len(slot.used_types) > 3:
                print_warning(
                    f"'{name}' has been assigned {len(slot.used_types)} different types "
                    f"({', '.join(sorted(slot.used_types))}); consider splitting into separate variables",
                    line=slot.defined_line,
                )

            # `bypass_type_check` is set exclusively by Pointer.set()/`.value` assignment: an
            # indirect write through a captured reference is allowed to carry ANY value type,
            # unlike a normal `$name = value` assignment (which keeps enforcing the declared
            # type strictly, below). Instead of silently swallowing the mismatch, it's reported
            # as a warning so the mismatch is still visible when running with --w.
            if bypass_type_check:
                if "," not in normalized_type:
                    if normalized_type == "int" and isinstance(value, float):
                        if not value.is_integer():
                            print_warning(
                                f"Assigned float with fractional part to '{name}' (declared '{slot.type_name}') "
                                f"through a pointer; a direct assignment would raise TypeError",
                                line=slot.defined_line,
                            )
                        else:
                            target_bits = _effective_numeric_bits(slot.max_size)
                            source_eff_bits = _effective_numeric_bits(source_bits)
                            if target_bits != source_eff_bits:
                                # Bit widths differ: same rule as a direct assignment, but through
                                # a pointer it's a warning, not a TypeError — the float is left as-is
                                # (never silently coerced to int here) so the value stored still
                                # matches what was actually written.
                                print_warning(
                                    f"Assigned a {source_eff_bits}-bit float to '{name}' (declared "
                                    f"'int[{target_bits}]') through a pointer; a direct assignment would "
                                    f"raise TypeError (bit widths differ)",
                                    line=slot.defined_line,
                                )
                    elif normalized_type == "float" and isinstance(value, int):
                        target_bits = _effective_numeric_bits(slot.max_size)
                        source_eff_bits = _effective_numeric_bits(source_bits)
                        if target_bits == source_eff_bits:
                            value = float(value)
                        else:
                            print_warning(
                                f"Assigned a {source_eff_bits}-bit int to '{name}' (declared "
                                f"'float[{target_bits}]') through a pointer; a direct assignment would "
                                f"raise TypeError (bit widths differ)",
                                line=slot.defined_line,
                            )
                if not self._type_matches(normalized_type, value):
                    print_warning(
                        f"Assigned {type(value).__name__} to '{name}' (declared '{slot.type_name}') through a "
                        f"pointer; a direct assignment would raise TypeError",
                        line=slot.defined_line,
                    )
                if slot.max_size is not None:
                    try:
                        self._validate_size(normalized_type, value, slot.max_size)
                    except ValueError as exc:
                        print_warning(
                            f"{exc} (allowed through a pointer; a direct assignment would raise ValueError)",
                            line=slot.defined_line,
                        )
                if slot.element_type is not None:
                    self._validate_element_type_spec(slot.element_type)
                    try:
                        self._validate_element_types(normalized_type, value, slot.element_type)
                    except TypeError as exc:
                        print_warning(
                            f"{exc} (allowed through a pointer; a direct assignment would raise TypeError)",
                            line=slot.defined_line,
                        )
            else:
                # Intentar coerción automática entre int y float para asignaciones. Same
                # bit-width-matching rule as allocate() (see comment there): a mismatch
                # between the target's declared width and the source's own declared width
                # (both default to 64 when unspecified) is a hard TypeError.
                if "," not in normalized_type:
                    if normalized_type == "int" and isinstance(value, float):
                        target_bits = _effective_numeric_bits(slot.max_size)
                        source_eff_bits = _effective_numeric_bits(source_bits)
                        if target_bits != source_eff_bits:
                            raise BitWidthError(
                                f"Cannot implicitly convert a {source_eff_bits}-bit float to "
                                f"int[{target_bits}] for '{name}': bit widths differ (use matching "
                                f"widths, e.g. int[{source_eff_bits}], or convert explicitly)."
                            )
                        if value.is_integer():
                            value = int(value)
                        else:
                            raise BitWidthError(f"Cannot assign float with fractional part to {name}: {slot.type_name}")
                    if normalized_type == "float" and isinstance(value, int):
                        target_bits = _effective_numeric_bits(slot.max_size)
                        source_eff_bits = _effective_numeric_bits(source_bits)
                        if target_bits != source_eff_bits:
                            raise BitWidthError(
                                f"Cannot implicitly convert a {source_eff_bits}-bit int to "
                                f"float[{target_bits}] for '{name}': bit widths differ (use matching "
                                f"widths, e.g. float[{source_eff_bits}], or convert explicitly)."
                            )
                        value = float(value)
                if not self._type_matches(normalized_type, value):
                    raise TypeError(
                        f"Cannot assign {type(value).__name__} a {name}: {slot.type_name}"
                    )

                if slot.max_size is not None:
                    self._validate_size(normalized_type, value, slot.max_size)

                if slot.element_type is not None:
                    self._validate_element_type_spec(slot.element_type)
                    self._validate_element_types(normalized_type, value, slot.element_type)

            # Optimización: No reasignar si el valor es idéntico
            if slot.previous_value != value:
                slot.value = value
                slot.previous_value = value
                slot.assign_count += 1

            return


        if self.parent is not None and self.parent.has(name):
            # Forward bypass_type_check/source_bits too — without this, a pointer to a
            # variable declared in an outer scope would silently lose the "warn instead
            # of error" leniency the moment the write crossed a scope boundary.
            self.parent.assign(name, value, type_name, bypass_type_check=bypass_type_check, source_bits=source_bits)
            return

        raise NameError(f"Variable not declared: {name}")

    def get(self, name: str) -> Value:
        if name in self._slots:
            self._slots[name].accessed = True
            return self._slots[name].value
        if self.parent is not None:
            return self.parent.get(name)
        raise NameError(f"Variable not declared: {name}")

    def has(self, name: str) -> bool:
        if name in self._slots:
            return True
        if self.parent is not None:
            return self.parent.has(name)
        return False

    def has_local(self, name: str) -> bool:
        return name in self._slots

    def get_slot(self, name: str) -> "MemorySlot | None":
        """Walk the parent-scope chain and return the raw MemorySlot (not just its
        value) for `name`, or None if it isn't declared anywhere visible. Used to
        look up a source variable's own declared int[N]/float[N] width for the
        coercion-matching rule in allocate()/assign() — get()/has() only expose the
        value, not the slot metadata."""
        if name in self._slots:
            return self._slots[name]
        if self.parent is not None:
            return self.parent.get_slot(name)
        return None

    def release(self, name: str) -> None:
        if name in self._slots:
            del self._slots[name]

    def release_block_variables(self, block_var_names: set[str]) -> None:
        """Release a set of local block variables on block exit."""
        for var_name in block_var_names:
            self.release(var_name)

    def _validate_type_name(self, type_name: str) -> str:
        # Preserve case for class-name annotations (class names are case-sensitive identifiers);
        # everything else is normalized to lowercase as before.
        raw = type_name.strip()
        normalized_type = raw.lower()
        # Allow empty/unspecified type (treat as 'any' until a value or explicit type is set)
        if normalized_type == "":
            return "any"
        # "ptr": pseudo-primitive that only accepts Pointer instances (see Pointer class).
        # Not in TYPE_MAP (Pointer lives in this module, TYPE_MAP in runtime.py), so it's
        # special-cased here exactly like "any" is.
        if normalized_type == "ptr":
            return normalized_type
        # Support multi-type: "int,str,float" (also accepts "ptr" as one of the options)
        if "," in normalized_type:
            types_list = [t.strip() for t in normalized_type.split(",")]
            for t in types_list:
                if t not in TYPE_MAP and t != "ptr":
                    raise TypeError(f"Unsupported type in multi-type: {t}")
            return normalized_type
        if normalized_type in TYPE_MAP:
            return normalized_type
        # Not a primitive: treat as a class-name or enum-name annotation if a matching
        # definition is visible from this scope. Both keep their original casing.
        if self._lookup_class_definition(raw) is not None:
            return raw
        if self._lookup_enum_definition(raw) is not None:
            return raw
        raise TypeError(f"Unsupported type: {type_name}")

    def _lookup_class_definition(self, name: str) -> "ClassDefinition | None":
        mgr: MemoryManager | None = self
        while mgr is not None:
            if name in mgr._slots:
                candidate = mgr._slots[name].value
                if isinstance(candidate, ClassDefinition):
                    return candidate
                return None
            mgr = mgr.parent
        return None

    def _lookup_enum_definition(self, name: str) -> "EnumDefinition | None":
        mgr: MemoryManager | None = self
        while mgr is not None:
            if name in mgr._slots:
                candidate = mgr._slots[name].value
                if isinstance(candidate, EnumDefinition):
                    return candidate
                return None
            mgr = mgr.parent
        return None

    def _enum_value_matches(self, enum_name: str, value: Value) -> bool:
        """Enums are always represented as plain ints internally (see EnumDefinition).
        A value matches an enum-typed annotation when it is one of that enum's own
        declared members — not just any int — so mixing values between unrelated
        enums (or plain ints) is still caught. The implicit `.null` sentinel also
        counts as a match (e.g. `var x: items = items.null` is valid) even though it's
        excluded from iteration/`in` (see EnumDefinition.null_value)."""
        enum_def = self._lookup_enum_definition(enum_name)
        if enum_def is None:
            return False
        if isinstance(value, bool):  # bool is technically an int subclass in Python
            return False
        if not isinstance(value, int):
            return False
        return value == enum_def.null_value or value in enum_def.values.values()

    def _validate_element_type_spec(self, element_type: str) -> None:
        """Ensure every non-primitive name in an array/dict element-type annotation
        actually refers to a declared class or enum. Primitives and 'any' are already
        guaranteed valid by parse_annotation; this catches typos/undeclared names
        even when the container is empty (and so never reaches per-item validation)."""
        if element_type == "any":
            return
        if "||" in element_type:
            # A packed ptr[kinds][types] spec (see parse_annotation) — the kind half was
            # already validated against PTR_KIND_KEYWORDS at parse time; only the value-type
            # half can name a class/enum this module has no way to have checked yet.
            _, _, types_spec = element_type.partition("||")
            if not types_spec or types_spec == "any":
                return
            for spec in (t.strip() for t in types_spec.split(",")):
                if spec == "any" or spec == "ptr" or spec in TYPE_MAP:
                    continue
                if self._lookup_class_definition(spec) is None and self._lookup_enum_definition(spec) is None:
                    raise TypeError(f"Unknown type '{spec}' used in ptr[...][...] value-type annotation")
            return
        for spec in (t.strip() for t in element_type.split(",")):
            if spec == "any" or spec == "ptr" or spec in TYPE_MAP:
                continue
            if self._lookup_class_definition(spec) is None and self._lookup_enum_definition(spec) is None:
                raise TypeError(f"Unknown type '{spec}' used in array/dict element-type annotation")

    def _element_matches_spec(self, spec: str, item: Value) -> bool:
        """Resolve a single array/dict element-type spec — primitive, class name, or
        declared enum name — and check whether `item` satisfies it."""
        if spec == "any":
            return True
        if spec == "ptr":
            return isinstance(item, Pointer)
        if spec in TYPE_MAP:
            return isinstance(item, TYPE_MAP[spec])
        if self._lookup_enum_definition(spec) is not None:
            return self._enum_value_matches(spec, item)
        return self._instance_matches_class(item, spec)

    def _instance_matches_class(self, value: Value, class_name: str) -> bool:
        """Check value['__class__'] against class_name, walking up __parent__ for inheritance."""
        if not isinstance(value, dict) or "__class__" not in value:
            return False
        seen: set[str] = set()
        current = value.get("__class__")
        while current and current not in seen:
            if current == class_name:
                return True
            seen.add(current)
            parent_def = self._lookup_class_definition(current)
            current = parent_def.parent_class if parent_def else None
        return False

    def _type_matches(self, type_name: str, value: Value) -> bool:
        if type_name == "any":
            return True
        if value is None:
            return True
        # Support multi-type checking
        if "," in type_name:
            types_list = [t.strip() for t in type_name.split(",")]
            for t in types_list:
                if t == "any":
                    return True
                if t == "ptr":
                    if isinstance(value, Pointer):
                        return True
                elif t in TYPE_MAP:
                    if isinstance(value, TYPE_MAP[t]):
                        return True
                elif self._lookup_enum_definition(t) is not None:
                    if self._enum_value_matches(t, value):
                        return True
                elif self._instance_matches_class(value, t):
                    return True
            return False
        if type_name == "ptr":
            return isinstance(value, Pointer)
        if type_name in TYPE_MAP:
            return isinstance(value, TYPE_MAP[type_name])
        if self._lookup_enum_definition(type_name) is not None:
            return self._enum_value_matches(type_name, value)
        # Class-name annotation: value must be an instance of that class (or a subclass)
        return self._instance_matches_class(value, type_name)

    def _validate_size(self, type_name: str, value: Value, max_size: int) -> None:
        # Validate size based on the runtime value, not only on the declared type.
        if isinstance(value, str):
            if len(value) > max_size:
                raise ValueError(
                    f"String has {len(value)} characters but the declared limit is {max_size}. "
                    f"Use str[{len(value)}] or larger to fit this value."
                )
        elif isinstance(value, list):
            if len(value) > max_size:
                raise ValueError(
                    f"Array has {len(value)} elements but the declared limit is {max_size}. "
                    f"Use array[...][{len(value)}] or larger to fit this value."
                )
        elif isinstance(value, dict):
            if len(value) > max_size:
                raise ValueError(
                    f"Dict has {len(value)} entries but the declared limit is {max_size}. "
                    f"Use dict[...][{len(value)}] or larger to fit this value."
                )
        elif type_name == "int" and isinstance(value, int) and not isinstance(value, bool):
            # bool is technically an int subclass in Python; int[N]-annotated slots
            # never actually hold bools (that would be a "bool" declared type instead),
            # but guard anyway rather than mis-range-check a stray True/False.
            low, high = _INT_BIT_RANGES[max_size]
            if not (low <= value <= high):
                suggestion = _smallest_int_bits_for(value)
                hint = (
                    f"Use int[{suggestion}] or larger to fit this value."
                    if suggestion is not None
                    else "This value doesn't fit any supported int width (max is int[64])."
                )
                raise BitWidthError(
                    f"Value {value} does not fit in a signed {max_size}-bit int "
                    f"(range {low}..{high}). {hint}"
                )
        elif type_name == "float" and isinstance(value, float):
            fmt_code = _FLOAT_STRUCT_CODE[max_size]
            try:
                struct.pack(f"<{fmt_code}", value)
            except OverflowError:
                raise BitWidthError(
                    f"Value {value} is too large in magnitude for a {max_size}-bit float. "
                    f"Use float[64] (or a wider width) to fit this value."
                )

    def _class_definition_matches(self, class_def: "ClassDefinition", target_name: str) -> bool:
        """Like _instance_matches_class, but for the CLASS itself (e.g. a `ptr[class][X]`
        pointer's target) rather than an instance dict — walks class_def's own
        parent_class chain checking each ancestor's name against target_name."""
        seen: set[str] = set()
        current: ClassDefinition | None = class_def
        while current is not None and current.name not in seen:
            if current.name == target_name:
                return True
            seen.add(current.name)
            current = self._lookup_class_definition(current.parent_class) if current.parent_class else None
        return False

    def _validate_element_types(self, type_name: str, value: Value, element_type: str) -> None:
        """Valida los tipos de elementos dentro de arrays y diccionarios."""
        if value is None:
            return
        if type_name == "ptr":
            # A packed `ptr[kinds][types]` spec — see parse_annotation. `value` here is
            # the Pointer itself (not a container), so this doesn't fit the list/dict
            # branches below at all.
            if not isinstance(value, Pointer):
                return  # Plain `isinstance(value, Pointer)` is already enforced elsewhere
                # for every `ptr`-typed slot regardless of a [kinds][types] spec; nothing
                # further to check here if that's somehow not the case.
            kinds_spec, _, types_spec = element_type.partition("||")
            actual_kind = value._kind()
            if kinds_spec:
                allowed_kinds = {PTR_KIND_KEYWORDS[k] for k in kinds_spec.split(",")}
                if actual_kind not in allowed_kinds:
                    raise PointerError(
                        f"'{value.name}' is a pointer to a {actual_kind}, but this ptr[...] "
                        f"annotation only accepts a pointer to: {kinds_spec}"
                    )
            if types_spec and actual_kind in ("variable", "constant"):
                target_value = value.value
                if target_value is not None:
                    allowed_specs = [t.strip() for t in types_spec.split(",")]
                    if not any(self._element_matches_spec(spec, target_value) for spec in allowed_specs):
                        raise PointerError(
                            f"'{value.name}' holds a {type(target_value).__name__}, but this "
                            f"ptr[...][...] annotation requires one of: {types_spec}"
                        )
            elif types_spec and actual_kind == "class":
                # For a class-kind pointer, the second bracket isn't a "data type" (a
                # class doesn't hold one) — it's WHICH class(es) specifically are
                # accepted, matched by name or by extending one of them (same
                # inheritance walk _instance_matches_class does for instances, just
                # over the class itself rather than an instance's __class__ chain).
                target_class = value._raw()
                if isinstance(target_class, ClassDefinition):
                    allowed_specs = [t.strip() for t in types_spec.split(",")]
                    if not any(self._class_definition_matches(target_class, spec) for spec in allowed_specs):
                        raise PointerError(
                            f"'{value.name}' is class '{target_class.name}', but this "
                            f"ptr[class][...] annotation only accepts: {types_spec} "
                            f"(or a subclass of one of them)"
                        )
            return
        # Validate element types based on the runtime value structure.
        if isinstance(value, list):
            if element_type == "any":
                return
            allowed_specs = [t.strip() for t in element_type.split(",")]
            for index, item in enumerate(value):
                if not any(self._element_matches_spec(spec, item) for spec in allowed_specs):
                    if len(allowed_specs) > 1:
                        raise TypeError(
                            f"Array element at index {index} must be one of {element_type}, got {type(item).__name__}"
                        )
                    raise TypeError(
                        f"Array element at index {index} must be {element_type}, got {type(item).__name__}"
                    )
        elif isinstance(value, dict):
            if element_type == "any":
                return
            # Dict element_type always describes ALLOWED VALUE TYPES (keys are always str).
            # "int" -> values must be int
            # "int,str,float" -> values must be one of int, str, float
            allowed_specs = [t.strip() for t in element_type.split(",")]
            for key, item in value.items():
                if item is None:
                    continue
                if not any(self._element_matches_spec(spec, item) for spec in allowed_specs):
                    raise TypeError(
                        f"Dict value for key {key!r} must be one of ({element_type}), got {type(item).__name__}"
                    )
        else:
            # If value is not a list/dict we cannot validate element types now; defer until an appropriate value is assigned.
            return

    def validate_single_element(self, container_name: str, value: Value) -> None:
        """Validate that a single value is allowed by the element_type annotation of a container slot.

        Called when a single element is assigned via index (array[i] = v) or key (dict["k"] = v),
        where the full container isn't re-validated by _validate_element_types.
        Does nothing if the slot has no element_type annotation or element_type is 'any'.
        """
        slot = None
        # Search up the scope chain
        mgr: MemoryManager | None = self
        while mgr is not None:
            if container_name in mgr._slots:
                slot = mgr._slots[container_name]
                break
            mgr = mgr.parent

        if slot is None or slot.element_type is None or slot.element_type == "any":
            return
        if value is None:
            return

        element_type = slot.element_type
        allowed_specs = [t.strip() for t in element_type.split(",")]
        if not any(self._element_matches_spec(spec, value) for spec in allowed_specs):
            raise TypeError(
                f"Element assigned to '{container_name}' must be one of ({element_type}), "
                f"got {type(value).__name__}"
            )

    def summary(self) -> str:
        entries = [f"{slot.name}:{slot.type_name}={slot.value!r}" for slot in self._slots.values()]
        return " | ".join(entries)


def _is_class_instance(value: Any) -> bool:
    """Duck-types a class-instance dict as built by ClassDefinition.instantiate(),
    without mistaking it for an ordinary dict literal written in the script."""
    return isinstance(value, dict) and "__class__" in value and "__fields__" in value


def _display_repr(value: Value, _seen: frozenset = frozenset()) -> str:
    """Builds the string print() actually shows. Class instances render as
    'ClassName(field=value, ...)' — only their public data fields, methods excluded —
    instead of leaking the internal bookkeeping dict (__body__, __memory__, __dir__,
    __defining_memory__, __reserved__, etc). Plain lists/dicts/values keep the same
    shape Python's own print() would have produced, including nested instances."""
    if _is_class_instance(value):
        class_name = value.get("__class__", "object")
        instance_id = id(value)
        if instance_id in _seen:
            return f"{class_name}(...)"  # guard against self-referencing structures
        _seen = _seen | {instance_id}
        fields = value.get("__fields__", {})
        parts = [
            f"{field_name}={_display_repr(field_value, _seen)}"
            for field_name, field_value in fields.items()
            if not isinstance(field_value, (FunctionDefinition, EnumDefinition, EventDefinition))  # skip methods and enum/event members
        ]
        return f"{class_name}({', '.join(parts)})"
    if isinstance(value, list):
        return "[" + ", ".join(_display_repr(item, _seen) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{key!r}: {_display_repr(item, _seen)}" for key, item in value.items()) + "}"
    if isinstance(value, str):
        return repr(value)
    return str(value)


def _builtin_print(*args: Any, **kwargs: Any) -> None:
    """Wraps Python's print() so class instances — bare, or nested inside an array/dict —
    show their data fields instead of the raw internal instance dict."""
    formatted = [_display_repr(arg) if isinstance(arg, (dict, list)) else arg for arg in args]
    print(*formatted, **kwargs)


memory = MemoryManager()
for name, function in BUILTIN_FUNCTIONS.items():
    memory.allocate(name, "any", function)
# Override the raw Python print registered above with the instance-aware version.
memory._slots["print"].value = _builtin_print

_PRELOAD_CACHE: dict[str, str] = {}


def _builtin_preload(path: str) -> str:
    """preload(path): reads and returns a file's text content — same result as
    file_read(path) — but caches it by path, so repeated preload() calls for the same
    file return instantly from memory instead of touching disk again. Respects --nch
    (NO_CACHE) as a full bypass: every call re-reads from disk, and neither reads nor
    writes the cache, exactly like #onready func's memoization does."""
    if not NO_CACHE and path in _PRELOAD_CACHE:
        return _PRELOAD_CACHE[path]
    content = read_file(path)
    if not NO_CACHE:
        _PRELOAD_CACHE[path] = content
    return content


memory.allocate("preload", "any", _builtin_preload)


def _builtin_exit(code: Value = 0) -> None:
    """exit([code]): closes the program immediately and unconditionally. Uses
    os._exit(), NOT Python's sys.exit() — sys.exit() only raises SystemExit, which is
    just another exception that a try/catch (GBN's or an outer Python one) could
    intercept or a cleanup handler could delay; os._exit() is a direct OS-level process
    termination that nothing can catch, stop, or run cleanup around — "closes the
    program at once", not "politely asks it to close". code (default 0, success) is
    coerced to int; anything that can't be is treated as 0 rather than raising, since a
    failure in the exit path itself defeats the entire point of an unconditional exit.
    """
    try:
        exit_code = int(code) if code is not None else 0
    except (TypeError, ValueError):
        exit_code = 0
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(exit_code)


memory.allocate("exit", "any", _builtin_exit)

SHOW_MEMORY: bool = False
SHOW_RETURNS: bool = False
TRACE: bool = False
WARNINGS: bool = False
NO_CACHE: bool = False  # --nch CLI flag: disables #onready func memoization and preload() caching.
NO_STDUTILS: bool = False  # --nstdu CLI flag: stdutils.gbn is not imported automatically (permanent in compiled programs).
LOADED_MODULES: set[str] = set()
EXPRESSION_AST_CACHE: dict[str, ast.expr] = {}
# Separate cache keyed by the RAW (pre-transform) expression string, so a loop
# body evaluating the same source text thousands of times (e.g. `total + i`)
# pays for `replace_pointer_syntax` + the `$`-stripping regex exactly once
# instead of on every single iteration. Safe to cache indefinitely: both
# transforms are pure functions of the string with no side effects, and
# strings are compared by value, so there is no identity/GC pitfall here
# (unlike caching by id() would be for mutable objects).
_RAW_EXPRESSION_AST_CACHE: dict[str, ast.expr] = {}
_CURRENT_LINE: int | None = None  # Updated by process_source_lines for warning attribution


def _get_cached_parsed_expression(expression: str) -> ast.expr:
    """Shared front door onto _RAW_EXPRESSION_AST_CACHE for anything that needs a raw
    expression string turned into a parsed AST node the same way evaluate_expression()
    does (pointer-syntax + `$`-stripping, then parse_cached_expression's own
    transformed-text cache as a second layer). Both evaluate_expression() and
    _infer_source_numeric_bits() used to redo replace_pointer_syntax()+re.sub() on
    every single call regardless of the raw-text cache existing — the latter simply
    never checked it, only benefiting from parse_cached_expression's cache underneath
    (skipping ast.parse() itself, but not the transform work leading up to it). In a
    tight loop re-evaluating the same few lines thousands of times, that transform
    work (profiled: ~0.9s of a hot loop's ~9s just in replace_pointer_syntax alone)
    was being paid twice per assignment for no reason — once here, once again there.
    """
    parsed_body = _RAW_EXPRESSION_AST_CACHE.get(expression)
    if parsed_body is None:
        transformed = replace_pointer_syntax(expression)
        transformed = re.sub(r"\$(?=[A-Za-z_])", "", transformed)
        parsed_body = parse_cached_expression(transformed)
        _RAW_EXPRESSION_AST_CACHE[expression] = parsed_body
    return parsed_body

# Tracking for warnings
USAGE_TRACKING: dict[str, bool] = {}  # Track if variables/functions/classes are used
UNUSED_TYPES_WARNING: dict[str, set[str]] = {}  # Track unused types in multi-type variables
DEFINED_SYMBOLS: dict[str, tuple[str, int]] = {}  # symbol_name -> (type, line_number)

# Names loaded from the standard library (stdutils.gbn) or native builtins.
# Populated by load_standard_library() in Parser.py before user code runs.
# emit_post_execution_warnings() skips these to avoid spurious "never used" noise.
STDLIB_SYMBOLS: set[str] = set()

# Public API re-exported by Parser.py via `from Core.engine import *`.
# Only symbols that external callers legitimately need are listed here.
__all__ = [
    # Runtime configuration globals (mutated by Parser.py CLI flags)
    "SHOW_MEMORY",
    "SHOW_RETURNS",
    "TRACE",
    "WARNINGS",
    "EXTFILE",
    # Core objects
    "memory",
    "MemoryManager",
    "MemorySlot",
    # Signals / errors
    "MemoryError",
    "ReturnSignal",
    "BreakSignal",
    "ContinueSignal",
    "LoopSignal",
    "Interrupt",
    "ParserError",
    # Interpreter entry-points
    "process_source_lines",
    "execute_use",
    "compile_to_executable",
    "emit_post_execution_warnings",
    "_gc_release_unused",
    # Helpers used by Parser.py
    "get_resource_path",
    "read_lines",
    "run_program",
    # Standard-library symbol registry (populated by Parser.py)
    "STDLIB_SYMBOLS",
]


def _memory_descends_from(caller_memory: "MemoryManager", target_memory: "MemoryManager") -> bool:
    """True if caller_memory IS target_memory or a descendant of it via the parent chain."""
    mgr: MemoryManager | None = caller_memory
    while mgr is not None:
        if mgr is target_memory:
            return True
        mgr = mgr.parent
    return False


def _bind_self_scope(instance: dict, memory_manager: MemoryManager) -> "MemoryManager":
    """Create a child scope of `memory_manager` with `self` bound to `instance`.

    Used when calling a bound method from outside the class body,
    so the method body can reference `$self` purely through scope lookup — exactly like `init`
    does via `class_memory` — without `self` ever occupying a positional argument slot.
    This keeps declared parameters mapped 1:1 to the values the caller actually passes.
    """
    scope = MemoryManager(parent=memory_manager)
    scope.allocate("self", "any", instance)
    scoped_members = instance.get("__scoped__")
    if scoped_members:
        for member_name, member in scoped_members.items():
            scope.allocate(member_name, "any", member)
    return scope


class BoundMethod:
    """A class method bound to one instance — what `$obj.method` evaluates to.

    Used to be an anonymous `lambda *args`, which had two consequences: it could not take
    keyword arguments (so a `?name` parameter was unreachable on any method call), and a
    pointer to it (`$$self.method`) could not be recognised as a function (Pointer._kind()
    only knew FunctionDefinition), so `ptr[func]`, `.is_callable` and `event.connect()`
    all rejected it. A real class fixes both: it forwards positional AND keyword arguments,
    and Pointer._kind() can say "function" for it.
    """

    __slots__ = ("function", "instance", "memory", "directory")

    def __init__(self, function: "FunctionDefinition", instance: dict, memory: "MemoryManager", directory: Path) -> None:
        self.function = function
        self.instance = instance
        self.memory = function.home_memory if function.home_memory is not None else memory
        self.directory = directory

    def __call__(self, *args: Value, **kwargs: Value) -> Value:
        return self.function.call(
            list(args), _bind_self_scope(self.instance, self.memory), self.directory,
            source_path=self.function.source_path, bound_self=self.instance, kwargs=kwargs or None,
        )

    def __repr__(self) -> str:
        return f"<bound method {self.function.name}>"


def _resolve_annotation_for_value(annotation_raw: str, memory_manager: MemoryManager) -> tuple[str, int | None, str | None]:
    """Resolve a parameter/return annotation string into (base_type, max_size, element_type).

    Tries parse_annotation first (primitives, array[T][N], str[N], dict[V][N], multi-type).
    If that fails and the annotation is a bare identifier matching a known ClassDefinition,
    treats it as a class-name annotation with no size/element constraints.
    """
    text = annotation_raw.strip()
    if text == "" or text.lower() == "any":
        return "any", None, None
    try:
        return parse_annotation(text)
    except TypeError:
        if is_valid_identifier(text) and (
            memory_manager._lookup_class_definition(text) is not None
            or memory_manager._lookup_enum_definition(text) is not None
        ):
            return text, None, None
        # Unknown annotation: surface the original error context to the caller via TypeError
        raise


def _validate_class_annotation(base_type: str, value: Value, memory_manager: MemoryManager, context: str) -> None:
    """If base_type is a class-name or enum-name annotation (not a primitive/multi-type),
    ensure value matches it. No-op for primitives, 'any', and multi-type strings,
    since those are validated elsewhere (MemoryManager.allocate / _type_matches)."""
    if base_type in TYPE_MAP or base_type in ("any", "NULL") or "," in base_type:
        return
    if value is None:
        return
    if memory_manager._lookup_enum_definition(base_type) is not None:
        if not memory_manager._enum_value_matches(base_type, value):
            raise TypeError(
                f"{context}: expected a value of enum '{base_type}', got {type(value).__name__}"
            )
        return
    if not memory_manager._instance_matches_class(value, base_type):
        actual = value.get("__class__") if isinstance(value, dict) and "__class__" in value else type(value).__name__
        raise TypeError(f"{context}: expected instance of class '{base_type}', got '{actual}'")


_NO_SELF = object()  # Sentinel distinguishing "no bound_self provided" from "bound_self is None"

_REST_PARAM_NAME_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(?:\[(\d+)\])?$")


def _parse_param_prefixes(param_text: str) -> tuple[str, bool, bool]:
    """Strips a leading `!` (rest — collect remaining/named args into an array) and/or
    `?` (named — settable only via `$name=value` at the call site) marker from a raw
    declared parameter string, in either order (`!?name` and `?!name` both work).
    Returns (remaining_text, is_rest, is_named)."""
    text = param_text.strip()
    is_rest = False
    is_named = False
    while text[:1] in ("!", "?"):
        if text[0] == "!":
            is_rest = True
        else:
            is_named = True
        text = text[1:]
    return text.strip(), is_rest, is_named


def _parse_rest_param_name(name_part: str) -> tuple[str, int | None]:
    """A rest parameter's optional size limit is written right after its NAME —
    `!value[10]: int` — unlike every other bracket-size annotation in the language
    (`array[int][10]`, `str[32]`), which always attaches the size to the TYPE instead.
    This mirrors how the parameter reads: 'value, holding up to 10 items'."""
    match = _REST_PARAM_NAME_RE.match(name_part.strip())
    if not match:
        raise SyntaxError(f"Invalid rest parameter name: '{name_part}'")
    name = match.group(1)
    max_size = int(match.group(2)) if match.group(2) else None
    return name, max_size


# ---------------------------------------------------------------------------------------
# `#async`: code that runs at the same time as the rest of the program
#
# `#async func f()`, `#async $f()`, `#async $input(...)` and `#async while ... end` run in
# threads of their own. Python threads would let two of them touch the interpreter's internals
# (scopes, caches, containers) at the very same moment, so there is ONE "interpreter lock":
# whoever holds it runs GybinScript code, everybody else waits in line.
#
#   * A thread that has held it for a time slice (2 ms) hands it to the next in line BETWEEN TWO
#     STATEMENTS (see process_source_lines) — never in the middle of one. To the program that
#     is simultaneous execution: a loop in one thread no longer stops another, and a thread
#     that never yields (a very long single native call) is the only way to hold the others up.
#   * Anything that BLOCKS — a pause, a request, reading the keyboard, an `await` — gives the
#     lock away while it waits (_blocking_call), so waiting never costs the others any time.
#     A native function opts in with `my_function.gbn_blocking = True`.
#   * Hand-over is first-come-first-served, so threads that are ready take turns evenly.
#
# Until the first async thread starts nothing of this exists: _THREADED is False and a
# statement costs one boolean check more.
# ---------------------------------------------------------------------------------------

_THREADED: bool = False
_TIME_SLICE: float = 0.002
_slice_started: float = 0.0
_ASYNC_THREADS: list[threading.Thread] = []
_ASYNC_FAILED: bool = False
_THREAD_STACK_SET: bool = False


class _InterpreterLock:
    """First-come-first-served hand-off lock. `acquire()` queues the calling thread until
    the lock is handed to it; `release()` hands it to the next in line (or frees it);
    `yield_turn()` lets the next in line run and queues the caller behind it."""

    def __init__(self) -> None:
        self._mutex = threading.Lock()
        self._owner: int | None = None
        self._queue: deque[tuple[int, threading.Lock]] = deque()

    def adopt(self) -> None:
        """The calling thread already runs GBN code: record it as the owner."""
        with self._mutex:
            self._owner = threading.get_ident()

    def acquire(self) -> None:
        gate: threading.Lock | None = None
        with self._mutex:
            if self._owner is None:
                self._owner = threading.get_ident()
            else:
                gate = threading.Lock()
                gate.acquire()
                self._queue.append((threading.get_ident(), gate))
        if gate is not None:
            gate.acquire()  # released by whoever hands the lock over (it also sets _owner)

    def release(self) -> None:
        with self._mutex:
            if self._queue:
                next_owner, next_gate = self._queue.popleft()
                self._owner = next_owner
                next_gate.release()
            else:
                self._owner = None

    def yield_turn(self) -> None:
        gate: threading.Lock | None = None
        with self._mutex:
            if self._queue:
                gate = threading.Lock()
                gate.acquire()
                next_owner, next_gate = self._queue.popleft()
                self._queue.append((threading.get_ident(), gate))
                self._owner = next_owner
                next_gate.release()
        if gate is not None:
            gate.acquire()


_INTERPRETER_LOCK = _InterpreterLock()


def _ensure_threaded() -> None:
    """Called when the first async thread is about to start: from now on the calling thread
    (the one running the program) holds the interpreter lock like everybody else will."""
    global _THREADED, _slice_started
    if not _THREADED:
        _INTERPRETER_LOCK.adopt()
        _slice_started = time.perf_counter()
        _THREADED = True


def _thread_boundary() -> None:
    """Between two statements, in threaded mode: pass the turn on once the time slice is up."""
    global _slice_started
    if time.perf_counter() - _slice_started >= _TIME_SLICE:
        _INTERPRETER_LOCK.yield_turn()
        _slice_started = time.perf_counter()


def _blocking_call(function: Any, *args: Value, **kwargs: Value) -> Value:
    """Runs a call that waits for something outside the program (a sleep, a network request,
    the keyboard) WITHOUT holding the interpreter lock, so other threads keep running."""
    global _slice_started
    if not _THREADED:
        return function(*args, **kwargs)
    _INTERPRETER_LOCK.release()
    try:
        return function(*args, **kwargs)
    finally:
        _INTERPRETER_LOCK.acquire()
        _slice_started = time.perf_counter()


set_blocking_runner(_blocking_call)  # compiled C functions and shell subprocesses run outside the lock


def spawn_async(run: Any, name: str) -> None:
    """Starts `run()` in a new thread and returns at once; the thread takes its first turn when
    the lock reaches it. An error that nothing catches is reported on stderr and makes the
    program end with status 1, but does not stop the other threads."""
    global _THREAD_STACK_SET, _slice_started
    _ensure_threaded()

    def _thread_main() -> None:
        global _ASYNC_FAILED, _slice_started
        _INTERPRETER_LOCK.acquire()
        _slice_started = time.perf_counter()
        try:
            run()
        except BaseException as exc:  # noqa: BLE001 — nothing may escape a thread silently
            _ASYNC_FAILED = True
            try:
                print(f"{format_error_display(exc)}", file=sys.stderr)
                sys.stderr.flush()
            except Exception:
                pass
        finally:
            _INTERPRETER_LOCK.release()

    if not _THREAD_STACK_SET:
        # Deeply nested GBN calls need a big C stack; a thread's default can be far smaller than
        # the main thread's (e.g. 512 KB on macOS).
        try:
            threading.stack_size(32 * 1024 * 1024)
        except (ValueError, RuntimeError):
            pass
        _THREAD_STACK_SET = True
    thread = threading.Thread(target=_thread_main, name=f"gbn-async-{name}", daemon=True)
    _ASYNC_THREADS[:] = [existing for existing in _ASYNC_THREADS if existing.is_alive()]
    _ASYNC_THREADS.append(thread)
    thread.start()


def wait_for_async_threads() -> None:
    """For the end of the main flow: the program stays alive while async code still runs (an
    async loop that never ends keeps it running until it is stopped, as any background thread
    would; `exit()` ends everything at once)."""
    while _THREADED:
        alive = [thread for thread in _ASYNC_THREADS if thread.is_alive()]
        if not alive:
            return
        _blocking_call(alive[0].join, 0.05)


def async_failed() -> bool:
    """True if an async function or block ended with an error nobody caught."""
    return _ASYNC_FAILED



@dataclass
class FunctionDefinition:
    name: str
    params: list[str]
    body: list[str]
    return_type: str = "any"
    return_max_size: int | None = None
    return_element_type: str | None = None
    return_type_raw: str = "any"
    source_path: Path | None = None
    defined_line: int | None = None
    defining_memory: "MemoryManager | None" = None  # Scope where this function was defined.
    # Used so a function captured into a namespace dict (via `@from x.gbn @as alias`) keeps
    # access to symbols from its OWN file (e.g. another `@from` it did internally) even when
    # called later from a completely different file's scope.
    is_onready: bool = False  # `#onready func` — memoize .call() results, keyed by the exact
    # arguments given (see _onready_cache_key below). Skipped entirely when NO_CACHE is set
    # (the --nch CLI flag), so a script can always get a fresh, uncached run for debugging.
    _cache: dict = field(default_factory=dict, repr=False, compare=False)
    # Only set for a method a class INHERITED from a parent that lives in another scope (another
    # module): the scope its `self` binding must chain onto, so the method keeps resolving names
    # through the parent's own file (ClassDefinition.instantiate() sets it).
    home_memory: "MemoryManager | None" = field(default=None, repr=False, compare=False)
    is_async: bool = False  # `#async func`: every call runs in its own thread and returns at once

    def __post_init__(self) -> None:
        # Structural rules for `!` (rest) parameters — checked once here (definition
        # time) rather than on every call:
        #   - at most one PLAIN (non-named) rest parameter, and it must be the very
        #     last declared parameter (its whole point is "everything left over");
        #   - multiple rest parameters are only allowed when EACH is also named
        #     (`?!name`), since a name is what makes it possible to say which values
        #     go to which rest parameter at the call site — a plain `!` can't coexist
        #     with those for the same reason (nothing left to disambiguate positionally).
        plain_rest_positions: list[int] = []
        named_rest_count = 0
        for i, raw in enumerate(self.params):
            _, is_rest, is_named = _parse_param_prefixes(raw)
            if is_rest and is_named:
                named_rest_count += 1
            elif is_rest:
                plain_rest_positions.append(i)
        if len(plain_rest_positions) > 1:
            raise SyntaxError(
                f"Function '{self.name}': only one '!' (non-named) rest parameter is allowed per function"
            )
        if plain_rest_positions and plain_rest_positions[0] != len(self.params) - 1:
            raise SyntaxError(
                f"Function '{self.name}': a '!' rest parameter must be the LAST declared parameter"
            )
        if plain_rest_positions and named_rest_count:
            raise SyntaxError(
                f"Function '{self.name}': a plain '!' rest parameter can't be combined with "
                f"named '?!' rest parameters — mark it '?!' too so all of them are named"
            )

    def call(self, args: list[Value], parent_memory: MemoryManager, current_dir: Path, source_path: Path | None = None, bound_self: Value = _NO_SELF, arg_source_bits: list[int | None] | None = None, kwargs: dict[str, Value] | None = None) -> Value:
        source_path = source_path or self.source_path
        kwargs = kwargs or {}

        # `#onready func`: memoize by the exact arguments given (positional + named),
        # skipped entirely under --nch (NO_CACHE) so a script can always force a fresh,
        # uncached run. repr() gives a simple, deterministic key covering every value
        # type the language has (numbers, strings, lists, dicts, nested structures);
        # it's not a *semantic* equality check (e.g. two different Pointer objects to
        # the same target repr() differently), but for the common case of memoizing a
        # pure computation over plain values it's exactly what "the same arguments"
        # means. A method's cache lives on ITS OWN FunctionDefinition object, which
        # ClassDefinition.instantiate() already rebuilds fresh per instance — so this
        # never needs bound_self in the key to keep one instance's cache separate from
        # another's.
        onready_cache_key: str | None = None
        if self.is_onready and not NO_CACHE:
            onready_cache_key = repr((args, sorted(kwargs.items())))
            if onready_cache_key in self._cache:
                return self._cache[onready_cache_key]

        # Resolve the effective parent scope. Normally this is just `parent_memory` (the
        # caller's scope), which is what lets implicit-self methods (no `self` param) reach
        # `self` via _bind_self_scope, and what lets module-level functions see globals defined
        # after them in the same file. But when this function is invoked through a namespace
        # dict captured by `@from x.gbn @as alias` — i.e. `parent_memory` is some UNRELATED
        # file's scope, not a descendant of where this function was defined — symbols this
        # function relies on from its OWN file (e.g. something it imported via its own
        # `@from`) would otherwise be invisible. In that specific case, fall back to the scope
        # this function was defined in, chained off the caller's scope so dynamic bindings
        # like `bound_self` (passed positionally, not via scope) are unaffected.
        first_param_name = self.params[0].split(":", 1)[0].strip() if self.params else None
        uses_implicit_self = first_param_name != "self" and bound_self is not _NO_SELF
        effective_parent = parent_memory
        if (
            self.defining_memory is not None
            and not uses_implicit_self
            and not _memory_descends_from(parent_memory, self.defining_memory)
        ):
            effective_parent = MemoryManager(parent=self.defining_memory)

        local_memory = MemoryManager(parent=effective_parent)

        # Support both class-method conventions:
        #   func init(self, x: int)   -> "self" is declared explicitly as the first parameter;
        #                                 the instance is injected positionally into it, like Python.
        #   func init(x: int)         -> no "self" parameter; the instance is reachable purely
        #                                 via scope (parent_memory already has "self" bound by
        #                                 _bind_self_scope / class_memory), so declared params
        #                                 map 1:1 to the values the caller passes.
        effective_args = args
        effective_arg_source_bits = arg_source_bits
        if bound_self is not _NO_SELF:
            if first_param_name == "self":
                effective_args = [bound_self] + list(args)
                # bound_self has no source expression of its own (it's injected, not
                # passed positionally by the caller) — shift arg_source_bits to match.
                if arg_source_bits is not None:
                    effective_arg_source_bits = [None] + list(arg_source_bits)
            # else: instance stays reachable only via parent_memory's "self" scope binding.

        # Recognized kwarg names — anything the caller passes by name ($x=value) that
        # isn't one of these is an error (a plain, non-`?` param can never be targeted
        # by name — see the "only ?-marked parameters" check right below).
        recognized_kwarg_names = set()
        for raw in self.params:
            text, p_is_rest, p_is_named = _parse_param_prefixes(raw)
            if not p_is_named:
                continue
            name_part = text.split(":", 1)[0].strip()
            if p_is_rest:
                name_part, _ = _parse_rest_param_name(name_part)
            recognized_kwarg_names.add(name_part)
        unexpected = set(kwargs) - recognized_kwarg_names
        if unexpected:
            raise TypeError(
                f"Function '{self.name}' got unexpected keyword argument(s): {', '.join(sorted(unexpected))} "
                f"(only parameters declared with a leading '?' can be given by name)"
            )

        positional_index = 0  # advances only for plain (non-rest, non-named) parameters
        for param in self.params:
            raw_text, is_rest, is_named = _parse_param_prefixes(param)

            if is_rest:
                # `!name[N]: type` / `?!name[N]: type` — collects into an array, reusing
                # array[T][N]'s own size/element-type validation via allocate() below.
                if ":" in raw_text:
                    name_part, elem_type_raw = raw_text.split(":", 1)
                    elem_type_raw = elem_type_raw.strip()
                else:
                    name_part, elem_type_raw = raw_text, "any"
                param_name, rest_max_size = _parse_rest_param_name(name_part)
                p_element_type = None
                if elem_type_raw != "any":
                    if re.match(r"array\s*\[", elem_type_raw):
                        # `!rest[4]: array[int, str]` — the annotation already spells out the
                        # rest array itself (several element types separated by commas). An
                        # array OF arrays was never a valid rest element type, so this form
                        # can't clash with anything that used to work.
                        _, _, p_element_type = parse_annotation(elem_type_raw)
                    else:
                        _, _, p_element_type = parse_annotation(f"array[{elem_type_raw}]")

                if is_named:
                    # `?!name`: only what's explicitly passed as `$name=[...]` at the call
                    # site — see FunctionDefinition's module-level notes on why an explicit
                    # array, rather than "every bare value until the next $name=", is what
                    # this reuses (Python's own call-argument syntax, which `$name=value`
                    # rides on via the `$`-stripping preprocessing step, has no concept of
                    # several bare values belonging to one preceding keyword).
                    collected = kwargs.get(param_name, [])
                    if not isinstance(collected, list):
                        raise TypeError(
                            f"Function '{self.name}': named rest parameter '{param_name}' "
                            f"must be given as an array (got {type(collected).__name__})"
                        )
                else:
                    # Plain `!name`: everything left over, positionally.
                    collected = list(effective_args[positional_index:])
                    positional_index = len(effective_args)

                local_memory.allocate(param_name, "array", collected, max_size=rest_max_size, element_type=p_element_type)
                continue

            if ":" in raw_text:
                param_name, _ptype_raw = raw_text.split(":", 1)
                param_name = param_name.strip()
                param_annotation_raw = _ptype_raw.strip()
            else:
                param_name = raw_text.strip()
                param_annotation_raw = "any"

            # Resolve the declared annotation into (base_type, max_size, element_type),
            # falling back to a class-name annotation if it's not a primitive/array/dict.
            p_base, p_max_size, p_element_type = _resolve_annotation_for_value(
                param_annotation_raw, local_memory
            )

            if is_named:
                # `?name`: settable ONLY via `$name=value` at the call site — never
                # consumes a positional slot, present or not.
                if param_name in kwargs:
                    value = kwargs[param_name]
                    target_type = infer_type(value) if p_base == "any" else p_base
                    local_memory.allocate(param_name, target_type, value, max_size=p_max_size, element_type=p_element_type)
                else:
                    local_memory.allocate(param_name, p_base, None, max_size=p_max_size, element_type=p_element_type)
                continue

            if positional_index < len(effective_args):
                value = effective_args[positional_index]
                # target_type: declared annotation when meaningful (primitive, multi-type, or
                # class name), otherwise infer from the runtime value (annotation was "any").
                if p_base == "any":
                    target_type = infer_type(value)
                else:
                    target_type = p_base
                param_source_bits = (
                    effective_arg_source_bits[positional_index]
                    if effective_arg_source_bits and positional_index < len(effective_arg_source_bits)
                    else None
                )
                local_memory.allocate(param_name, target_type, value, max_size=p_max_size, element_type=p_element_type, source_bits=param_source_bits)
                positional_index += 1
            else:
                # No argument passed: preserve the DECLARED type (not "any") so that
                # `$param is NULL` and later assignments still respect the annotation.
                local_memory.allocate(param_name, p_base, None, max_size=p_max_size, element_type=p_element_type)

        def _run_body() -> Value:
            # Everything that happens once the arguments are bound: the body itself, then the
            # return-value validation, the unused-local warnings and the #onready cache. Kept in
            # one closure so it can run either right here or, for a function that awaits, as a
            # cooperative task (see the "`await` inside a function" block comment above).
            had_return_signal = False
            ret_val: Value = None
            try:
                process_source_lines(self.body, local_memory, current_dir, trace=False, source_path=source_path,
                                      line_offset=self.defined_line or 0)
            except ReturnSignal as return_signal:
                had_return_signal = True
                ret_val = return_signal.value

            # Validate the return value (explicit `return X` or implicit None when the function
            # falls through without a return) against the declared return_type. Supports
            # array[T][N], str[N], dict[V][N], class names, multi-type, and "any"/"NULL".
            if self.return_type_raw not in ("any", "NULL"):
                if ret_val is None:
                    if not had_return_signal:
                        raise TypeError(
                            f"Function '{self.name}': declared return type '{self.return_type_raw}', "
                            f"but the function ended without a 'return' statement"
                        )
                    # Explicit `return` with no value (or `return NULL`) is allowed even when a
                    # type is declared, mirroring how other None-valued assignments are treated.
                else:
                    if self.return_type == "ptr":
                        if not isinstance(ret_val, Pointer):
                            raise TypeError(
                                f"Function '{self.name}': return type declared as 'ptr', "
                                f"but got {type(ret_val).__name__} (use $$target to return a reference)"
                            )
                    elif self.return_type in TYPE_MAP or "," in self.return_type:
                        expected_types = [TYPE_MAP[t.strip()] for t in self.return_type.split(",") if t.strip() in TYPE_MAP]
                        if "," in self.return_type and any(t.strip() == "ptr" for t in self.return_type.split(",")) and isinstance(ret_val, Pointer):
                            pass
                        elif expected_types and not any(isinstance(ret_val, t) for t in expected_types):
                            raise TypeError(
                                f"Function '{self.name}': return type declared as '{self.return_type_raw}', "
                                f"but got {type(ret_val).__name__}"
                            )
                        if self.return_max_size is not None:
                            local_memory._validate_size(self.return_type, ret_val, self.return_max_size)
                        if self.return_element_type is not None:
                            local_memory._validate_element_type_spec(self.return_element_type)
                            local_memory._validate_element_types(self.return_type, ret_val, self.return_element_type)
                    else:
                        # Class-name or enum-name (or otherwise non-primitive) return annotation:
                        # the class/enum must actually exist, and ret_val must satisfy it.
                        if (
                            local_memory._lookup_class_definition(self.return_type) is None
                            and local_memory._lookup_enum_definition(self.return_type) is None
                        ):
                            raise TypeError(
                                f"Function '{self.name}': return type '{self.return_type_raw}' is not a "
                                f"known type, class, or enum"
                            )
                        _validate_class_annotation(
                            self.return_type, ret_val, local_memory,
                            context=f"Function '{self.name}': return value"
                        )

            # Unused local variable warnings — this used to sit AFTER an unconditional
            # `return ret_val` a few lines above (making it, and the release call that
            # followed it, permanently unreachable dead code: every function call fell
            # through the return before either one ever ran). Moved here so this actually
            # fires, mirroring the equivalent check emit_post_execution_warnings() already
            # does at global scope.
            #
            # The other half of that dead code — releasing local variables from memory at
            # the end of the call — is deliberately NOT restored here: local_memory itself
            # already gets garbage-collected once nothing references it anymore (the normal
            # case), and a script that returns a pointer into its own locals (`return
            # $$local_var`, a getter/closure-style pattern) currently keeps working because
            # nothing ever explicitly invalidates that slot. Actually running the release
            # would make that pattern dangling on every call — a real behavior change this
            # fix intentionally avoids without your go-ahead either way.
            if WARNINGS:
                for slot_name, slot in local_memory._slots.items():
                    if slot_name.startswith("_"):
                        continue  # Convention: _ prefix = intentionally unused
                    if slot_name == "self":
                        continue  # 'self' is always implicit in class methods; never warn about it
                    if not slot.accessed and not isinstance(slot.value, (FunctionDefinition, ClassDefinition)):
                        print_warning(
                            f"Local variable '{slot_name}' in function '{self.name}' is never read",
                            line=slot.defined_line,
                        )

            if onready_cache_key is not None:
                self._cache[onready_cache_key] = ret_val
            return ret_val

        # `#async func`: the arguments are bound (above, in the caller's thread), then the body
        # runs in a thread of its own and the call returns NULL at once. Its return value, and
        # the validation of it, happen inside that thread; nothing is left to hand it to.
        if self.is_async:
            spawn_async(_run_body, self.name)
            return None
        return _run_body()


def _register_class_level_definitions(body: list[str], scratch: "MemoryManager", source_path: Path | None) -> None:
    """Walks a class body's top-level statements and registers only its `func` / `class` / `enum` /
    `event` definitions into `scratch` (so the lines of a `func` block are skipped as a unit and an
    `enum` inside a method is never mistaken for a class member). Variable initializers and every
    other statement are skipped, never executed. Single-line `enum` / `event` statements only."""
    index = 0
    while index < len(body):
        line = body[index].strip()
        if not line or should_skip_line(line):
            index += 1
            continue
        next_index = execute_definition_statement(line, body, index, scratch, source_path=source_path)
        index = next_index if next_index is not None else index + 1


@dataclass
class ClassDefinition:
    name: str
    body: list[str]
    source_path: Path | None = None
    parent_class: str | None = None
    defined_line: int | None = None
    is_reserved: bool = False  # True if declared with #reserved: every member is private,
                                # and the class itself cannot be instantiated/used from outside
                                # the scope where it was defined.
    defining_memory: "MemoryManager | None" = None  # Scope where the class was defined; used to
                                                       # tell apart internal vs external access for
                                                       # #reserved classes (e.g. via @from ... @as).
    _static_memory: "MemoryManager | None" = field(default=None, repr=False, compare=False)

    def _caller_is_inside(self, caller_memory: "MemoryManager | None") -> bool:
        """True when the code asking is a method of this class (or of a child of it): its scope
        has `self` bound to an instance whose class lineage includes this class."""
        if caller_memory is None or not caller_memory.has("self"):
            return False
        instance = caller_memory.get("self")
        return isinstance(instance, dict) and self.name in instance.get("__lineage__", ())

    def static_member(self, attr: str, caller_memory: "MemoryManager | None" = None) -> Value:
        """`$Class.Name` — what can be read from the class itself, without an instance.

        Only enums declared in the class body (or inherited from a parent class) qualify: they
        are constants. Everything else belongs to an instance — fields hold per-instance data
        and an event keeps its own list of handlers per instance, so `$Door.opened` has no
        single meaning. The scan only registers `func` / `class` / `enum` / `event` headers
        (never runs a `var` initializer), so reading an enum has no side effects.
        """
        if self._static_memory is None:
            scratch = MemoryManager(parent=self.defining_memory) if self.defining_memory is not None else MemoryManager()
            chain: list[ClassDefinition] = []
            current: ClassDefinition | None = self
            while current is not None and all(current is not seen for seen in chain):
                chain.append(current)
                parent_def = None
                if current.parent_class and scratch.has(current.parent_class):
                    candidate = scratch.get(current.parent_class)
                    parent_def = candidate if isinstance(candidate, ClassDefinition) else None
                current = parent_def
            for class_def in reversed(chain):
                _register_class_level_definitions(class_def.body, scratch, class_def.source_path)
            self._static_memory = scratch
        slot = self._static_memory._slots.get(attr)
        if slot is not None and isinstance(slot.value, (EnumDefinition, EventDefinition)):
            # Same privacy rules as for an instance's members: a #reserved member answers only to
            # the class's own methods, and a #reserved class shows nothing outside its own file.
            if slot.is_reserved and not self._caller_is_inside(caller_memory):
                raise AttributeError(f"'{self.name}.{attr}' is declared #reserved: only the class's own methods can use it")
            if self.is_reserved and caller_memory is not None and not self._is_internal_caller(caller_memory) and not self._caller_is_inside(caller_memory):
                raise AttributeError(f"'{self.name}.{attr}' is private: the class is declared #reserved")
        if slot is not None and isinstance(slot.value, EnumDefinition):
            return slot.value
        if slot is not None and isinstance(slot.value, EventDefinition):
            raise AttributeError(
                f"'{self.name}.{attr}' is an event: every instance has its own, so use an instance "
                f"(`$obj.{attr}`) instead of the class"
            )
        raise AttributeError(
            f"Class '{self.name}' has no static member '{attr}' (only enums can be read from the class itself; "
            f"fields and methods need an instance)"
        )

    def _is_internal_caller(self, caller_memory: "MemoryManager") -> bool:
        """True if caller_memory is the same scope the class was defined in, or a descendant
        of it (e.g. a function/class/block defined in the same file). False for callers reached
        only through an isolated namespace, such as `@from x.gbn @as alias` (alias is a plain
        dict, not a MemoryManager descendant), which is exactly the "outside" case we want to block.
        """
        if self.defining_memory is None:
            return True  # No recorded origin: don't block (defensive default).
        return _memory_descends_from(caller_memory, self.defining_memory)

    def instantiate(self, args: list[Value], parent_memory: MemoryManager, current_dir: Path, source_path: Path | None = None, kwargs: dict[str, Value] | None = None) -> dict[str, Any]:
        if self.is_reserved and not self._is_internal_caller(parent_memory):
            raise AttributeError(
                f"Class '{self.name}' is declared #reserved and cannot be instantiated "
                f"from outside the scope where it was defined"
            )
        source_path = source_path or self.source_path
        instance: dict[str, Any] = {
            "__class__": self.name,
            "__body__": self.body,
            "__fields__": {},
            "__parent__": self.parent_class,
            "__memory__": parent_memory,   # stored for bound-method calls (refined below)
            "__dir__": current_dir,
            "__defining_memory__": self.defining_memory,  # scope the class was defined in
        }
        class_memory_parent = parent_memory
        # BUGFIX (reported by Katsuo, confirmed by regression test below): this used to
        # always be `MemoryManager(parent=parent_memory)` — i.e. the class body (fields
        # AND method definitions) got (re-)processed, at every instantiation, with a
        # scope chained to whoever happens to be CALLING `$SomeClass(...)`, rather than
        # to the scope the class was originally DEFINED in. That's invisible for a class
        # that's fully self-contained, but breaks the moment one class's method
        # references ANOTHER symbol from the same source file (another class, an enum, a
        # helper function) and the class is instantiated from a different file's scope —
        # e.g. `items.gbn` defines `Item`, `ItemStack` and `Inventory`, and `Inventory.add()`
        # builds an `ItemStack`; a game script doing `@from items.gbn @use $$Inventory,
        # $$Item` (selectively, without also requesting `$$ItemStack` — no reason it
        # should have to, `ItemStack` is an internal implementation detail of `Inventory`)
        # would instantiate `Inventory` from a scope that never received `ItemStack`, so
        # `$inv.add(...)` raised "Variable not declared: ItemStack" even though `Inventory`
        # and `ItemStack` live in the very same file. `FunctionDefinition.call()` already
        # falls back to a function's own `defining_memory` for exactly this reason; classes
        # need the identical fallback for their OWN body processing, so every method
        # defined inside the class resolves sibling symbols via the class's own source
        # file first, regardless of which scope instantiates it.
        if self.defining_memory is not None and not _memory_descends_from(parent_memory, self.defining_memory):
            class_memory_parent = MemoryManager(parent=self.defining_memory)
        # The SAME scope has to serve every later bound-method call (`$obj.method()`), not just
        # init() and the body processing above: a method runs in a scope with `self` bound on
        # top of `instance["__memory__"]`, and FunctionDefinition.call() deliberately skips its
        # own defining-scope fallback for implicit-`self` methods (the fallback would drop that
        # `self` binding). So when the class was instantiated from a scope that is NOT inside
        # the one it was defined in (a class pulled in with `@from m @use $$Cls` or a plain
        # `@use`), methods used to resolve every global through the CALLER's scope — missing
        # whatever the class's own module imported or defined (NameError), and, for a global
        # that a module function and a class method both write, reading a different copy than
        # the function does. Chaining `self` onto the defining scope makes methods resolve
        # names exactly like the module's plain functions already do.
        instance["__memory__"] = class_memory_parent
        class_memory = MemoryManager(parent=class_memory_parent)
        class_memory.allocate("self", "any", instance)

        # Si hay clase padre, primero procesar su body. The parent is looked up from the
        # class's OWN scope first (the file it was written in) and only then from the caller's:
        # with a class pulled in selectively (`@from m @use $$Child`) the caller never received
        # the parent, and the old caller-only lookup silently skipped the parent's body.
        if self.parent_class:
            parent_scope = class_memory if class_memory.has(self.parent_class) else parent_memory
            parent_def = parent_scope.get(self.parent_class) if parent_scope.has(self.parent_class) else None
            if isinstance(parent_def, ClassDefinition):
                process_source_lines(parent_def.body, class_memory, current_dir, trace=False, source_path=source_path,
                                     line_offset=parent_def.defined_line or 0)
                # Methods defined by the parent's body belong to the parent's file: when that is
                # another scope, they must resolve names through it, not through the child's.
                if parent_def.defining_memory is not None and not _memory_descends_from(class_memory_parent, parent_def.defining_memory):
                    for inherited_slot in class_memory._slots.values():
                        if isinstance(inherited_slot.value, FunctionDefinition):
                            inherited_slot.value.home_memory = parent_def.defining_memory

        process_source_lines(self.body, class_memory, current_dir, trace=False, source_path=source_path,
                             line_offset=self.defined_line or 0)

        # Sort class members into three buckets:
        #  - __fields__: fully public, visible from anywhere.
        #  - __reserved__ (explicit): tagged #reserved on the member itself. Always private,
        #    even to code in the same file as the class — only `$self.x` from within the
        #    class's own methods can read these.
        #  - __class_reserved__ (inherited): the member itself has no tag, but the whole class
        #    is #reserved. Private to OTHER files/scopes, but behaves exactly like a public
        #    member for code in the same file/scope where the class was defined — i.e.
        #    "if the whole class is private, its content still works the same [internally]".
        instance["__reserved__"] = set()
        instance["__class_reserved__"] = set()
        instance["__reserved_fields__"] = {}
        # this class and its ancestors, by name (ClassDefinition._caller_is_inside() uses it)
        lineage = [self.name]
        ancestor = self
        while ancestor.parent_class and parent_memory.has(ancestor.parent_class):
            ancestor_def = parent_memory.get(ancestor.parent_class)
            if not isinstance(ancestor_def, ClassDefinition) or ancestor_def.name in lineage:
                break
            lineage.append(ancestor_def.name)
            ancestor = ancestor_def
        instance["__lineage__"] = tuple(lineage)
        # enums / events declared INSIDE the class body, by name: _bind_self_scope() puts them in
        # every method's scope, so a method can write `$State.OPEN` / `$opened.emit(...)` bare.
        instance["__scoped__"] = {}
        for slot_name, slot in list(class_memory._slots.items()):
            if slot_name == "self":
                continue
            val = slot.value
            # Never expose nested classes or built-in callables
            if isinstance(val, ClassDefinition):
                continue
            if callable(val) and not isinstance(val, FunctionDefinition):
                continue
            # Enums and events declared in the class body are members of the instance (reachable
            # as `$obj.State` / `$obj.opened` / `$self.State`) and, when not #reserved, follow
            # the same public / reserved rules as every other member below.
            if isinstance(val, (EnumDefinition, EventDefinition)):
                instance["__scoped__"][slot_name] = val
            if slot.is_reserved:
                instance["__reserved__"].add(slot_name)
                instance["__reserved_fields__"][slot_name] = val
                continue
            if self.is_reserved:
                instance["__class_reserved__"].add(slot_name)
                instance["__reserved_fields__"][slot_name] = val
                continue
            if isinstance(val, FunctionDefinition):
                instance["__fields__"][slot_name] = val
            elif slot_name not in instance["__fields__"]:
                instance["__fields__"][slot_name] = val

        # Look for __init__ or init — local only to avoid picking up outer 'init'
        init_func = None
        for init_name in ("__init__", "init"):
            if class_memory.has_local(init_name):
                candidate = class_memory.get(init_name)
                if isinstance(candidate, FunctionDefinition):
                    init_func = candidate
                    break

        if init_func is not None:
            init_scope = class_memory
            if init_func.home_memory is not None:
                init_scope = _bind_self_scope(instance, init_func.home_memory)
            init_func.call(args, init_scope, current_dir, source_path=source_path, bound_self=instance, kwargs=kwargs)

        return instance


@dataclass
class EnumDefinition:
    name: str
    values: dict[str, Any]
    source_path: Path | None = None
    # Every enum implicitly has a `.null` member — a sentinel meaning "nothing from
    # this enumeration has been stored yet". It's kept OUTSIDE `values` on purpose:
    # `for i in $enum` and `x in $enum` only ever see the enum's real, declared
    # members (see execute_for()/ast.Compare's ast.In handling), never this sentinel.
    # -1 is always safe: real members are assigned 0, 1, 2... in declaration order
    # (see define_enum_line()), so it can never collide with an actual value.
    null_value: int = -1


class EventDefinition:
    """Una señal ligera declarada con `event nombre(params)` — sin cuerpo, sin 'end'.
    El script nunca toca este objeto directamente: solo llama a sus metodos,
    despachados por el mismo mecanismo generico de Attribute/Call que ya usa Pointer
    (ver el `return getattr(value, node.attr)` al final de evaluate_ast):

      .connect(handler)    — registra una referencia a funcion (un Pointer creado con
                              `$$nombre_funcion`) para que se ejecute en cada `.emit(...)`.
                              Conectar el mismo handler dos veces lo ejecuta dos veces por
                              emit — usar `.reconnect(...)` para evitar duplicados.
      .disconnect(handler) — quita ese handler de la lista, si esta conectado. No hace
                              nada (no lanza error) si nunca estuvo conectado — desconectar
                              algo que ya no esta conectado es una operacion valida y comun
                              (p. ej. al limpiar antes de que un objeto se destruya).
      .reconnect(handler)  — `.disconnect(handler)` + `.connect(handler)`: garantiza que
                              el handler quede conectado exactamente una vez, sin importar
                              si ya estaba conectado antes. Util para "refrescar" una
                              conexion sin arriesgarse a duplicarla.
      .emit(*args)         — invoca cada handler conectado, en orden de conexion,
                              reenviando los argumentos. La cantidad de argumentos debe
                              coincidir con la cantidad de parametros declarados.
      .last_connection     — atributo de solo lectura (sin parentesis, igual que `.name`/
                              `.ref` de Pointer): el Pointer del ultimo handler conectado
                              (el que quedaria ULTIMO en ejecutarse en el proximo `.emit()`),
                              o NULL si el evento no tiene ningun handler conectado.
                              `.disconnect(...)` y `.reconnect(...)` lo actualizan igual
                              que `.connect(...)` — tras un `.reconnect(h)`, `h` vuelve a
                              ser el ultimo, sin importar donde estuviera antes en la lista.

    Dos referencias `$$mismo_nombre` capturadas en el mismo scope apuntan al mismo
    objeto subyacente (mismo `.ref`, la identidad de memoria de lo referenciado) aunque
    sean dos Pointers distintos — `.disconnect()`/`.reconnect()` comparan por `.ref`,
    no por identidad del propio Pointer, asi que no hace falta guardar el Pointer
    original que se uso para `.connect()` para poder desconectarlo despues.

    Las anotaciones de tipo en los parametros (`entity: Entity`) son solo
    documentacion — el evento no tiene cuerpo propio contra el cual validarlas —
    asi que `.emit()` valida aridad (cantidad de argumentos) pero no tipos.
    """

    def __init__(self, name: str, params: list[str], source_path: Path | None = None) -> None:
        self.name = name
        self.params = params
        self.source_path = source_path
        self._handlers: list["Pointer"] = []
        self._emitted = False  # True once .emit() has run at least once — see __bool__.

    def __bool__(self) -> bool:
        # `if $my_event` / `while $my_event`: an event's truthiness is whether it has
        # EVER been emitted, never "what it returns" — .emit() always returns None, and
        # without this override a bare Python object is always truthy regardless, so
        # `if $my_event` would incorrectly be True even for an event nothing ever fired.
        return self._emitted

    @property
    def last_connection(self) -> "Pointer | None":
        return self._handlers[-1] if self._handlers else None

    def _validate_handler(self, handler: Value, method: str) -> "Pointer":
        if not isinstance(handler, Pointer):
            raise EventError(
                f"Event '{self.name}'.{method}(...) expects a function reference created "
                f"with '$$function_name' (got {type(handler).__name__})"
            )
        # Specifically "function" — not handler.is_callable, which is also True for a
        # pointer to a CLASS (classes are "callable" in the sense that $$SomeClass.call(...)
        # instantiates them, but an event firing should only ever run plain functions, never
        # silently construct an instance and throw it away).
        if handler._kind() != "function":
            raise EventError(f"Event '{self.name}'.{method}(...): '{handler.name}' is not a function")
        return handler

    def connect(self, handler: Value) -> None:
        handler = self._validate_handler(handler, "connect")
        self._handlers.append(handler)

    def disconnect(self, handler: Value) -> None:
        handler = self._validate_handler(handler, "disconnect")
        target_ref = handler.ref
        self._handlers = [h for h in self._handlers if h.ref != target_ref]

    def reconnect(self, handler: Value) -> None:
        self.disconnect(handler)
        self.connect(handler)

    def emit(self, *args: Value) -> None:
        if len(args) != len(self.params):
            raise TypeError(
                f"Event '{self.name}': emit() called with {len(args)} argument(s), "
                f"but the event declares {len(self.params)}"
            )
        self._emitted = True
        for handler in list(self._handlers):
            handler.call(*args)

    def __repr__(self) -> str:
        return f"<Event {self.name}({', '.join(self.params)})>"


def infer_type(value: Value) -> str:
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "dict"
    if isinstance(value, Pointer):
        return "ptr"
    return "any"


# Maps the actual Python class objects bound to $int/$float/$str/$bool (see
# BUILTIN_FUNCTIONS) to the language's own type-name strings, for `is`/`is not` (see
# _value_matches_type_reference below). Not `list`/`dict` -> "array"/"dict": there's no
# $array/$dict builtin exposing those classes as values today, but it costs nothing to
# recognize them if one is ever added.
_PRIMITIVE_TYPE_TO_LANG_NAME: dict[type, str] = {
    bool: "bool", int: "int", float: "float", str: "str", list: "array", dict: "dict",
}


def _value_matches_type_reference(value: Value, type_ref: Value, memory_manager: "MemoryManager") -> bool:
    """Right-hand side of `is`/`is not`: this used to be a plain value/identity
    comparison (`is` behaved the same as `==`); now it's a type check instead —
    `$number is $str` asks "is number a str", not "does number equal the str type".
    `type_ref` is the ALREADY-EVALUATED right operand, which can be:

      - NULL/None itself — special-cased to keep the pre-existing null-check idiom
        (`$param is NULL`, see FunctionDefinition.call()) working exactly as before;
        that's an absence-of-value check, not really a type in the language's own
        model, but it needs to keep working.
      - one of the primitive builtins ($int/$float/$str/$bool), which evaluate to the
        actual Python class objects (see BUILTIN_FUNCTIONS) — matched through
        infer_type() rather than isinstance() so bool and int stay distinct, the way
        the rest of the language already treats them (isinstance(True, int) is True
        in Python, which would make `$flag is $int` wrongly true for a bool).
      - a class name ($MyClass) — resolves to a ClassDefinition at this point, checked
        the same inheritance-aware way a `: MyClass` type annotation would be.
      - an enum name ($MyEnum) — resolves to an EnumDefinition, same idea.

    Anything else isn't a recognizable type reference, so this raises instead of
    silently falling back to comparing values again — a wrong "type" reference
    silently doing the OLD behavior would be a far more confusing bug to chase down
    than a clear error right at the comparison.
    """
    if type_ref is None:
        return value is None
    if isinstance(type_ref, ClassDefinition):
        return memory_manager._instance_matches_class(value, type_ref.name)
    if isinstance(type_ref, EnumDefinition):
        return memory_manager._enum_value_matches(type_ref.name, value)
    lang_name = _PRIMITIVE_TYPE_TO_LANG_NAME.get(type_ref)
    if lang_name is not None:
        return infer_type(value) == lang_name
    raise TypeError(
        "'is' compares data types, not values (e.g. $x is $int, $x is $MyClass) — "
        f"{type_ref!r} isn't a type reference. Use '==' to compare values instead."
    )


def _coerce_numeric_operands(a: Value, b: Value) -> tuple[Value, Value]:
    """Coerce int/float operands: if either is float, convert both to float.
    Returns the possibly converted pair (a, b)."""
    num_types = (int, float)
    if isinstance(a, num_types) and isinstance(b, num_types):
        if isinstance(a, float) or isinstance(b, float):
            return float(a), float(b)
    return a, b


class Pointer:
    """A reference to a named memory space — variable, constant, function, or class —
    created with `$$target` (e.g. `$$letra`, `$$Damage`, `$$self.hp`, `$$arr[0]`).

    A Pointer never carries a copy of what it points to; it only remembers the target
    expression plus the scope it was captured in, and resolves lazily every time one of
    its members is used. This is the ONLY way to obtain a handle to a function or class
    without invoking it — referencing one by its bare name (no `$$`) is a script error
    (see evaluate_expression), and old-style bare capture that leaked the raw internal
    definition object (its full body/block content) no longer exists.

    Member surface:
      .call(...)    — invoke the referenced function/class/callable, forwarding any
                      arguments it declares (needs explicit parentheses, e.g. `p.call(1,2)`)
      .value        — get (or, via assignment, set) the value of a variable/constant
      .name         — the name of the referenced memory space
      .is_callable  — True for functions/classes, False for variables/constants
      .is_mutable   — True only for a non-#reserved, non-constant variable
      .size         — approximate size in bytes of the referenced value
      .ref          — the real memory address (identity) of the referenced value

    Indirect mutation rules: only variables can be changed through a pointer.
    Constants are always immutable, and functions/classes can't be "assigned a value" —
    attempting either through `.value = ...`/`.set()` raises. Targets declared with
    #reserved can never be mutated through a pointer, protecting them from being changed
    indirectly by other scripts that merely got a hold of the reference.

    Raw address mode (`var p: ptr = 0x7fff5fbff80c`): a bare integer literal assigned to
    a `ptr`-typed slot builds a Pointer with `raw_address` instead of `target` (see
    MemoryManager.allocate()/assign()). It shares the exact same public surface above,
    but doesn't reference any actual script value — this interpreter deliberately never
    dereferences an arbitrary process address (there is no safe way to do that from a
    tree-walking Python interpreter without ctypes-level memory access, which risks
    crashing the process or worse). So `.ref`/`.name`/`.is_callable`/`.is_mutable` all
    work (they only report on the address itself), while `.value`/`.set()`/`.call()`
    raise a clear error explaining why.
    """

    def __init__(self, target: str | None = None, memory_manager: MemoryManager | None = None, current_dir: Path | None = None, raw_address: int | None = None) -> None:
        if raw_address is None and target is None:
            raise PointerError("Pointer requires either a target expression or a raw_address")
        self._target = target.strip() if target is not None else None
        self._memory_manager = memory_manager
        self._current_dir = current_dir
        self._raw_address = raw_address

    # ---- internal resolution -------------------------------------------------

    def _raw(self) -> Value:
        """Resolve the target expression to its underlying value. Unlike
        evaluate_expression(), this is allowed to return a raw FunctionDefinition or
        ClassDefinition: the Pointer itself is the simplified, safe handle a script gets
        instead of that internal object."""
        if self._raw_address is not None:
            raise TypeError(
                f"Raw address pointer (0x{self._raw_address:x}) has no script value to read — "
                f"it was built from a bare address, not a '$$name' reference. Only .ref, "
                f".name, .is_callable and .is_mutable are meaningful for it."
            )
        expression = replace_pointer_syntax(self._target)
        expression = re.sub(r"\$(?=[A-Za-z_])", "", expression)
        parsed_body = parse_cached_expression(expression)
        return evaluate_ast(parsed_body, self._memory_manager, self._current_dir)

    def _resolve_slot(self) -> "MemorySlot | None":
        """The MemorySlot backing this pointer, when the target is a bare identifier
        (`$$name`). Dotted/indexed targets (`$$self.hp`, `$$arr[0]`) don't correspond to
        a single named slot, so this returns None for those (as does a raw address, which
        has no target expression at all)."""
        if self._raw_address is not None or not is_valid_identifier(self._target):
            return None
        mgr: MemoryManager | None = self._memory_manager
        while mgr is not None:
            if self._target in mgr._slots:
                return mgr._slots[self._target]
            mgr = mgr.parent
        return None

    def _kind(self) -> str:
        """'function' | 'class' | 'event' | 'constant' | 'variable' | 'address' — used
        to decide what a pointer is allowed to do and to build clear error messages. A
        slot declared #inmutable reads as 'variable' here (not 'constant'): it behaves
        like a const for direct `$name = ...` writes, but a pointer is explicitly
        allowed to mutate it (see MemorySlot.mutable_via_pointer / Pointer.set())."""
        if self._raw_address is not None:
            return "address"
        slot = self._resolve_slot()
        val = slot.value if slot is not None else self._raw()
        if isinstance(val, (FunctionDefinition, BoundMethod)):
            return "function"
        if isinstance(val, ClassDefinition):
            return "class"
        if isinstance(val, EventDefinition):
            return "event"
        if slot is not None and slot.immutable and not slot.mutable_via_pointer:
            return "constant"
        return "variable"

    # ---- public reference API ------------------------------------------------

    def get(self) -> Value:
        return self._raw()

    def set(self, new_value: Value, source_bits: int | None = None) -> None:
        if self._raw_address is not None:
            raise TypeError(
                f"Cannot assign through a raw address pointer (0x{self._raw_address:x}): "
                f"it doesn't reference a script value."
            )
        kind = self._kind()
        if kind in ("function", "class"):
            raise PointerError(f"Cannot assign through a pointer to a {kind} ('{self.name}')")
        slot = self._resolve_slot()
        if slot is not None and slot.immutable and not slot.mutable_via_pointer:
            raise PointerError(f"Cannot assign through a pointer to a constant ('{self.name}')")
        if slot is not None and slot.is_reserved:
            raise PointerError(f"Cannot change '{self.name}' through a pointer: it is declared #reserved")
        # Unlike a normal `$name = value` assignment, writing through a pointer accepts any
        # value type — a mismatch against the target's declared type is reported as a
        # warning (via print_warning, shown with --w) rather than rejected with TypeError.
        # `source_bits` (when the caller can supply it — see assign_to_variable's
        # Pointer-aware `.value = ...` handling) lets the int<->float bit-width-mismatch
        # warning below be as specific as a direct assignment's error would be, instead of
        # falling back to the generic type-mismatch warning.
        assign_target_expression(self._target, new_value, self._memory_manager, self._current_dir, bypass_type_check=True, source_bits=source_bits)

    @property
    def value(self) -> Value:
        if self._raw_address is not None:
            raise TypeError(
                f"Raw address pointer (0x{self._raw_address:x}) has no '.value': it doesn't "
                f"reference a script variable or constant."
            )
        kind = self._kind()
        if kind in ("function", "class"):
            raise TypeError(
                f"'{self.name}' is a {kind}; '.value' only applies to variables and "
                f"constants — use '.call' to invoke it"
            )
        return self._raw()

    @value.setter
    def value(self, new_value: Value) -> None:
        self.set(new_value)

    def call(self, *args: Value, **kwargs: Value) -> Value:
        """Invoke the referenced function/class (or plain callable), forwarding any
        arguments it declares — positional, and `$name=value` keyword arguments for its
        `?` parameters. Always used with explicit parentheses — `ptr.call()`,
        `ptr.call(1, 2)` — same as calling the function/class directly by name would;
        bare `ptr.call` (no parentheses) just returns the callable without invoking it."""
        if self._raw_address is not None:
            raise PointerError(f"Raw address pointer (0x{self._raw_address:x}) is not callable")
        target_value = self._raw()
        if isinstance(target_value, FunctionDefinition):
            return target_value.call(list(args), self._memory_manager, self._current_dir, source_path=target_value.source_path, kwargs=kwargs or None)
        if isinstance(target_value, ClassDefinition):
            return target_value.instantiate(list(args), self._memory_manager, self._current_dir, source_path=target_value.source_path, kwargs=kwargs or None)
        if callable(target_value):
            return target_value(*args, **kwargs)
        raise PointerError(f"'{self.name}' is not callable through this pointer")

    @property
    def name(self) -> str:
        if self._raw_address is not None:
            return f"0x{self._raw_address:x}"
        slot = self._resolve_slot()
        return slot.name if slot is not None else self._target

    @property
    def is_callable(self) -> bool:
        if self._raw_address is not None:
            return False
        return self._kind() in ("function", "class")

    @property
    def is_mutable(self) -> bool:
        if self._raw_address is not None:
            return False
        if self._kind() in ("function", "class", "constant"):
            return False
        slot = self._resolve_slot()
        if slot is not None and slot.is_reserved:
            return False
        return True

    @property
    def size(self) -> int:
        if self._raw_address is not None:
            # The pointer's OWN width (a native address on this platform), not the size
            # of whatever it points to — that's unknowable without a real backing value.
            return struct.calcsize("P")
        return sys.getsizeof(self._raw())

    @property
    def ref(self) -> int:
        if self._raw_address is not None:
            return self._raw_address
        return id(self._raw())

    def __repr__(self) -> str:
        if self._raw_address is not None:
            return f"<Pointer -> 0x{self._raw_address:x} (raw address)>"
        return f"<Pointer -> {self.name} ({self._kind()})>"


def assign_parsed_target(parsed: ast.expr, value: Value, memory_manager: MemoryManager, current_dir: Path, bypass_type_check: bool = False, source_bits: int | None = None) -> None:
    if isinstance(parsed, ast.Name):
        try:
            memory_manager.assign(parsed.id, value, bypass_type_check=bypass_type_check, source_bits=source_bits)
        except NameError:
            if value is None:
                return
            memory_manager.allocate(parsed.id, infer_type(value), value)
        return
    if isinstance(parsed, ast.Subscript):
        container = evaluate_ast(parsed.value, memory_manager, current_dir)
        key = evaluate_ast(parsed.slice, memory_manager, current_dir)
        # Resolve the container variable name (if simple) to validate element type annotation
        container_name: str | None = parsed.value.id if isinstance(parsed.value, ast.Name) else None
        if isinstance(container, dict):
            if "__fields__" in container and isinstance(key, str):
                if key in container.get("__reserved__", set()):
                    container.setdefault("__reserved_fields__", {})[key] = value
                else:
                    container.setdefault("__fields__", {})[key] = value
            else:
                if container_name:
                    memory_manager.validate_single_element(container_name, value)
                container[key] = value
            return
        if isinstance(container, list):
            if container_name:
                memory_manager.validate_single_element(container_name, value)
            container[key] = value
            return
        setattr(container, key, value)
        return
    if isinstance(parsed, ast.Attribute):
        container = evaluate_ast(parsed.value, memory_manager, current_dir)
        if isinstance(container, dict):
            if parsed.attr in ("__class__", "__body__", "__fields__"):
                container[parsed.attr] = value
            elif parsed.attr in container.get("__reserved__", set()):
                container.setdefault("__reserved_fields__", {})[parsed.attr] = value
            else:
                container.setdefault("__fields__", {})[parsed.attr] = value
            return
        setattr(container, parsed.attr, value)
        return
    raise SyntaxError(f"Cannot assign to target: {ast.dump(parsed)}")


def assign_target_expression(target: str, value: Value, memory_manager: MemoryManager, current_dir: Path, bypass_type_check: bool = False, source_bits: int | None = None) -> None:
    expression = target.strip()
    expression = replace_pointer_syntax(expression)
    expression = re.sub(r"\$(?=[A-Za-z_])", "", expression)
    parsed = parse_cached_expression(expression)
    assign_parsed_target(parsed, value, memory_manager, current_dir, bypass_type_check=bypass_type_check, source_bits=source_bits)


def collect_block(lines: list[str], start_index: int) -> tuple[list[str], int]:
    block: list[str] = []
    depth = 0
    i = start_index + 1
    while i < len(lines):
        stripped = lines[i].strip()
        if is_comment(stripped):
            i += 1
            continue
        # Strip a leading #reserved tag only for the purpose of recognizing block-opening
        # keywords (e.g. `#reserved func foo()` still opens a block like `func foo()` would).
        depth_probe = split_modifiers(stripped)[1]
        if depth_probe.startswith(("if ", "while ", "for ", "func ", "class ", "try ", "match ")) or depth_probe == "try":
            depth += 1
        elif stripped == "end":
            if depth == 0:
                return block, i + 1
            depth -= 1
        block.append(lines[i])
        i += 1
    raise SyntaxError("Block was not properly closed with 'end'")


def collect_if_group(lines: list[str], start_index: int) -> tuple[list[tuple[str | None, list[str]]], int]:
    groups: list[tuple[str | None, list[str]]] = []
    current_condition = lines[start_index].strip()[len("if"):].strip()
    current_block: list[str] = []
    depth = 0
    i = start_index + 1
    while i < len(lines):
        stripped = lines[i].strip()
        if is_comment(stripped):
            i += 1
            continue
        depth_probe = split_modifiers(stripped)[1]
        if depth_probe.startswith(("if ", "while ", "for ", "func ", "class ", "try ", "match ")) or depth_probe == "try":
            depth += 1
        elif stripped == "end":
            if depth == 0:
                groups.append((current_condition, current_block))
                return groups, i + 1
            depth -= 1
        elif depth == 0 and (stripped.startswith("elseif ") or stripped.startswith("elif ")):
            # BUGFIX (reported by Katsuo, confirmed by regression test below): the
            # entire shipped standard library (math.gbn uses it 8 times) writes
            # branches as `elif <cond>`, matching the GDScript convention this
            # language's syntax is modeled on — but this parser only ever recognized
            # `elseif <cond>`. Since neither "elif ..." nor "elseif ..." matched here
            # before, an `elif` line fell through to `current_block.append(...)`
            # below: it silently became a dead statement INSIDE the preceding `if`
            # branch's body instead of opening a new branch, so the elif's condition
            # was never evaluated and its branch never ran — with no error, just the
            # wrong value. `elseif` is kept accepted alongside `elif` so any existing
            # source written the other way still works.
            branch_prefix = "elif " if stripped.startswith("elif ") else "elseif "
            groups.append((current_condition, current_block))
            current_condition = stripped[len(branch_prefix):].strip()
            current_block = []
            i += 1
            continue
        elif depth == 0 and stripped == "else":
            groups.append((current_condition, current_block))
            current_condition = None
            current_block = []
            i += 1
            continue
        current_block.append(lines[i])
        i += 1
    raise SyntaxError("Block was not properly closed with 'end'")


def collect_try_block(lines: list[str], start_index: int) -> tuple[list[str], str | None, list[str], int]:
    """Returns (body, catch_header, catch_body, next_index). `catch_header` is the raw
    `catch`/`except` header line (e.g. `"except SyntaxError, ValueError -> e"`, or just
    `"catch"`), for parse_catch_header() to read the requested error type(s) and capture
    variable from — or None if the try block has no catch/except clause at all (in which
    case `catch_body` is always empty and irrelevant)."""
    body: list[str] = []
    catch_header: str | None = None
    catch_body: list[str] = []
    current_block = body
    depth = 0
    i = start_index + 1
    while i < len(lines):
        stripped = lines[i].strip()
        if is_comment(stripped):
            i += 1
            continue
        depth_probe = split_modifiers(stripped)[1]
        if depth_probe.startswith(("if ", "while ", "for ", "func ", "class ", "try ", "match ")) or depth_probe == "try":
            depth += 1
        elif depth == 0 and (stripped.split(None, 1)[0] in ("catch", "except") if stripped else False):
            catch_header = stripped
            current_block = catch_body
            i += 1
            continue
        elif stripped == "end":
            if depth == 0:
                return body, catch_header, catch_body, i + 1
            depth -= 1
        current_block.append(lines[i])
        i += 1
    raise SyntaxError("Try block was not properly closed with 'end'")


def _split_match_case_labels(label_text: str) -> list[str]:
    """Split a match-case header on top-level commas only, so a single label that
    is itself an array/dict literal (e.g. `[1, 2, 3]`, `{"a": 1, "b": 2}`) is kept
    as ONE label instead of being torn apart by its own internal commas. Unlike
    `split_call_arguments` (a plain str.split(',')), this tracks (), [], {} nesting
    depth and string-quote state so those internal commas are never treated as
    label separators."""
    labels: list[str] = []
    current: list[str] = []
    depth = 0
    in_string: str | None = None
    i = 0
    while i < len(label_text):
        char = label_text[i]
        if in_string is not None:
            current.append(char)
            if char == in_string and not is_escaped_at(label_text, i):
                in_string = None
            i += 1
            continue
        if char in ('"', "'"):
            in_string = char
            current.append(char)
            i += 1
            continue
        if char in "([{":
            depth += 1
            current.append(char)
            i += 1
            continue
        if char in ")]}":
            depth -= 1
            current.append(char)
            i += 1
            continue
        if char == "," and depth == 0:
            labels.append("".join(current).strip())
            current = []
            i += 1
            continue
        current.append(char)
        i += 1
    tail = "".join(current).strip()
    if tail:
        labels.append(tail)
    return [label for label in labels if label != ""]


def collect_match_block(lines: list[str], start_index: int) -> tuple[str, list[tuple[list[str] | None, list[str]]], int]:
    """Parsea un bloque `match sujeto ... end` en una lista de casos.

    Cada caso se abre con una linea `case expr1, expr2` (comparada por igualdad
    contra el sujeto) o con `else` (caso por defecto, solo puede aparecer una vez).
    Sin dos puntos: mismo estilo sin colon que usan `if`/`elseif`/`else`. No hay
    fallthrough: `execute_match` ejecuta el primer caso que coincide y se detiene,
    igual que `execute_if_group` con if/elseif/else.
    """
    subject_expression = lines[start_index].strip()[len("match"):].strip()
    if not subject_expression:
        raise SyntaxError("Invalid 'match' header: missing subject expression")

    cases: list[tuple[list[str] | None, list[str]]] = []
    current_labels: list[str] | None = None
    current_block: list[str] = []
    has_case = False
    seen_else = False
    depth = 0
    i = start_index + 1
    while i < len(lines):
        stripped = lines[i].strip()
        if is_comment(stripped):
            i += 1
            continue
        depth_probe = split_modifiers(stripped)[1]
        if depth_probe.startswith(("if ", "while ", "for ", "func ", "class ", "try ", "match ")) or depth_probe == "try":
            depth += 1
        elif stripped == "end":
            if depth == 0:
                if has_case:
                    cases.append((current_labels, current_block))
                return subject_expression, cases, i + 1
            depth -= 1
        elif depth == 0 and stripped == "else":
            if seen_else:
                raise SyntaxError("Invalid 'match' block: multiple 'else' cases")
            if has_case:
                cases.append((current_labels, current_block))
            current_labels = None
            current_block = []
            has_case = True
            seen_else = True
            i += 1
            continue
        elif depth == 0 and stripped.startswith("case "):
            label_text = stripped[len("case "):].strip()
            labels = _split_match_case_labels(label_text)
            if not labels:
                raise SyntaxError(f"Invalid 'match' case: {stripped}")
            if has_case:
                cases.append((current_labels, current_block))
            current_labels = labels
            current_block = []
            has_case = True
            i += 1
            continue
        elif not has_case and not is_blank(stripped):
            raise SyntaxError(f"Invalid 'match' block: expected a 'case' before: {stripped}")
        if has_case:
            current_block.append(lines[i])
        i += 1
    raise SyntaxError("Block 'match' was not properly closed with 'end'")


def evaluate_ast(node: ast.AST, memory_manager: MemoryManager, current_dir: Path) -> Value:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        name = node.id
        if name.lower() == "null":
            return None
        if name.lower() == "true":
            return True
        if name.lower() == "false":
            return False
        return memory_manager.get(name)
    if isinstance(node, ast.BinOp):
        left = evaluate_ast(node.left, memory_manager, current_dir)
        right = evaluate_ast(node.right, memory_manager, current_dir)
        left, right = _coerce_numeric_operands(left, right)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            return left / right
        if isinstance(node.op, ast.Mod):
            return left % right
        if isinstance(node.op, ast.Pow):
            return left ** right
        raise SyntaxError(f"Operator not supported: {ast.dump(node.op)}")
    if isinstance(node, ast.BoolOp):
        # Short-circuit: operands are evaluated left to right and evaluation stops as soon as
        # the result is known, so `$len($a) > 0 and $a[0] == 1` is safe on an empty array. The
        # result stays a plain bool (not the last operand's value, unlike Python itself).
        if isinstance(node.op, ast.And):
            for value in node.values:
                if not evaluate_ast(value, memory_manager, current_dir):
                    return False
            return True
        if isinstance(node.op, ast.Or):
            for value in node.values:
                if evaluate_ast(value, memory_manager, current_dir):
                    return True
            return False
        raise SyntaxError(f"Boolean operator not supported: {ast.dump(node.op)}")
    if isinstance(node, ast.UnaryOp):
        operand = evaluate_ast(node.operand, memory_manager, current_dir)
        if isinstance(node.op, ast.Not):
            return not operand
        if isinstance(node.op, ast.USub):
            return -operand
        if isinstance(node.op, ast.UAdd):
            return +operand
        raise SyntaxError(f"Unary operator not supported: {ast.dump(node.op)}")
    if isinstance(node, ast.Compare):
        left = evaluate_ast(node.left, memory_manager, current_dir)
        for operator, comparator in zip(node.ops, node.comparators):
            right = evaluate_ast(comparator, memory_manager, current_dir)
            # Only coerce numerics when both sides are numeric — never when comparing against
            # str/list/dict/None, as that would corrupt equality checks like x == "" or x == [].
            # 'is'/'is not' get neither: they no longer compare values at all (see
            # _value_matches_type_reference), so coercing would be pointless work at best
            # and could mask the raw right-hand value's identity at worst.
            if isinstance(operator, (ast.Is, ast.IsNot)):
                left_cmp, right_cmp = left, right
            elif isinstance(operator, (ast.Eq, ast.NotEq)):
                if isinstance(left, (int, float)) and isinstance(right, (int, float)):
                    left_cmp, right_cmp = _coerce_numeric_operands(left, right)
                else:
                    left_cmp, right_cmp = left, right
            else:
                left_cmp, right_cmp = _coerce_numeric_operands(left, right)
            if isinstance(operator, ast.Eq):
                if left_cmp != right_cmp:
                    return False
            elif isinstance(operator, ast.NotEq):
                if left_cmp == right_cmp:
                    return False
            elif isinstance(operator, ast.In):
                if isinstance(right, EnumDefinition):
                    # Same rule as for-loop iteration: membership only checks the enum's
                    # real declared members, never the implicit `.null` sentinel.
                    if left not in right.values.values():
                        return False
                elif left not in right:
                    return False
            elif isinstance(operator, ast.Is):
                # 'is': type comparison, not value comparison — see
                # _value_matches_type_reference for what the right-hand side can be.
                if not _value_matches_type_reference(left_cmp, right_cmp, memory_manager):
                    return False
            elif isinstance(operator, ast.IsNot):
                if _value_matches_type_reference(left_cmp, right_cmp, memory_manager):
                    return False
            elif isinstance(operator, ast.Lt):
                if left_cmp >= right_cmp:
                    return False
            elif isinstance(operator, ast.LtE):
                if left_cmp > right_cmp:
                    return False
            elif isinstance(operator, ast.Gt):
                if left_cmp <= right_cmp:
                    return False
            elif isinstance(operator, ast.GtE):
                if left_cmp < right_cmp:
                    return False
            else:
                raise SyntaxError(f"Comparison operator not supported: {ast.dump(operator)}")
            left = right
        return True
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id == "__pointer__":
            if len(node.args) != 1 or not isinstance(node.args[0], ast.Constant) or not isinstance(node.args[0].value, str):
                raise SyntaxError("Invalid pointer expression")
            return Pointer(node.args[0].value, memory_manager, current_dir)
        if isinstance(node.func, ast.Name) and node.func.id == "eval":
            # eval(text): evaluates `text` as a GBN expression IN THE CALLER'S OWN
            # SCOPE — $x, a function call, anything evaluate_expression() can already
            # handle — and returns the result. Special-cased here (rather than a plain
            # registered builtin like preload/exit) specifically so it has memory_manager
            # and current_dir on hand, the same way it would if it were just another
            # line of the caller's own code; a normal builtin only ever sees the already-
            # evaluated argument VALUES, never the scope they came from.
            if len(node.args) != 1 or node.keywords:
                raise TypeError("eval() expects exactly one argument: the expression text to evaluate")
            expr_text = evaluate_ast(node.args[0], memory_manager, current_dir)
            if not isinstance(expr_text, str):
                raise TypeError(f"eval() expects a string, got {type(expr_text).__name__}")
            # Always printed — not gated behind --w/WARNINGS like print_warning()'s other
            # callers. eval() runs arbitrary text as code; that's worth flagging every
            # time, not only when the person already opted into verbose warnings.
            eval_warning_text = (
                "Warning: eval() called — evaluating a string as code at runtime. "
                "Never pass it text from an untrusted source."
            )
            if sys.stderr.isatty():
                eval_warning_text = f"{_ANSI_YELLOW}{eval_warning_text}{_ANSI_RESET}"
            print(eval_warning_text, file=sys.stderr)
            return evaluate_expression(expr_text, memory_manager, current_dir)
        func = evaluate_ast(node.func, memory_manager, current_dir)
        args = [evaluate_ast(arg, memory_manager, current_dir) for arg in node.args]
        # Keyword arguments (`$name=value`, e.g. `set_modulate($r=0.6)`) work for BOTH
        # native Python callables (built-ins like print's `end=""`) AND GybinScript's own
        # functions/classes — but for the latter, only reach a parameter that was
        # declared with a leading `?` (see FunctionDefinition.call()'s "unexpected
        # keyword argument" check); an ordinary positional parameter can never be
        # targeted by name.
        kwargs = {
            kw.arg: evaluate_ast(kw.value, memory_manager, current_dir)
            for kw in node.keywords if kw.arg is not None
        }
        if isinstance(func, FunctionDefinition):
            # Per-argument source bit width (see _numeric_bits_from_node): lets a call like
            # `sum($x, $y)` correctly match against int[16]/float[16]-annotated parameters
            # when $x/$y are themselves declared with that width, instead of every call
            # argument being treated as an untraceable (implicit 64-bit) value.
            arg_source_bits = [_numeric_bits_from_node(arg, memory_manager) for arg in node.args]
            return func.call(args, memory_manager, current_dir, source_path=func.source_path, arg_source_bits=arg_source_bits, kwargs=kwargs)
        if isinstance(func, ClassDefinition):
            return func.instantiate(args, memory_manager, current_dir, source_path=func.source_path, kwargs=kwargs)
        if callable(func):
            if _THREADED and getattr(func, "gbn_blocking", False):
                return _blocking_call(func, *args, **kwargs)
            return func(*args, **kwargs)
        raise TypeError(f"Object {func!r} is not callable")
    if isinstance(node, ast.List):
        return [evaluate_ast(elt, memory_manager, current_dir) for elt in node.elts]
    if isinstance(node, ast.Dict):
        return {evaluate_ast(key, memory_manager, current_dir): evaluate_ast(value, memory_manager, current_dir)
                for key, value in zip(node.keys, node.values)}
    if isinstance(node, ast.Subscript):
        value = evaluate_ast(node.value, memory_manager, current_dir)
        key = evaluate_ast(node.slice, memory_manager, current_dir)
        if isinstance(value, dict) and isinstance(key, str) and "__fields__" in value:
            fields = value.get("__fields__", {})
            if key in fields:
                return fields[key]
        return value[key]
    if isinstance(node, ast.Attribute):
        value = evaluate_ast(node.value, memory_manager, current_dir)
        attr = node.attr
        if isinstance(value, ClassDefinition):
            return value.static_member(attr, memory_manager)
        if isinstance(value, EnumDefinition):
            if attr == "null":
                return value.null_value
            if attr in value.values:
                return value.values[attr]
            raise AttributeError(f"Enum '{value.name}' has no member '{attr}'")
        if isinstance(value, list):
            if attr == "size":
                return lambda: len(value)
            if attr == "duplicate":
                return lambda: value.copy()
            # Resolve container name so we can validate element_type on mutation methods
            _list_var_name: str | None = node.value.id if isinstance(node.value, ast.Name) else None
            if attr in ("append", "push_back"):
                def _validated_append(item, _v=value, _n=_list_var_name, _mm=memory_manager):
                    if _n:
                        _mm.validate_single_element(_n, item)
                    _v.append(item)
                return _validated_append
            if attr == "insert":
                def _validated_insert(index, item, _v=value, _n=_list_var_name, _mm=memory_manager):
                    if _n:
                        _mm.validate_single_element(_n, item)
                    _v.insert(index, item)
                return _validated_insert
            if attr == "remove":
                return lambda index: value.pop(int(index) if isinstance(index, float) else index)
        if isinstance(value, dict) and "__class__" not in value:
            # BUGFIX (reported by Katsuo): this generic dict-method block used to run
            # unconditionally for ANY dict — including class instances, which are
            # represented internally as a dict carrying a "__class__" key. That meant a
            # user-defined method literally named `size`, `duplicate`, `remove`, `set`
            # or `update` on a class was silently shadowed by this block (e.g. calling
            # `$my_stack.size()` on a class with its own `size()` method returned the
            # instance's internal dict length — 10, for the bookkeeping keys every
            # instance carries — instead of running the user's method), with no error,
            # just the wrong value. The `"__class__" not in value` guard restricts this
            # block to true plain dicts, so class instances now always fall through to
            # the `__fields__` lookup below, exactly like every other method name already did.
            if attr == "size":
                return lambda: len(value)
            if attr == "duplicate":
                return lambda: value.copy()
            if attr == "remove":
                return lambda key: value.pop(key, None)
            if attr == "clear":
                # Empties the dict IN PLACE (same object), like array.clear(): every other
                # variable holding a reference to it sees the change.
                return lambda: value.clear()
            # Resolve container name so we can validate element_type on mutation methods
            _dict_var_name: str | None = node.value.id if isinstance(node.value, ast.Name) else None
            if attr in ("set", "update"):
                def _validated_dict_set(key, item, _v=value, _n=_dict_var_name, _mm=memory_manager):
                    if _n:
                        _mm.validate_single_element(_n, item)
                    _v[key] = item
                return _validated_dict_set
        if isinstance(value, dict) and "__class__" in value:
            # Explicit #reserved members: only `self.attr` resolving to this exact instance
            # (i.e. called from within one of the class's own methods) can read them.
            is_self_access = (
                isinstance(node.value, ast.Name) and node.value.id == "self"
                and memory_manager.has("self") and memory_manager.get("self") is value
            )
            explicit_reserved = value.get("__reserved__", set())
            if attr in explicit_reserved and not is_self_access:
                raise AttributeError(
                    f"'{value.get('__class__')}' has no public member '{attr}' "
                    f"(it is declared #reserved)"
                )

            # Class-inherited reserved members (the whole class is #reserved, member itself
            # isn't tagged): behave like public members for any caller in the same file/scope
            # the class was defined in, but are invisible to truly external callers.
            class_reserved = value.get("__class_reserved__", set())
            if attr in class_reserved and not is_self_access:
                defining_memory = value.get("__defining_memory__")
                is_same_file_scope = defining_memory is None or _memory_descends_from(memory_manager, defining_memory)
                if not is_same_file_scope:
                    raise AttributeError(
                        f"'{value.get('__class__')}' has no public member '{attr}' "
                        f"(the class is declared #reserved)"
                    )
        if isinstance(value, dict):
            # Check __fields__ first (class instance fields and methods)
            if "__fields__" in value:
                fields = value["__fields__"]
                if attr in fields:
                    field_val = fields[attr]
                    # Bind self using __memory__/__dir__ stored at instantiation time
                    # so method calls never inherit the caller's local scope.
                    if isinstance(field_val, FunctionDefinition):
                        _func = field_val
                        _inst = value
                        _mm = value.get("__memory__", memory_manager)
                        _cd = value.get("__dir__", current_dir)
                        # `self` is bound via a dedicated child scope (not as a positional arg),
                        # so declared parameters map 1:1 to the values the caller passes.
                        return BoundMethod(_func, _inst, _mm, _cd)
                    return field_val
            if "__class__" in value and (attr in value.get("__reserved__", set()) or attr in value.get("__class_reserved__", set())):
                # Reserved member (explicit or class-inherited), access already validated
                # above: read it from the dedicated __reserved_fields__ store (kept out of
                # __fields__ on purpose).
                reserved_val = value.get("__reserved_fields__", {}).get(attr)
                if isinstance(reserved_val, FunctionDefinition):
                    _func = reserved_val
                    _inst = value
                    _mm = value.get("__memory__", memory_manager)
                    _cd = value.get("__dir__", current_dir)
                    return BoundMethod(_func, _inst, _mm, _cd)
                return reserved_val
            if attr in value:
                attr_val = value[attr]
                if isinstance(attr_val, FunctionDefinition) and "__class__" in value:
                    _func = attr_val
                    _inst = value
                    _mm = value.get("__memory__", memory_manager)
                    _cd = value.get("__dir__", current_dir)
                    return BoundMethod(_func, _inst, _mm, _cd)
                return attr_val
            raise AttributeError(f"Object has no member '{attr}'")
        return getattr(value, node.attr)
    if isinstance(node, ast.JoinedStr):
        # f-strings: `$` on identifiers inside the {...} parts is already stripped by the
        # `$`-removal regex in evaluate_expression() before this ever reaches ast.parse
        # (it runs over the whole transformed source, quotes included), so
        # `f"\r{$_format_time()}/5"` arrives here as an ordinary Python f-string AST —
        # just walk its parts.
        pieces: list[str] = []
        for part in node.values:
            if isinstance(part, ast.Constant):
                pieces.append(str(part.value))
            elif isinstance(part, ast.FormattedValue):
                pieces.append(_evaluate_formatted_value(part, memory_manager, current_dir))
            else:
                raise SyntaxError(f"Unsupported f-string segment: {ast.dump(part)}")
        return "".join(pieces)
    raise SyntaxError(f"Expression not supported: {ast.dump(node)}")


def _evaluate_formatted_value(node: ast.FormattedValue, memory_manager: MemoryManager, current_dir: Path) -> str:
    """Evaluate a single `{expr}` / `{expr!r}` / `{expr:spec}` segment of an f-string."""
    value = evaluate_ast(node.value, memory_manager, current_dir)
    if node.conversion == ord("r"):
        value = repr(value)
    elif node.conversion == ord("s"):
        value = str(value)
    elif node.conversion == ord("a"):
        value = ascii(value)
    format_spec = ""
    if node.format_spec is not None:
        # format_spec is itself a JoinedStr (it can embed nested {expr} too, e.g.
        # f"{x:{width}}") so this recurses back into the branch above.
        format_spec = evaluate_ast(node.format_spec, memory_manager, current_dir)
    return format(value, format_spec)


def parse_cached_expression(expression: str) -> ast.expr:
    expression = expression.strip()
    if expression in EXPRESSION_AST_CACHE:
        return EXPRESSION_AST_CACHE[expression]
    try:
        parsed = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise SyntaxError(f"Invalid expression: {expression}") from exc
    EXPRESSION_AST_CACHE[expression] = parsed.body
    return parsed.body


def _numeric_bits_from_node(node: ast.expr, memory_manager: MemoryManager) -> int | None:
    """Core of the source-width lookup: given an already-parsed expression node, if it's
    nothing more than a bare reference to a declared int/float variable, return that
    variable's own declared width (or 64 if it wasn't given one explicitly). Anything
    else (literal, computed expression, call, subscript, attribute...) returns None,
    treated by callers the same as an explicit 64 (the language's implicit default)."""
    if not isinstance(node, ast.Name):
        return None
    name = node.id
    if name.lower() in ("null", "true", "false"):
        return None
    slot = memory_manager.get_slot(name)
    if slot is None or slot.type_name not in ("int", "float"):
        return None
    return slot.max_size if slot.max_size is not None else 64


def _infer_source_numeric_bits(expression: str, memory_manager: MemoryManager) -> int | None:
    """Text-based entry point for _numeric_bits_from_node: parses `expression` the same
    way evaluate_expression() does ($-stripping, pointer syntax) and delegates. Used by
    var/const declarations and plain `$name = $other` reassignment, where only the raw
    expression text is available (see the AST-node entry point above for call arguments,
    where a parsed node is already on hand)."""
    text = expression.strip()
    if not text:
        return None
    try:
        parsed = _get_cached_parsed_expression(text)
    except SyntaxError:
        return None
    return _numeric_bits_from_node(parsed, memory_manager)


def evaluate_expression(expression: str, memory_manager: MemoryManager, current_dir: Path) -> Value:
    expression = expression.strip()
    if not expression:
        return None
    parsed_body = _get_cached_parsed_expression(expression)
    result = evaluate_ast(parsed_body, memory_manager, current_dir)
    # A function/class name used bare (no `$$`, no call parentheses) used to leak the raw
    # internal definition object — its full body/block content. That capture path is gone:
    # a reference now requires `$$name` (returns a Pointer), and invoking it requires
    # `$name(...)`. Pointer._raw() bypasses this check on purpose (it's the only place
    # allowed to hold the raw object, wrapped behind the Pointer's simplified interface).
    if isinstance(result, (FunctionDefinition, ClassDefinition)):
        kind = "class" if isinstance(result, ClassDefinition) else "function"
        raise TypeError(
            f"'{result.name}' is a {kind} and cannot be used directly here; capture a "
            f"reference with $${result.name}, or call it with ${result.name}(...)"
        )
    return result


def evaluate_dollar_expression(token: str, memory_manager: MemoryManager, current_dir: Path) -> Value:
    token = token.strip()
    if not token:
        raise SyntaxError("'$' expression cannot be empty")
    if token.endswith(")") and "(" in token:
        function_name, args_text = token.split("(", 1)
        function_name = function_name.strip()
        args_text = args_text[:-1].strip()
        if memory_manager.has(function_name):
            function_value = memory_manager.get(function_name)
        else:
            raise NameError(f"Function or class not declared: {function_name}")
        if isinstance(function_value, FunctionDefinition):
            args = [evaluate_expression(arg, memory_manager, current_dir)
                    for arg in split_call_arguments(args_text)]
            return function_value.call(args, memory_manager, current_dir, source_path=function_value.source_path)
        if isinstance(function_value, ClassDefinition):
            args = [evaluate_expression(arg, memory_manager, current_dir)
                    for arg in split_call_arguments(args_text)]
            return function_value.instantiate(args, memory_manager, current_dir, source_path=function_value.source_path)
        if callable(function_value):
            args = [evaluate_expression(arg, memory_manager, current_dir)
                    for arg in split_call_arguments(args_text)]
            return function_value(*args)
        raise TypeError(f"Symbol '{function_name}' exists but is not callable")

    # Handle class instantiation without arguments: $ClassName
    if memory_manager.has(token):
        value = memory_manager.get(token)
        if isinstance(value, ClassDefinition):
            return value.instantiate([], memory_manager, current_dir, source_path=value.source_path)

    return memory_manager.get(token)


def assign_variable(source: str, memory_manager: MemoryManager, current_dir: Path) -> None:
    is_ready = False
    is_reserved = False
    is_inmutable = False
    source = source.strip()
    # Accept #onready, #reserved, #inmutable and #public in any order, each optional.
    # #inmutable: behaves like a const for direct `$name = ...` (immutable=True), but
    # unlike a real const it CAN still be changed indirectly through a pointer — see
    # MemorySlot.mutable_via_pointer, Pointer.set()/._kind(), and MemoryManager.assign().
    # #public: pure readability counterpart to #reserved — a member is public by
    # default already, so this sets nothing; it's only recognized here so it's
    # consumed as a modifier instead of being mistaken for part of the annotation.
    # #mutable (the explicit default) and #async (variables are not meant to be asynchronous:
    # a value can change at any moment) are consumed and change nothing.
    modifiers, source = split_modifiers(source)
    is_ready = "#onready" in modifiers
    is_reserved = "#reserved" in modifiers
    is_inmutable = "#inmutable" in modifiers

    name, annotation, value_text = parse_variable_declaration(source)
    # Soporte shorthand nombre[tamaño] en la declaración (ej: var lista[2] = ...)
    size_from_name: int | None = None
    m = re.match(r"^([A-Za-z_]\w*)\[(\d+)\]$", name)
    if m:
        name = m.group(1)
        try:
            size_from_name = int(m.group(2))
        except ValueError:
            raise SyntaxError(f"Invalid size in declaration: {m.group(2)}")

    if not annotation:
        raise SyntaxError(f"Invalid var header: missingtype annotation")

    value = evaluate_expression(value_text, memory_manager, current_dir)

    try:
        base_type, max_size, element_type = parse_annotation(annotation)
    except TypeError:
        # Not a primitive/array/dict annotation: fall back to class-name resolution
        # (e.g. `var p: Persona = ...`), validated lazily via MemoryManager.
        base_type, max_size, element_type = _resolve_annotation_for_value(annotation, memory_manager)
    if max_size is None and size_from_name is not None:
        max_size = size_from_name
    if not base_type:
        base_type = infer_type(value)
    # BUGFIX (reported by Katsuo, confirmed by regression test below): this used to
    # skip creating the slot entirely whenever a `var` declaration evaluated to NULL
    # (originally for ANY such value, later narrowed — still wrongly — to only a
    # literal `= NULL` in the source). The intent was apparently to let a class field
    # like `var pos: vec2i = NULL` stay an unmaterialized placeholder until `init()`
    # assigns it a real value. But `var`/assignment already handles that fine without
    # any special-casing (assign() below just updates the slot once it has one), and
    # skipping creation broke the far more common and completely ordinary pattern of
    # a module-level variable declared once and assigned later — especially when that
    # later assignment happens inside a nested `if`/`while`/`for` block: the skipped
    # declaration meant NO slot existed at the outer/global scope, so the later
    # `$name = value` auto-created one scoped to that inner block instead (there was
    # nothing at an outer scope for assign() to find and update) — and it vanished
    # the moment the block ended, so any use of the variable afterwards raised
    # "Variable not declared: name" even though it had clearly been assigned "long
    # before", just inside a block. A `var` declaration should always create its
    # slot immediately, NULL value or not — exactly like every other value.

    # Only matters when base_type ends up "int"/"float" and the value needs
    # int<->float coercion; harmless (ignored) otherwise. See allocate()/assign().
    source_bits = _infer_source_numeric_bits(value_text, memory_manager)
    if name in memory_manager._slots and not is_ready:
        memory_manager.assign(name, value, base_type, source_bits=source_bits)
    else:
        # #inmutable declared with NULL starts out mutable (inmutable_pending=True) and
        # locks itself the first time assign()/Pointer.set() gives it a real value —
        # see MemorySlot.inmutable_pending and the matching check in assign(). Declared
        # with a real value right away, it locks immediately as #inmutable always has.
        value_is_null = value is None
        memory_manager.allocate(
            name, base_type, value, immutable=is_inmutable and not value_is_null,
            max_size=max_size, element_type=element_type, is_ready=is_ready,
            defined_line=_CURRENT_LINE, is_reserved=is_reserved, source_bits=source_bits,
            mutable_via_pointer=is_inmutable, inmutable_pending=is_inmutable and value_is_null,
        )


def assign_constant(source: str, memory_manager: MemoryManager, current_dir: Path) -> None:
    is_ready = False
    is_reserved = False
    # Any other tag (#public, #mutable, #inmutable — a const already is —, #async) changes nothing.
    modifiers, source = split_modifiers(source)
    is_ready = "#onready" in modifiers
    is_reserved = "#reserved" in modifiers

    name, annotation, value_text = parse_constant_declaration(source)

    # Soporte shorthand nombre[tamaño] en la declaración (ej: const lista[2] = ...)
    size_from_name: int | None = None
    m = re.match(r"^([A-Za-z_]\w*)\[(\d+)\]$", name)
    if m:
        name = m.group(1)
        try:
            size_from_name = int(m.group(2))
        except ValueError:
            raise SyntaxError(f"Invalid size in declaration: {m.group(2)}")

    if not annotation:
        raise SyntaxError(f"Invalid const header: missing type annotation")

    value = evaluate_expression(value_text, memory_manager, current_dir)

    try:
        base_type, max_size, element_type = parse_annotation(annotation)
    except TypeError:
        base_type, max_size, element_type = _resolve_annotation_for_value(annotation, memory_manager)
    if max_size is None and size_from_name is not None:
        max_size = size_from_name
    if not base_type:
        base_type = infer_type(value)

    if value is None and not memory_manager.has(name):
        return

    source_bits = _infer_source_numeric_bits(value_text, memory_manager)
    memory_manager.allocate(name, base_type, value, immutable=True, max_size=max_size, element_type=element_type, is_ready=is_ready, defined_line=_CURRENT_LINE, is_reserved=is_reserved, source_bits=source_bits)


def assign_to_variable(target: str, expression: str, memory_manager: MemoryManager, current_dir: Path) -> None:
    value = evaluate_expression(expression, memory_manager, current_dir)
    # Source bit width for the int<->float coercion-matching rule (see allocate()/
    # assign()): only meaningful when `expression` is a bare reference to a declared
    # int/float variable — harmless/ignored otherwise (see _infer_source_numeric_bits).
    source_bits = _infer_source_numeric_bits(expression, memory_manager)
    if target.startswith("$$"):
        assign_target_expression(target[2:], value, memory_manager, current_dir, source_bits=source_bits)
        return
    # NOTE: this used to be `target[1:] if target.startswith("$") else target` — stripping
    # only the leading `$`. That left any OTHER `$` inside the target untouched, e.g. the
    # index in `$numbers[$j] = ...` — normalized_target came out as "numbers[$j]", which
    # isn't valid Python syntax (`$` isn't a token), so parse_cached_expression() always
    # raised SyntaxError for a dynamic-index target. That sent EVERY such assignment down
    # the except-branch below, which — finding no variable literally named "numbers[$j]" —
    # silently allocated a new bogus global slot with that exact string as its name instead
    # of ever touching the array. Net effect: `$arr[$i] = x` inside a loop silently did
    # nothing to `arr`, while the exact same line with a literal index (`$arr[0] = x`)
    # worked fine — because a literal index has no inner `$` to mishandle. Using the same
    # transform evaluate_expression()/assign_target_expression() already use elsewhere
    # (strip pointer syntax, then every `$` before an identifier) fixes this for good.
    normalized_target = replace_pointer_syntax(target.strip())
    normalized_target = re.sub(r"\$(?=[A-Za-z_])", "", normalized_target)
    try:
        parsed = parse_cached_expression(normalized_target)
    except SyntaxError:
        if memory_manager.has(normalized_target):
            current = memory_manager.get(normalized_target)
            if isinstance(current, Pointer):
                current.set(value)
                return
        # BUGFIX (reported by Katsuo, confirmed by regression test below): this used to
        # catch NameError here and silently `allocate()` a brand-new slot instead —
        # meaning `$typo_name = 10` on a name that was never `var`/`const`-declared
        # anywhere just quietly created it, no error, no warning. That directly
        # contradicts the language's own core premise ("all variables must be declared
        # with a type", §1 of the manual) and made `except $$NameError` around a plain
        # assignment completely dead code: the exact mistake (assigning to an
        # undeclared name) that NameError exists to catch could never actually raise
        # one from this path. `$name = value` now requires `name` to already exist,
        # exactly like every other assignment in the language — declare it first with
        # `var`/`const`.
        memory_manager.assign(normalized_target, value, source_bits=source_bits)
        return

    if isinstance(parsed, ast.Name):
        # `$name = value` on a slot currently holding a Pointer dereferences through it
        # (mutates whatever it points to) instead of overwriting the pointer itself.
        # To rebind the pointer's own slot, use `$$name = ...` (see the `$$` branch above).
        if memory_manager.has(parsed.id):
            current = memory_manager.get(parsed.id)
            if isinstance(current, Pointer):
                current.set(value)
                return
        # See the identical BUGFIX note in the SyntaxError branch above — same silent
        # auto-declare removed here for the common case (a target that DOES parse as a
        # plain Python identifier, which is nearly every assignment in practice).
        memory_manager.assign(parsed.id, value, source_bits=source_bits)
        return
    if isinstance(parsed, ast.Subscript):
        container = evaluate_ast(parsed.value, memory_manager, current_dir)
        key = evaluate_ast(parsed.slice, memory_manager, current_dir)
        if isinstance(container, dict):
            if "__fields__" in container and isinstance(key, str):
                if key in container.get("__reserved__", set()):
                    container.setdefault("__reserved_fields__", {})[key] = value
                else:
                    container.setdefault("__fields__", {})[key] = value
            else:
                container[key] = value
            return
        if isinstance(container, list):
            container[key] = value
            return
        setattr(container, key, value)
        return
    if isinstance(parsed, ast.Attribute):
        container = evaluate_ast(parsed.value, memory_manager, current_dir)
        if isinstance(container, dict):
            if parsed.attr in ("__class__", "__body__", "__fields__"):
                container[parsed.attr] = value
            elif parsed.attr in container.get("__reserved__", set()):
                container.setdefault("__reserved_fields__", {})[parsed.attr] = value
            else:
                container.setdefault("__fields__", {})[parsed.attr] = value
            return
        if isinstance(container, Pointer) and parsed.attr == "value":
            # `$p.value = expr`: go through .set() directly (instead of the property
            # setter via setattr) so the source bit width traced above actually reaches
            # the pointer write — it's what turns the bit-width mismatch warning from
            # the generic "type mismatch" message into the specific "N-bit float/int
            # through a pointer" one (see Pointer.set()/MemoryManager.assign()).
            container.set(value, source_bits=source_bits)
            return
        setattr(container, parsed.attr, value)
        return

    memory_manager.assign(normalized_target, value, source_bits=source_bits)


def assign_value_to_variable(target: str, value: Value, memory_manager: MemoryManager, current_dir: Path) -> None:
    if target.startswith("$$"):
        assign_target_expression(target[2:], value, memory_manager, current_dir)
        return
    normalized_target = target[1:] if target.startswith("$") else target
    normalized_target = replace_pointer_syntax(normalized_target)
    normalized_target = re.sub(r"\$(?=[A-Za-z_])", "", normalized_target)
    try:
        parsed = ast.parse(normalized_target, mode="eval").body
    except SyntaxError:
        if memory_manager.has(normalized_target):
            current = memory_manager.get(normalized_target)
            if isinstance(current, Pointer):
                current.set(value)
                return
        memory_manager.assign(normalized_target, value)
        return

    if isinstance(parsed, ast.Name):
        # Same dereference-through-pointer rule as assign_to_variable() above.
        if memory_manager.has(parsed.id):
            current = memory_manager.get(parsed.id)
            if isinstance(current, Pointer):
                current.set(value)
                return
        memory_manager.assign(parsed.id, value)
        return
    if isinstance(parsed, ast.Subscript):
        container = evaluate_ast(parsed.value, memory_manager, current_dir)
        key = evaluate_ast(parsed.slice, memory_manager, current_dir)
        if isinstance(container, dict):
            if "__fields__" in container and isinstance(key, str):
                if key in container.get("__reserved__", set()):
                    container.setdefault("__reserved_fields__", {})[key] = value
                else:
                    container.setdefault("__fields__", {})[key] = value
            else:
                container[key] = value
            return
        if isinstance(container, list):
            container[key] = value
            return
        setattr(container, key, value)
        return
    if isinstance(parsed, ast.Attribute):
        container = evaluate_ast(parsed.value, memory_manager, current_dir)
        if isinstance(container, dict):
            if parsed.attr in ("__class__", "__body__", "__fields__"):
                container[parsed.attr] = value
            elif parsed.attr in container.get("__reserved__", set()):
                container.setdefault("__reserved_fields__", {})[parsed.attr] = value
            else:
                container.setdefault("__fields__", {})[parsed.attr] = value
            return
        setattr(container, parsed.attr, value)
        return

    memory_manager.assign(normalized_target, value)


def define_function(header: str, body: list[str], memory_manager: MemoryManager, source_path: Path | None = None, is_reserved: bool = False, is_onready: bool = False, is_async: bool = False) -> None:
    name, params, return_type = parse_function_header(header)

    # Validate return type annotation. "NULL" is kept as a sentinel (no return value expected).
    # Everything else (primitives, array[T][N], str[N], dict[V][N], class names, multi-type) is
    # validated via parse_annotation/class lookup, mirroring parameter annotations.
    return_base, return_max_size, return_element_type = (return_type, None, None)
    if return_type not in ("NULL", "any"):
        try:
            return_base, return_max_size, return_element_type = parse_annotation(return_type)
        except TypeError:
            # Not a primitive/array/dict annotation -> might be a class name; validated lazily at
            # return time (the class may be defined after this function in the source).
            return_base, return_max_size, return_element_type = return_type.strip(), None, None

    # Validate parameter type annotations using parse_annotation (handles array[T][N], str[N], etc.)
    # Unrecognized bare identifiers are treated as class-name annotations and validated lazily.
    for param in params:
        if ":" in param:
            _pname, _ptype_raw = param.split(":", 1)
            _ptype_clean = _ptype_raw.strip()
            if _ptype_clean and _ptype_clean.lower() not in TYPE_MAP and _ptype_clean.lower() != "any":
                try:
                    parse_annotation(_ptype_clean)
                except TypeError:
                    if not is_valid_identifier(_ptype_clean):
                        raise TypeError(
                            f"Function '{name}': invalid type annotation '{_ptype_clean}' for parameter '{_pname.strip()}'"
                        )

    func_def = FunctionDefinition(
        name=name, params=params, body=body, return_type=return_base,
        return_max_size=return_max_size, return_element_type=return_element_type,
        return_type_raw=return_type, source_path=source_path, defined_line=_CURRENT_LINE,
        defining_memory=memory_manager, is_onready=is_onready, is_async=is_async,
    )
    memory_manager.allocate(name, "any", func_def, defined_line=_CURRENT_LINE, is_reserved=is_reserved)


def define_class(header: str, body: list[str], memory_manager: MemoryManager, source_path: Path | None = None, is_reserved: bool = False) -> None:
    name, parent_class = parse_class_header(header)
    class_def = ClassDefinition(
        name=name, body=body, source_path=source_path, parent_class=parent_class,
        defined_line=_CURRENT_LINE, is_reserved=is_reserved, defining_memory=memory_manager,
    )
    memory_manager.allocate(name, "any", class_def, defined_line=_CURRENT_LINE, is_reserved=is_reserved)


def parse_enum_header(line: str) -> tuple[str, str]:
    # Format: enum Name[: type] = {...}
    # Type annotation is optional; enums are always stored as int internally.
    header = line.strip()[len("enum"):].strip()

    if ":" in header:
        name, rest = header.split(":", 1)
        name = name.strip()
        if "=" in rest:
            enum_type = rest.split("=", 1)[0].strip()
        else:
            enum_type = rest.strip()
    else:
        name = header.split("=", 1)[0].strip() if "=" in header else header.strip()
        enum_type = "int"  # Enums are always integers internally

    return name, enum_type


def define_enum_line(line: str, memory_manager: MemoryManager, source_path: Path | None = None, is_reserved: bool = False) -> None:
    # Parse: enum Name[: type] = {VALUE1, VALUE2, ...}
    # Type annotation is optional; enums are always stored as int internally.
    header = line.strip()[len("enum"):].strip()

    if "=" not in header:
        raise SyntaxError("Enum definition requires '=' and values")

    name_part, values_part = header.split("=", 1)

    if ":" in name_part:
        name, enum_type = name_part.split(":", 1)
        name = name.strip()
        enum_type = enum_type.strip()
    else:
        name = name_part.strip()
        enum_type = "int"  # Enums are always integers internally
    values_part = values_part.strip()

    # Parse the values dictionary from {...}
    enum_values: dict[str, Any] = {}

    # Remove braces if present
    if values_part.startswith("{") and values_part.endswith("}"):
        values_part = values_part[1:-1]

    # Split by comma and add each value
    for value in values_part.split(","):
        value = value.strip()
        if value:
            enum_values[value] = len(enum_values)

    enum_def = EnumDefinition(name=name, values=enum_values, source_path=source_path)
    memory_manager.allocate(name, "any", enum_def, is_reserved=is_reserved)


def define_event_line(line: str, memory_manager: MemoryManager, source_path: Path | None = None, is_reserved: bool = False) -> None:
    name, params = parse_event_header(line)
    event_def = EventDefinition(name=name, params=params, source_path=source_path)
    memory_manager.allocate(name, "any", event_def, defined_line=_CURRENT_LINE, is_reserved=is_reserved)


def execute_block(lines: list[str], memory_manager: MemoryManager, current_dir: Path, trace: bool = True, source_path: Path | None = None, line_offset: int = 0) -> None:
    process_source_lines(lines, memory_manager, current_dir, trace=trace, source_path=source_path, line_offset=line_offset)


def evaluate_condition(expression: str, memory_manager: MemoryManager, current_dir: Path) -> bool:
    result = evaluate_expression(expression, memory_manager, current_dir)
    # Accept any truthy/falsy value, not just strict bool.
    # This allows: if $lista, if $texto, if $x == "", if $d == {}, etc.
    return bool(result)


def execute_if_group(groups: list[tuple[str | None, list[str]]], memory_manager: MemoryManager, current_dir: Path, trace: bool = True, source_path: Path | None = None, line_offset: int = 0) -> None:
    # Accumulate the offset for each branch as we skip past earlier ones.
    branch_offset = line_offset
    for condition, body in groups:
        if condition is None or evaluate_condition(condition, memory_manager, current_dir):
            block_memory = MemoryManager(parent=memory_manager)
            try:
                execute_block(body, block_memory, current_dir, trace=trace, source_path=source_path,
                              line_offset=branch_offset)
            finally:
                block_memory.release_block_variables(set(block_memory._slots.keys()))
            return
        branch_offset += len(body) + 1  # +1 for the elseif/else header line


def execute_match(subject_expression: str, cases: list[tuple[list[str] | None, list[str]]], memory_manager: MemoryManager, current_dir: Path, trace: bool = True, source_path: Path | None = None, line_offset: int = 0) -> None:
    # Evaluate the subject once; each case label is compared against this value
    # with `==`, exactly like `if $sujeto == etiqueta`. No fallthrough: the first
    # matching case (or `else`, if none matched before it) runs and match returns.
    subject_value = evaluate_expression(subject_expression, memory_manager, current_dir)
    branch_offset = line_offset
    for labels, body in cases:
        matched = labels is None
        if not matched:
            for label_expression in labels:
                if evaluate_expression(label_expression, memory_manager, current_dir) == subject_value:
                    matched = True
                    break
        if matched:
            block_memory = MemoryManager(parent=memory_manager)
            try:
                execute_block(body, block_memory, current_dir, trace=trace, source_path=source_path,
                              line_offset=branch_offset)
            finally:
                block_memory.release_block_variables(set(block_memory._slots.keys()))
            return
        branch_offset += len(body) + 1  # +1 for the case-label header line


def execute_while(condition: str, body: list[str], memory_manager: MemoryManager, current_dir: Path, trace: bool = True, source_path: Path | None = None, line_offset: int = 0) -> None:
    loop_memory = MemoryManager(parent=memory_manager)
    try:
        while evaluate_condition(condition, memory_manager, current_dir):
            try:
                # 'loop' restarts THIS SAME pass through the body from the top, without
                # going back to re-check the while condition — that's what actually makes
                # it different from 'continue' (which does re-check the condition). The
                # inner `while True` is what gives 'loop' somewhere to land that isn't
                # the outer condition check.
                while True:
                    try:
                        execute_block(body, loop_memory, current_dir, trace=trace, source_path=source_path,
                                      line_offset=line_offset)
                    except LoopSignal:
                        continue
                    break
            except ContinueSignal:
                continue
            except BreakSignal:
                break
    finally:
        loop_memory.release_block_variables(set(loop_memory._slots.keys()))


def execute_for(target: str, source_expression: str, body: list[str], memory_manager: MemoryManager, current_dir: Path, trace: bool = True, source_path: Path | None = None, line_offset: int = 0, target_annotation: str = "") -> None:
    iterable = evaluate_expression(source_expression, memory_manager, current_dir)
    if isinstance(iterable, dict):
        iterator = list(iterable.keys())
    elif isinstance(iterable, EnumDefinition):
        # Declared members only, in declaration order — never the implicit `.null`
        # sentinel (see EnumDefinition.null_value), since it doesn't represent an
        # actual value stored from the enumeration.
        iterator = list(iterable.values.values())
    elif isinstance(iterable, (list, tuple, range, str)):
        iterator = iterable
    elif hasattr(iterable, "__iter__"):
        iterator = iterable
    else:
        raise TypeError("For-loop source is not iterable")

    loop_memory = MemoryManager(parent=memory_manager)

    # Resolve the loop variable's declared type once.
    # Empty annotation means untyped ("any"), matching the previous behavior.
    target_base = "any"
    if target_annotation.strip():
        target_base, _t_max, _t_elem = _resolve_annotation_for_value(target_annotation, loop_memory)

    try:
        for item in iterator:
            if target_base != "any":
                _validate_class_annotation(target_base, item, loop_memory, context=f"For-loop variable '{target}'")
                if (target_base in TYPE_MAP or "," in target_base) and item is not None:
                    allowed = [TYPE_MAP[t.strip()] for t in target_base.split(",") if t.strip() in TYPE_MAP]
                    if allowed and not any(isinstance(item, t) for t in allowed):
                        raise TypeError(
                            f"For-loop variable '{target}' declared as '{target_annotation.strip()}', "
                            f"but got {type(item).__name__}"
                        )
            if loop_memory.has_local(target):
                if loop_memory._slots[target].is_ready:
                    if loop_memory._slots[target].value != item:
                        loop_memory.assign(target, item)
                else:
                    loop_memory.assign(target, item)
            else:
                loop_memory.allocate(target, target_base, item)
            try:
                # 'loop' restarts THIS SAME pass through the body from the top, keeping
                # the SAME item and without advancing to the next one — that's what
                # actually makes it different from 'continue' (which moves on to the
                # next item in the iterator).
                while True:
                    try:
                        execute_block(body, loop_memory, current_dir, trace=trace, source_path=source_path,
                                      line_offset=line_offset)
                    except LoopSignal:
                        continue
                    break
            except ContinueSignal:
                continue
            except BreakSignal:
                break
    finally:
        loop_memory.release_block_variables(set(loop_memory._slots.keys()))


def is_valid_identifier(name: str) -> bool:
    # Verifica si un nombre es un identificador válido
    if not name:
        return False
    if not name[0].isalpha() and name[0] != '_':
        return False
    return all(c.isalnum() or c == '_' for c in name)


# Cache of `remove_comments()` results keyed by id() of the input `lines` list.
# The huge win this targets: a while/for loop's body is the exact same list
# object on every single iteration (collected once by collect_block, then
# reused unchanged by the Python-level loop in execute_while/execute_for), yet
# prepare_source_lines() used to re-scan and re-strip comments from that same
# static text on every iteration — for a loop with N iterations, the same
# handful of lines got fully re-parsed N times over for zero benefit, since
# the source text never changes between iterations. Each cache entry stores
# the `lines` object itself alongside the result, so a lookup can confirm with
# `is` that this is really the same list before trusting the cached value —
# guarding against the (very unlikely) case where the original list was
# garbage-collected and a new, unrelated list happens to get the same id().
_REMOVE_COMMENTS_CACHE: dict[int, tuple[list[str], list[str]]] = {}


def _remove_comments_cached(lines: list[str]) -> list[str]:
    cache_key = id(lines)
    cached = _REMOVE_COMMENTS_CACHE.get(cache_key)
    if cached is not None and cached[0] is lines:
        return cached[1]
    cleaned = remove_comments(lines)
    _REMOVE_COMMENTS_CACHE[cache_key] = (lines, cleaned)
    return cleaned


def prepare_source_lines(lines: list[str], memory_manager: MemoryManager, current_dir: Path) -> list[str]:
    """Remove comments and run #onready declarations before normal execution."""
    if lines and lines[0].startswith("#!"):
        lines = lines[1:]

    lines = _remove_comments_cached(lines)
    processed_lines: list[str] = []
    for raw_line in lines:
        # `remove_comments()` already stripped every comment (both `--` and
        # `!*...!*`) from `lines` above, so `raw_line` is already comment-free
        # here — a plain `.strip()` is enough to check for a `#onready`
        # prefix. Re-running the full `strip_comments()` scanner on top of an
        # already-clean line was pure redundant work (a second full
        # character-by-character pass finding nothing left to strip).
        line = raw_line.strip()
        if process_onready_declaration(line, raw_line, memory_manager, current_dir):
            continue
        processed_lines.append(raw_line)
    return processed_lines


def process_onready_declaration(line: str, raw_line: str, memory_manager: MemoryManager, current_dir: Path) -> bool:
    if not line.startswith("#"):
        return False
    # `#onready enum` / `#onready event`, with any other tags before or after #onready: the
    # definition happens before the rest of the code runs, so it can be used above the line
    # that declares it.
    modifiers, rest = split_modifiers(line)
    if "#onready" in modifiers and rest.startswith(("enum ", "event ")):
        if rest.startswith("enum "):
            define_enum_line(rest, memory_manager, is_reserved="#reserved" in modifiers)
        else:
            define_event_line(rest, memory_manager, is_reserved="#reserved" in modifiers)
        return True
    if not line.startswith("#onready") or len(line.split()) <= 1:
        return False

    token = line.split()[1]
    if token == "var":
        assign_variable(strip_comments(raw_line), memory_manager, current_dir)
        return True
    if token == "const":
        assign_constant(strip_comments(raw_line), memory_manager, current_dir)
        return True
    return False


# Every `#tag` that can precede a declaration. Which ones MEAN something depends on what they
# precede (a `var` honours #reserved/#onready/#inmutable; a `func` honours #reserved/#onready/
# #async; an `enum` or `event` honours #reserved/#onready); all the others are consumed and have
# no effect there — never an error — so the same tag line can be moved between declarations.
_MODIFIER_TAGS = ("#reserved", "#public", "#onready", "#inmutable", "#mutable", "#async")


def split_modifiers(text: str) -> tuple[set[str], str]:
    """Consumes any number of leading `#tags`, in any order. Returns (tags found, the rest)."""
    found: set[str] = set()
    rest = text.strip()
    while rest.startswith("#"):
        for tag in _MODIFIER_TAGS:
            if rest.startswith(tag) and (len(rest) == len(tag) or not (rest[len(tag)].isalnum() or rest[len(tag)] == "_")):
                found.add(tag)
                rest = rest[len(tag):].strip()
                break
        else:
            break
    return found, rest


def should_skip_line(line: str) -> bool:
    return is_blank(line) or is_comment(line)


def trace_statement(index: int, line: str, trace: bool) -> None:
    if trace:
        print(f"{index + 1:4}: {line}")


def execute_flow_statement(line: str, memory_manager: MemoryManager, current_dir: Path) -> bool:
    if line.upper() == "PASS":
        return True
    if line == "continue":
        raise ContinueSignal()
    if line == "break":
        raise BreakSignal()
    if line == "loop":
        raise LoopSignal()
    if line.startswith("return"):
        return_value = evaluate_expression(line[len("return"):].strip(), memory_manager, current_dir)
        if SHOW_RETURNS:
            if isinstance(return_value, (dict, list)):
                print(f"--> return: {_display_repr(return_value)}")
            else:
                print(f"--> return: {return_value!r}")
        raise ReturnSignal(return_value)
    return False


def execute_declaration_statement(line: str, memory_manager: MemoryManager, current_dir: Path) -> bool:
    # Peek past optional #reserved/#public/#onready/#inmutable tags (in any order) to
    # find the real keyword. assign_variable()/assign_constant() re-parse these
    # modifiers themselves from the original `line` below — this loop only exists so
    # the "var "/"const " check isn't fooled by a leading tag it doesn't recognize.
    probe = split_modifiers(line)[1]
    if probe.startswith("var "):
        assign_variable(line, memory_manager, current_dir)
        return True
    if probe.startswith("const "):
        assign_constant(line, memory_manager, current_dir)
        return True
    return False


def execute_import_statement(line: str, memory_manager: MemoryManager, current_dir: Path, importer_lines: list[str] | None = None) -> bool:
    if line.startswith("@use "):
        paths, alias = parse_use_statement(line)
        for path_text in paths:
            file_path = resolve_path(path_text, current_dir)
            if alias is not None:
                # `@use X @as Y` is just `@from X @as Y` under another name — both mean
                # "load X, but keep its exposed symbols under one namespace instead of
                # spilling them into this scope directly". See parse_use_statement()
                # for why this only ever happens with exactly one path.
                execute_from(file_path, alias, memory_manager, importer_lines=importer_lines)
            else:
                execute_use(file_path, memory_manager, importer_lines=importer_lines)
        return True
    if line.startswith("@from "):
        include_path, symbol_names, alias = parse_from_statement(line)
        file_path = resolve_path(include_path, current_dir)
        if symbol_names is not None:
            execute_from_selective(file_path, symbol_names, alias, memory_manager, importer_lines=importer_lines)
        else:
            execute_from(file_path, alias, memory_manager, importer_lines=importer_lines)
        return True
    return False


def execute_definition_statement(
    line: str,
    lines: list[str],
    index: int,
    memory_manager: MemoryManager,
    source_path: Path | None = None,
) -> int | None:
    # Tags, in any order. What each one means depends on the definition it precedes:
    #   func   #reserved (private to the script) · #onready (memoize results) · #async
    #   class  #reserved
    #   enum / event  #reserved (private to the script, or to the class when declared inside
    #          one) · #onready (declared before the rest of the code runs — hoisted by
    #          process_onready_declaration, never reaching this point)
    # #public (the default), #mutable and #inmutable ("can't change" has no meaning for an enum
    # or an event) are consumed and do nothing; so is #async on a class, enum or event.
    modifiers, probe = split_modifiers(line)
    is_reserved = "#reserved" in modifiers
    is_onready = "#onready" in modifiers
    is_async = "#async" in modifiers

    if probe.startswith("func "):
        block, next_index = collect_block(lines, index)
        define_function(probe, block, memory_manager, source_path=source_path, is_reserved=is_reserved, is_onready=is_onready, is_async=is_async)
        return next_index
    if probe.startswith("class "):
        block, next_index = collect_block(lines, index)
        define_class(probe, block, memory_manager, source_path=source_path, is_reserved=is_reserved)
        return next_index
    if probe.startswith("enum "):
        define_enum_line(probe, memory_manager, source_path=source_path, is_reserved=is_reserved)
        return index + 1
    if probe.startswith("event "):
        define_event_line(probe, memory_manager, source_path=source_path, is_reserved=is_reserved)
        return index + 1
    return None


def execute_try_block(
    lines: list[str],
    index: int,
    memory_manager: MemoryManager,
    current_dir: Path,
    trace: bool = True,
    source_path: Path | None = None,
    line_offset: int = 0,
) -> int:
    body, catch_header, catch_body, next_index = collect_try_block(lines, index)
    try:
        execute_block(body, memory_manager, current_dir, trace=trace, source_path=source_path,
                      line_offset=line_offset + index + 1)
    except _CONTROL_FLOW_SIGNALS:
        # return/break/continue/loop must pass straight through — never treated as an
        # error a catch/except clause could match or suppress (see _CONTROL_FLOW_SIGNALS).
        raise
    except Exception as exc:
        if catch_header is None:
            # No catch/except clause at all: nothing to filter against, nothing to run.
            raise
        error_types, capture_var = parse_catch_header(catch_header)
        if error_types and not any(_error_type_matches(exc, requested) for requested in error_types):
            # `except SomeSpecificType -> e` only suppresses that type (or a subclass of
            # it, e.g. `except LookupError` also catches IndexError/KeyError) — anything
            # else keeps propagating, exactly like a plain `except SomeType` would in
            # every other language that has typed catches.
            raise
        if capture_var:
            message = format_error(exc)
            if memory_manager.has_local(capture_var):
                memory_manager.assign(capture_var, message)
            else:
                memory_manager.allocate(capture_var, "str", message, is_ready=True)
        # An intentionally empty catch/except body (`catch\nend`) is a deliberate
        # "suppress and do nothing" — execute_block on an empty list is a harmless no-op,
        # so it's never treated the same as "there was no catch clause at all" above.
        execute_block(catch_body, memory_manager, current_dir, trace=trace, source_path=source_path,
                      line_offset=line_offset + index + 1 + len(body) + 1)
    return next_index


def execute_control_block_statement(
    line: str,
    lines: list[str],
    index: int,
    memory_manager: MemoryManager,
    current_dir: Path,
    trace: bool = True,
    source_path: Path | None = None,
    line_offset: int = 0,
) -> int | None:
    if line.startswith("if "):
        groups, next_index = collect_if_group(lines, index)
        execute_if_group(groups, memory_manager, current_dir, trace=trace, source_path=source_path,
                         line_offset=line_offset + index + 1)
        return next_index
    if line == "try" or line.startswith("try "):
        return execute_try_block(lines, index, memory_manager, current_dir, trace=trace, source_path=source_path,
                                 line_offset=line_offset)
    if line.startswith("while "):
        block, next_index = collect_block(lines, index)
        condition = line[len("while"):].strip()
        execute_while(condition, block, memory_manager, current_dir, trace=trace, source_path=source_path,
                      line_offset=line_offset + index + 1)
        return next_index
    if line.startswith("for "):
        block, next_index = collect_block(lines, index)
        target, target_annotation, source_expression = parse_for_header(line)
        execute_for(target, source_expression, block, memory_manager, current_dir, trace=trace, source_path=source_path,
                    line_offset=line_offset + index + 1, target_annotation=target_annotation)
        return next_index
    if line.startswith("match "):
        subject_expression, cases, next_index = collect_match_block(lines, index)
        execute_match(subject_expression, cases, memory_manager, current_dir, trace=trace, source_path=source_path,
                      line_offset=line_offset + index + 1)
        return next_index
    return None


def _split_top_level_commas(text: str) -> list[str]:
    """Split `text` on commas that aren't nested inside (), [], or {} — used for
    `free($$a, $$b, $$c)` so a target expression that itself contains a comma inside
    brackets (unlikely for `free`, but consistent with how the rest of the language
    treats comma-separated lists) doesn't get split in the wrong place."""
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    for char in text:
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        if char == "," and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
    parts.append("".join(current))
    return [p.strip() for p in parts if p.strip()]


def _free_single_target(arg_text: str, memory_manager: MemoryManager, current_dir: Path) -> None:
    if arg_text.startswith("$$"):
        # Preferred form: `$free($$name)` — the same `$$` reference syntax used
        # everywhere else in the language (pointer creation, event.connect(), selective
        # imports) to mean "a reference to this named symbol", rather than its value.
        # Freeing whatever it resolves to works uniformly for a plain variable, a
        # function, a class, an event, or an imported module namespace (`@from ... @as
        # alias`) — MemoryManager doesn't distinguish slot "kinds" for release purposes,
        # only names.
        pointer = Pointer(target=arg_text[2:].strip(), memory_manager=memory_manager, current_dir=current_dir)
        target = pointer.name
    else:
        # Backward-compatible form: `$free($name)` / `free name` — at most one leading
        # `$` to strip, same as before this change.
        target = arg_text[1:] if arg_text.startswith("$") else arg_text
        if memory_manager.has(target):
            current_value = memory_manager.get(target)
            if isinstance(current_value, Pointer):
                # `$free($p)` where `p` already holds a pointer (e.g. from an earlier
                # `var p: ptr = $$init`) — free what IT points to, not the `p` slot itself.
                target = current_value.name

    if memory_manager.has(target):
        memory_manager.release(target)
        return
    raise NameError(f"free: '{target}' not found")


def execute_free_statement(line: str, memory_manager: MemoryManager, current_dir: Path) -> bool:
    normalized = line[1:] if line.startswith("$") else line
    if not (normalized.startswith("free ") or normalized.startswith("free(")):
        return False

    arg_text = normalized[len("free"):].strip()
    if arg_text.startswith("(") and arg_text.endswith(")"):
        arg_text = arg_text[1:-1].strip()

    # `free($$a, $$b, $$c)` (or the bare-name / already-a-pointer-variable forms, mixed
    # freely): one or several targets, comma-separated — each freed independently, in
    # the order given.
    for single_target in _split_top_level_commas(arg_text):
        _free_single_target(single_target, memory_manager, current_dir)
    return True


def execute_expand_memory_statement(line: str, memory_manager: MemoryManager, current_dir: Path) -> bool:
    normalized = line[1:] if line.startswith("$") else line
    if not (normalized.startswith("expand_memory ") or normalized.startswith("expand_memory(")):
        return False

    raw = normalized.split("(", 1)[-1].rstrip(")").strip() if "(" in normalized else normalized[len("expand_memory"):].strip()
    try:
        extra = int(evaluate_expression(raw, memory_manager, current_dir))
    except Exception:
        raise ValueError(f"expand_memory: expected integer, got '{raw}'")
    if extra <= 0:
        raise ValueError(f"expand_memory: value must be positive, got {extra}")
    new_max = memory_manager.max_slots + extra
    import sys as _sys
    print(
        f"Warning: expand_memory({extra}) — memory slots expanded "
        f"from {memory_manager.max_slots} to {new_max}",
        file=_sys.stderr
    )
    memory_manager.max_slots = new_max
    return True


def _execute_breakpoint(memory_manager: MemoryManager, current_dir: Path, source_path: Path | None = None) -> None:
    """Interactive debugger breakpoint.
    Prints current memory state and opens a mini REPL where the user can evaluate
    GBN expressions against the live memory. Type 'continue' or press Ctrl-D to resume."""
    import sys as _sys
    header = "=" * 60
    print(header, file=_sys.stderr)
    print("  BREAKPOINT", file=_sys.stderr)
    if source_path:
        print(f"  File: {source_path}  Line: {_CURRENT_LINE}", file=_sys.stderr)
    print(header, file=_sys.stderr)

    # Print all visible slots (skip builtins and callables)
    from Core.native_io import BUILTIN_FUNCTIONS as _BF
    _builtin_names = set(_BF.keys())
    _mgr: MemoryManager | None = memory_manager
    _scope_label = "local"
    while _mgr is not None:
        slots_to_show = {
            k: v for k, v in _mgr._slots.items()
            if k not in _builtin_names and not callable(v.value)
        }
        if slots_to_show:
            print(f"  [{_scope_label} scope]", file=_sys.stderr)
            for k, slot in slots_to_show.items():
                print(f"    {slot.type_name} {k} = {slot.value!r}", file=_sys.stderr)
        _mgr = _mgr.parent
        _scope_label = "outer"
    print(header, file=_sys.stderr)
    print("  Type a GBN expression to evaluate, or 'continue' / Ctrl-D to resume.", file=_sys.stderr)
    print(header, file=_sys.stderr)

    while True:
        try:
            raw = input("breakpoint> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nResuming...", file=_sys.stderr)
            break
        if raw in ("continue", "cont", "c", "exit", "quit", ""):
            print("Resuming...", file=_sys.stderr)
            break
        try:
            result = evaluate_expression(raw, memory_manager, current_dir)
            print(f"  => {result!r}")
        except Exception as _bp_err:
            print(f"  Error: {_bp_err}", file=_sys.stderr)


def execute_runtime_statement(line: str, memory_manager: MemoryManager, current_dir: Path, source_path: Path | None = None) -> bool:
    if execute_free_statement(line, memory_manager, current_dir):
        return True
    if execute_expand_memory_statement(line, memory_manager, current_dir):
        return True
    # Accept both `$breakpoint()` and `breakpoint()`
    _bp_normalized = line[1:] if line.startswith("$") else line
    if _bp_normalized in ("breakpoint()", "breakpoint"):
        _execute_breakpoint(memory_manager, current_dir, source_path=source_path)
        return True
    if line == "run":
        run_program(memory_manager, current_dir)
        return True
    if line.startswith("await "):
        # Waits for the condition, polling every 10 ms. Whoever runs the `await` is the one that
        # waits: inside an `#async` function (or block) that is just that thread — the rest of the
        # program keeps going —, anywhere else it is the main flow, which stops here. Either way the
        # interpreter is handed to the other threads while waiting, so a main flow that awaits
        # something an async function is about to set cannot deadlock.
        condition = line[len("await"):].strip()
        while not evaluate_condition(condition, memory_manager, current_dir):
            _blocking_call(time.sleep, 0.01)
        return True
    return False


def calculate_compound_value(current_value: Value, right_value: Value, operator: str) -> Value:
    if operator == "+=":
        return current_value + right_value
    if operator == "-=":
        return current_value - right_value
    if operator == "*=":
        return current_value * right_value
    return current_value / right_value


_ASSIGNABLE_DOLLAR_TARGET_CACHE: dict[str, "ast.expr | None"] = {}


def parse_assignable_dollar_target(target: str) -> ast.expr | None:
    if target in _ASSIGNABLE_DOLLAR_TARGET_CACHE:
        return _ASSIGNABLE_DOLLAR_TARGET_CACHE[target]
    normalized_target = replace_pointer_syntax(target[1:])
    normalized_target = re.sub(r"\$(?=[A-Za-z_])", "", normalized_target)
    try:
        parsed_target = parse_cached_expression(normalized_target)
    except SyntaxError:
        parsed_target = None
    if isinstance(parsed_target, ast.Call):
        parsed_target = None
    _ASSIGNABLE_DOLLAR_TARGET_CACHE[target] = parsed_target
    return parsed_target


def is_assignable_dollar_target(target: str) -> bool:
    if target.startswith("$$") and len(target) > 2:
        return True
    if target.startswith("$") and len(target) > 1:
        return parse_assignable_dollar_target(target) is not None
    return False


def execute_compound_assignment(line: str, memory_manager: MemoryManager, current_dir: Path) -> bool:
    if not line.startswith("$"):
        return False

    for operator in ["+=", "-=", "*=", "/="]:
        if operator not in line:
            continue
        target, expression = map(str.strip, line.split(operator, 1))
        if not is_assignable_dollar_target(target):
            continue
        current_expression = target[1:] if target.startswith("$$") else target
        current_value = evaluate_expression(current_expression, memory_manager, current_dir)
        if isinstance(current_value, Pointer):
            current_value = current_value.value
        right_value = evaluate_expression(expression, memory_manager, current_dir)
        new_value = calculate_compound_value(current_value, right_value, operator)
        assign_value_to_variable(target, new_value, memory_manager, current_dir)
        return True
    return False


def execute_dollar_assignment(line: str, memory_manager: MemoryManager, current_dir: Path) -> bool:
    if not (line.startswith("$") and "=" in line):
        return False

    first_part = line.split("=", 1)[0].strip()
    if not is_assignable_dollar_target(first_part):
        return False
    target, expression = map(str.strip, line.split("=", 1))
    assign_to_variable(target, expression, memory_manager, current_dir)
    return True


def execute_dollar_expression(line: str, memory_manager: MemoryManager, current_dir: Path) -> bool:
    if not line.startswith("$"):
        return False
    evaluate_expression(line, memory_manager, current_dir)
    return True


def execute_assignment_or_expression_statement(line: str, memory_manager: MemoryManager, current_dir: Path) -> bool:
    if execute_compound_assignment(line, memory_manager, current_dir):
        return True
    if execute_dollar_assignment(line, memory_manager, current_dir):
        return True
    if execute_dollar_expression(line, memory_manager, current_dir):
        return True
    if "=" in line:
        raise SyntaxError("Assignments must use '$' before the variable name")
    return False


def execute_source_line(
    line: str,
    lines: list[str],
    index: int,
    memory_manager: MemoryManager,
    current_dir: Path,
    trace: bool = True,
    source_path: Path | None = None,
    line_offset: int = 0,
) -> int:
    trace_statement(index, line, trace)

    if execute_flow_statement(line, memory_manager, current_dir):
        return index + 1
    if execute_declaration_statement(line, memory_manager, current_dir):
        return index + 1
    if execute_import_statement(line, memory_manager, current_dir, importer_lines=lines):
        return index + 1

    next_index = execute_definition_statement(line, lines, index, memory_manager, source_path=source_path)
    if next_index is not None:
        return next_index

    next_index = execute_async_statement(
        line, lines, index, memory_manager, current_dir, source_path=source_path, line_offset=line_offset,
    )
    if next_index is not None:
        return next_index

    next_index = execute_control_block_statement(
        line, lines, index, memory_manager, current_dir, trace=trace, source_path=source_path,
        line_offset=line_offset,
    )
    if next_index is not None:
        return next_index

    if execute_runtime_statement(line, memory_manager, current_dir, source_path=source_path):
        return index + 1
    if execute_assignment_or_expression_statement(line, memory_manager, current_dir):
        return index + 1

    raise SyntaxError(f"Unsupported syntax or invalid statement: '{line}'")


def execute_async_statement(
    line: str,
    lines: list[str],
    index: int,
    memory_manager: MemoryManager,
    current_dir: Path,
    source_path: Path | None = None,
    line_offset: int = 0,
) -> int | None:
    """`#async <statement>` / `#async <block>`: runs what follows in a thread of its own and goes
    on with the next line at once. (`#async func` and `#async` on a variable, constant, enum,
    event or class never get here: those are definitions, handled — and for everything but a
    function, ignored — by execute_definition_statement / assign_variable.)

        #async $download($url)              -- one statement: a call, an assignment, ...
        #async $input("Name: ")
        #async while $running               -- a whole block: while, for, if, match, try
            ...
        end
    """
    if not line.startswith("#"):
        return None
    modifiers, rest = split_modifiers(line)
    if "#async" not in modifiers:
        return None
    if not rest:
        raise SyntaxError("#async must be followed by what to run: a function, a call or a block")
    if rest.startswith(("if ", "while ", "for ", "match ", "try ")) or rest == "try":
        block, next_index = collect_block(lines, index)
        chunk = [rest, *block, "end"]
        first_line = line_offset + index + 1

        def run_block() -> None:
            execute_control_block_statement(
                chunk[0], chunk, 0, memory_manager, current_dir, trace=False, source_path=source_path,
                line_offset=first_line - 1,
            )

        spawn_async(run_block, rest.split()[0])
        return next_index

    def run_statement() -> None:
        execute_source_line(rest, [rest], 0, memory_manager, current_dir, trace=False, source_path=source_path, line_offset=line_offset + index)

    spawn_async(run_statement, "statement")
    return index + 1


def process_source_lines(lines: list[str], memory_manager: MemoryManager, current_dir: Path, trace: bool = True, source_path: Path | None = None, line_offset: int = 0) -> None:
    processed_lines = prepare_source_lines(lines, memory_manager, current_dir)

    index = 0
    while index < len(processed_lines):
        raw_line = processed_lines[index]
        # `processed_lines` already went through `prepare_source_lines()` above,
        # which already stripped every comment from it — so a plain `.strip()`
        # (whitespace only) is all that's needed here. Running the full
        # `strip_comments()` scanner again on top of an already-clean line, on
        # every single statement execution (the hottest loop in the whole
        # interpreter), used to be one of the biggest costs in tight loops.
        line = raw_line.strip()
        if _THREADED:
            # Between two statements: once a thread has had its time slice, let the next
            # waiting thread run (one boolean check when no async code was ever started).
            _thread_boundary()
        global _CURRENT_LINE
        _CURRENT_LINE = line_offset + index + 1
        try:
            if should_skip_line(line):
                index += 1
                continue
            index = execute_source_line(line, processed_lines, index, memory_manager, current_dir, trace=trace, source_path=source_path, line_offset=line_offset,)
        except (ContinueSignal, BreakSignal, ReturnSignal, LoopSignal):
            raise
        except Exception as exc:
            raise _wrap_parser_error(exc, source_path, line_offset + index + 1, _guess_error_column(raw_line)) from exc


def resolve_path(path_text: str, current_dir: Path) -> Path:
    import sys as _sys

    candidate = Path(path_text)
    if not candidate.is_absolute():
        candidate = current_dir / candidate

    # If the candidate already has a suffix and exists, return it
    if candidate.suffix and candidate.exists():
        return candidate

    # Try supported extensions in order
    base = candidate.with_suffix("")
    for ext in SUPPORTED_IMPORT_EXTS:
        candidate_with_ext = base.with_suffix(ext)
        if candidate_with_ext.exists():
            return candidate_with_ext

    # When running as a PyInstaller frozen binary, also search _MEIPASS for
    # bundled libraries (all supported types, embedded flat in the bundle root).
    if getattr(_sys, "frozen", False) and hasattr(_sys, "_MEIPASS"):
        meipass = Path(_sys._MEIPASS)
        # Strip any leading dots or path separators to get a clean bare name
        bare_name = Path(path_text).name.lstrip(".")
        if not bare_name:
            bare_name = Path(path_text).stem.lstrip(".")
        # If the bare name already has a supported extension, try it directly first
        if Path(bare_name).suffix.lower() in SUPPORTED_IMPORT_EXTS:
            mei_candidate = meipass / bare_name
            if mei_candidate.exists():
                return mei_candidate
        # Otherwise try appending each supported extension
        stem_only = Path(bare_name).stem if Path(bare_name).suffix else bare_name
        for ext in SUPPORTED_IMPORT_EXTS:
            mei_candidate = meipass / (stem_only + ext)
            if mei_candidate.exists():
                return mei_candidate

    # stdutils.gbn belongs to the interpreter itself (Core/), not to libs/ nor to any project. The
    # frozen build finds it above, in _MEIPASS; running from source it has to come from Core/ — or a
    # library that imports it (math.gbn: `@from stdutils @use $$vec2, ...`) would look for
    # libs/stdutils.gbn and fail.
    if "/" not in path_text and Path(path_text).name.lstrip(".").split(".")[0].lower() == "stdutils":
        stdutils_file = get_resource_path("stdutils.gbn")
        if stdutils_file.exists():
            return stdutils_file

    # Auto-search in libs/ if path is just a bare filename (no "/" separators).
    if "/" not in path_text:
        bare_name = Path(path_text).name.lstrip(".")
        if bare_name:
            base_name = bare_name.split(".")[0] if "." in bare_name else bare_name

            # Skip auto-search for stdutils (it's imported from Core/)
            if base_name.lower() != "stdutils":
                # libs/ doesn't have to sit exactly next to the installation: walk
                # upward looking for it (see find_libs_dir()), so it's found whether
                # it lives right beside the executable or one level higher (e.g. the
                # executable was placed inside its own "Core/"-style subfolder).
                libs_dir = find_libs_dir()
                if libs_dir is not None:
                    libs_path = libs_dir / base_name
                    # If the original name carried an explicit, supported extension, try
                    # that exact one first so it takes priority over guessing the full list.
                    explicit_suffix = Path(bare_name).suffix.lower()
                    if explicit_suffix in SUPPORTED_IMPORT_EXTS:
                        explicit_candidate = libs_path.with_suffix(explicit_suffix)
                        if explicit_candidate.exists():
                            return explicit_candidate
                    for ext in SUPPORTED_IMPORT_EXTS:
                        libs_candidate = libs_path.with_suffix(ext)
                        if libs_candidate.exists():
                            return libs_candidate

    # Fallback: append the default .gbn suffix
    return base.with_suffix(f".{EXTFILE}")


def _load_python_module(file_path: Path) -> types.ModuleType:
    """Load a Python file as a module and return it."""
    module_name = f"gbn_user_{file_path.stem}"
    spec = importlib.util.spec_from_file_location(module_name, str(file_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load Python module from {file_path}")
    module = importlib.util.module_from_spec(spec)
    loader = spec.loader
    assert loader is not None
    loader.exec_module(module)
    return module


def _scan_text_for_names(text: str, candidate_names: set[str]) -> set[str]:
    """Return the subset of candidate_names that appear as whole-word identifiers in text."""
    import re as _re
    found: set[str] = set()
    for name in candidate_names:
        if _re.search(rf"\b{_re.escape(name)}\b", text):
            found.add(name)
    return found


def _find_dotted_used_names(text: str, alias: str, candidate_names: set[str]) -> set[str]:
    """Return the subset of candidate_names referenced as `<alias>.<name>` in text
    (the access pattern used for `@from ... @as alias` namespaces)."""
    import re as _re
    found: set[str] = set()
    alias_re = _re.escape(alias)
    for name in candidate_names:
        if _re.search(rf"\b{alias_re}\s*\.\s*{_re.escape(name)}\b", text):
            found.add(name)
    return found


def _module_symbol_text(value: Any) -> str:
    """Concatenate the raw source text associated with a module-level symbol's own
    definition (function body + parameter/return annotations, or class body + parent
    class name), so internal references to OTHER module symbols can be detected with
    a plain text scan."""
    parts: list[str] = []
    if isinstance(value, FunctionDefinition):
        parts.extend(value.body)
        parts.extend(value.params)
        parts.append(value.return_type_raw or "")
    elif isinstance(value, ClassDefinition):
        parts.extend(value.body)
        if value.parent_class:
            parts.append(value.parent_class)
    return "\n".join(parts)


def _resolve_used_module_symbols(temp_memory: "MemoryManager", seed_names: set[str]) -> set[str]:
    """Expand a seed set of module symbols (the ones directly referenced by the
    importer) into the full transitive closure: if a kept function/class internally
    references another module symbol, that symbol is kept too — even
    though the importer's own code never names it. Repeats until no new symbol turns up."""
    all_names = set(temp_memory._slots.keys())
    reachable: set[str] = set()
    pending = [n for n in seed_names if n in all_names]
    remaining = all_names - set(pending)
    while pending:
        name = pending.pop()
        if name in reachable:
            continue
        reachable.add(name)
        slot = temp_memory._slots.get(name)
        if slot is None:
            continue
        text = _module_symbol_text(slot.value)
        if not text:
            continue
        newly_found = _scan_text_for_names(text, remaining)
        if newly_found:
            remaining -= newly_found
            pending.extend(newly_found)
    return reachable


def execute_use(file_path: Path, memory_manager: MemoryManager, importer_lines: list[str] | None = None) -> None:
    resolved_path = file_path.resolve()
    if str(resolved_path) in LOADED_MODULES:
        return
    if not file_path.exists():
        raise FileNotFoundError(f"File not found: {file_path}")
    LOADED_MODULES.add(str(resolved_path))
    ext = file_path.suffix.lower()
    if ext == f".{EXTFILE}":
        # Run the imported file in its own scope (child of memory_manager) instead of directly
        # in memory_manager. This mirrors @from...@as: functions/classes defined in the
        # imported file keep `defining_memory` pointing at this temp scope, so they can still
        # see their own internal symbols (including reserved ones) when called later. Only
        # NON-reserved symbols get copied up into the importer's memory_manager — #reserved
        # symbols stay only in temp_memory and are never visible to the importing file, exactly
        # like #reserved is invisible from outside the script that declared it.
        lines = read_lines(str(file_path))
        temp_memory = MemoryManager(parent=memory_manager)
        process_source_lines(lines, temp_memory, file_path.parent, trace=TRACE, source_path=file_path)

        candidate_names = {name for name, slot in temp_memory._slots.items() if not slot.is_reserved}
        if importer_lines is not None:
            importer_text = "".join(importer_lines)
            seed_names = _scan_text_for_names(importer_text, candidate_names)
            used_names = _resolve_used_module_symbols(temp_memory, seed_names) & candidate_names
        else:
            # No importer context available: keep everything,
            # exactly like before this filtering was added.
            used_names = candidate_names

        for name, slot in temp_memory._slots.items():
            if slot.is_reserved or name not in used_names:
                continue
            # BUGFIX (reported by Katsuo, confirmed by regression test below): this used
            # to call memory_manager.allocate(...) unconditionally, which raises
            # "Variable already declared" the moment a promoted name already exists
            # LOCALLY in the importer's own scope — which happens routinely, since
            # every stdutils class (vec2, vec2i, vec3, vec3i, color, ...) is already
            # globally available in every program (stdutils.gbn auto-loads before any
            # user script runs). A module that re-exports one of those (e.g. math.gbn
            # re-exporting vec2i from stdutils, which random.gbn in turn `@use`s) would
            # crash the *importer's* `@use` on a name the importer never even wrote —
            # not a real conflict, just the same well-known symbol reaching the same
            # scope twice. Skipping an already-present local name (rather than
            # re-declaring it) makes `@use` idempotent for these re-exports, exactly
            # like importing the same symbol twice is a no-op in most languages.
            if name in memory_manager._slots:
                continue
            memory_manager.allocate(
                name, slot.type_name, slot.value, immutable=slot.immutable,
                max_size=slot.max_size, element_type=slot.element_type,
                defined_line=slot.defined_line,
            )
        return

    if ext == ".py":
        module = _load_python_module(file_path)
        candidate_names = {name for name in dir(module) if not name.startswith("_")}
        if importer_lines is not None:
            used_names = _scan_text_for_names("".join(importer_lines), candidate_names)
        else:
            used_names = candidate_names
        # expose public attributes into memory manager
        for name in used_names:
            try:
                val = getattr(module, name)
            except Exception:
                continue
            # allocate or assign
            try:
                memory_manager.assign(name, val)
            except NameError:
                memory_manager.allocate(name, infer_type(val), val)
        return

    # C / C++ / shell: the functions of the file are callable (compiled on the first call, see
    # Core/foreign.py). Like a .py import, the names the importer actually uses are bound directly
    # (`$add(2, 3)`); as before, the file's text and origin also go into a dict named after the
    # file (`$math["__source__"]`) — which now holds the callables as well (`$math.add(2, 3)`).
    # ASM and headers have nothing to call: only the dict with the text.
    if ext in (".h", ".c", ".cpp", ".asm", ".sh", ".bash"):
        foreign = load_foreign_module(file_path) if ext in NATIVE_EXTENSIONS else None
        if foreign is not None:
            namespace = foreign.namespace()
        else:
            source = file_path.read_text(encoding="utf-8")
            namespace = {"__source__": source, "__path__": str(file_path), "__lang__": ext.lstrip(".")}
        name = file_path.stem
        try:
            memory_manager.assign(name, namespace)
        except NameError:
            memory_manager.allocate(name, "dict", namespace)
        if foreign is not None:
            candidate_names = set(foreign.public_names()) - {name}
            if importer_lines is not None:
                used_names = _scan_text_for_names("".join(importer_lines), candidate_names)
            else:
                used_names = candidate_names
            for exposed in used_names:
                value = foreign.get(exposed)
                try:
                    memory_manager.assign(exposed, value)
                except NameError:
                    memory_manager.allocate(exposed, infer_type(value), value)
        return


def parse_use_statement(line: str) -> tuple[list[str], str | None]:
    """Parse `@use path[, path2, path3...] [@as alias]`.

    Multiple comma-separated paths import several modules in one statement (each
    still filtered by the usage-scanning heuristic, exactly like a single `@use`
    always has been). `@as` is only allowed with exactly one path — a single alias
    can't stand in for several unrelated modules at once; import them one per line
    instead (`@use math @as mate` / `@use random @as rand`) if each needs its own name.
    """
    parts = line.split()
    if len(parts) < 2 or parts[0] != "@use":
        raise SyntaxError("Invalid @use statement")

    as_index = parts.index("@as") if "@as" in parts else None
    path_end = as_index if as_index is not None else len(parts)
    path_text = " ".join(parts[1:path_end]).strip()
    if not path_text:
        raise SyntaxError("Invalid @use statement: missing path")

    paths = [p.strip() for p in path_text.split(",") if p.strip()]
    if not paths:
        raise SyntaxError("Invalid @use statement: missing path")

    alias: str | None = None
    if as_index is not None:
        if as_index + 1 >= len(parts):
            raise SyntaxError("Invalid @use ... @as alias statement")
        alias = parts[as_index + 1].strip()
        if len(paths) > 1:
            raise SyntaxError(
                "Cannot use '@as' with multiple libraries in a single @use statement — "
                "one alias can't represent more than one module. Import them one per "
                "line instead, e.g. `@use math @as mate` / `@use random @as rand`."
            )
    return paths, alias


def _parse_use_symbol_list(sym_text: str) -> list[str]:
    """Parse the comma-separated `$$name` list in `@from X @use $$a, $$b`. Each entry
    must use the `$$name` reference syntax (consistent with how the language already
    marks 'a reference to a named symbol' everywhere else, e.g. $$target for pointers)
    rather than a bare name, which would be ambiguous with a value reference."""
    raw_names = [n.strip() for n in sym_text.split(",")]
    symbol_names: list[str] = []
    for raw in raw_names:
        if not raw:
            raise SyntaxError("Invalid @from ... @use statement: empty entry in symbol list")
        if not raw.startswith("$$"):
            raise SyntaxError(f"Invalid @from ... @use symbol '{raw}': expected '$$name' syntax")
        name = raw[2:]
        if not is_valid_identifier(name):
            raise SyntaxError(f"Invalid @from ... @use symbol name: '{name}'")
        symbol_names.append(name)
    return symbol_names


def parse_from_statement(line: str) -> tuple[str, list[str] | None, str | None]:
    """Parse `@from path [@use $$sym[, $$sym2...]] [@as alias]`.

    Returns (include_path, symbol_names, alias):
      - symbol_names is None when no `@use` clause was given — behaves exactly like
        before (pull in everything, filtered by the usage-scanning heuristic).
      - symbol_names is a list when `@use $$a, $$b` was given — only those exact
        symbols are loaded (see execute_from_selective), instead of running the whole
        module and scanning for what got referenced.
      - alias is None unless `@as name` was given; with `@use`, `@as` groups the
        selected symbols under one namespace (`$alias.symbol`) instead of spilling
        them directly into this scope — both are allowed together since they're all
        coming from the one module named right after `@from`.
    """
    parts = line.split()
    if len(parts) < 2 or parts[0] != "@from":
        raise SyntaxError("Invalid @from statement")

    use_index = parts.index("@use") if "@use" in parts else None
    as_index = parts.index("@as") if "@as" in parts else None
    if use_index is not None and as_index is not None and as_index < use_index:
        raise SyntaxError("Invalid @from statement: '@as' must come after '@use'")

    path_end = use_index if use_index is not None else (as_index if as_index is not None else len(parts))
    include_path = " ".join(parts[1:path_end]).strip()
    if not include_path:
        raise SyntaxError("Invalid @from statement: missing path")

    symbol_names: list[str] | None = None
    if use_index is not None:
        sym_end = as_index if as_index is not None else len(parts)
        sym_text = " ".join(parts[use_index + 1:sym_end]).strip()
        if not sym_text:
            raise SyntaxError("Invalid @from ... @use statement: missing symbol list")
        symbol_names = _parse_use_symbol_list(sym_text)

    alias: str | None = None
    if as_index is not None:
        if as_index + 1 >= len(parts):
            raise SyntaxError("Invalid @from ... @as alias statement")
        alias = parts[as_index + 1].strip()

    return include_path, symbol_names, alias


def execute_from(file_path: Path, alias: str | None, memory_manager: MemoryManager, importer_lines: list[str] | None = None) -> None:
    if not file_path.exists():
        raise FileNotFoundError(f"File not found: {file_path}")
    if alias is None:
        execute_use(file_path, memory_manager, importer_lines=importer_lines)
        return

    importer_text = "".join(importer_lines) if importer_lines is not None else None

    ext = file_path.suffix.lower()
    if ext == f".{EXTFILE}":
        temp_memory = MemoryManager(parent=memory_manager)
        process_source_lines(read_lines(str(file_path)), temp_memory, file_path.parent, trace=False, source_path=file_path)
        # Symbols declared #reserved in the imported file are never exposed through the
        # namespace's attribute surface — there is no way to reach the `alias` variable except
        # by being the file that wrote this @from, so "reserved" here simply means "never put
        # it where `$alias.x` can see it", with no scope comparison needed.
        candidate_names = {name for name, slot in temp_memory._slots.items() if not slot.is_reserved}
        if importer_text is not None:
            seed_names = _find_dotted_used_names(importer_text, alias, candidate_names)
            used_names = _resolve_used_module_symbols(temp_memory, seed_names) & candidate_names
        else:
            used_names = candidate_names
        namespace: dict[str, Any] = {}
        for name, slot in temp_memory._slots.items():
            if slot.is_reserved or name not in used_names:
                continue
            namespace[name] = slot.value
        memory_manager.allocate(alias, "any", namespace)
        return

    if ext == ".py":
        module = _load_python_module(file_path)
        candidate_names = {name for name in dir(module) if not name.startswith("_")}
        if importer_text is not None:
            used_names = _find_dotted_used_names(importer_text, alias, candidate_names)
        else:
            used_names = candidate_names
        namespace: dict[str, Any] = {}
        for name in used_names:
            try:
                namespace[name] = getattr(module, name)
            except Exception:
                continue
        memory_manager.allocate(alias, "any", namespace)
        return

    if ext in (".c", ".cpp", ".asm", ".sh", ".bash"):
        if ext in NATIVE_EXTENSIONS:
            namespace = load_foreign_module(file_path).namespace()
        else:
            source = file_path.read_text(encoding="utf-8")
            namespace = {"__source__": source, "__path__": str(file_path), "__lang__": ext.lstrip(".")}
        memory_manager.allocate(alias, "any", namespace)
        return


def execute_from_selective(
    file_path: Path,
    symbol_names: list[str],
    alias: str | None,
    memory_manager: MemoryManager,
    importer_lines: list[str] | None = None,
) -> None:
    """`@from path @use $$a, $$b [@as alias]`: load ONLY the named symbols, instead of
    running/scanning the whole module like execute_use()/execute_from() do. This is
    the memory-conscious alternative for a module with many symbols where a script
    only ever needs a couple — the module still runs in full (a .gbn file is a
    sequence of statements with no per-symbol laziness), but everything except the
    exact names requested is dropped once it finishes, never copied into the
    importer's own scope.

    `importer_lines` is accepted for signature symmetry with execute_use/execute_from
    but unused: there is nothing left to scan for usage when the import list is
    already explicit.
    """
    if not file_path.exists():
        raise FileNotFoundError(f"File not found: {file_path}")
    ext = file_path.suffix.lower()

    if ext == f".{EXTFILE}":
        temp_memory = MemoryManager(parent=memory_manager)
        process_source_lines(read_lines(str(file_path)), temp_memory, file_path.parent, trace=False, source_path=file_path)
        resolved: dict[str, Any] = {}
        for name in symbol_names:
            slot = temp_memory._slots.get(name)
            if slot is None:
                raise NameError(f"'{name}' not found in module '{file_path.name}'")
            # Respect #reserved exactly like execute_use()/execute_from() do — an
            # explicit `@use $$name` is still an external access, not an internal one.
            if slot.is_reserved:
                raise AttributeError(
                    f"Cannot import '{name}' from '{file_path.name}': it is declared #reserved"
                )
            resolved[name] = slot.value
    elif ext == ".py":
        module = _load_python_module(file_path)
        resolved = {}
        for name in symbol_names:
            try:
                resolved[name] = getattr(module, name)
            except AttributeError:
                raise NameError(f"'{name}' not found in module '{file_path.name}'")
    elif ext in NATIVE_EXTENSIONS:
        foreign = load_foreign_module(file_path)
        resolved = {}
        for name in symbol_names:
            try:
                resolved[name] = foreign.get(name)
            except KeyError:
                reason = foreign.skipped.get(name)
                hint = f" (it exists but cannot be called: {reason})" if reason else ""
                raise NameError(f"'{name}' not found in module '{file_path.name}'{hint}")
    else:
        raise TypeError(
            f"Selective '@use $$name' import isn't supported for '{ext}' files (they have "
            f"no named symbols to select) — use a plain @use/@from instead."
        )

    if alias is not None:
        memory_manager.allocate(alias, "any", resolved)
        return
    for name, value in resolved.items():
        # BUGFIX (reported by Katsuo, confirmed by regression test below): this used
        # to try memory_manager.assign(name, value) first, falling back to allocate()
        # only on NameError. assign() walks UP the parent chain to find and update an
        # existing binding wherever it already lives — correct for a normal
        # `$name = value` statement, but wrong here: if the requested symbol already
        # exists in an ANCESTOR scope (e.g. `vec2`, always present globally via the
        # auto-loaded stdlib), assign() silently updated that ancestor instead of
        # creating a binding in the CURRENT scope. For a nested selective import (a
        # module doing `@from other @use $$x` while itself being loaded by an outer
        # selective import), that meant the module's own temp scope never got a local
        # slot for the name at all — so the outer import's lookup right after this
        # call (`temp_memory._slots.get(name)`) came back empty, raising
        # "'vec2' not found in module 'math.gbn'" even though the import had, in a
        # sense, "worked" (just in the wrong scope). Allocating directly into the
        # local scope instead (is_ready=True to allow re-importing the same name
        # without an "already declared" error) fixes this at every nesting depth, and
        # matches what `@use $$name` is supposed to mean: bind this name, here, now —
        # never delegate the binding somewhere else up the chain.
        memory_manager.allocate(name, infer_type(value), value, is_ready=True)


def run_program(memory_manager: MemoryManager, current_dir: Path) -> None:
    if not memory_manager.has("init"):
        raise NameError("'init()' function not found for run")
    init_value = memory_manager.get("init")
    if not isinstance(init_value, FunctionDefinition):
        raise TypeError("'init()' is not a function")
    init_value.call([], memory_manager, current_dir, source_path=init_value.source_path)


def emit_post_execution_warnings(mem: MemoryManager, source_path: Path | None = None) -> None:
    """Emit all global-scope warnings after the program has finished executing.

    Checks:
    - Unused variables / constants / functions / classes
    - Empty functions (body contains only blanks/comments)
    - Empty classes  (always warned, even if accessed)
    - Multi-type variables with >3 distinct types actually used
    - Memory-leak candidates: large containers at global scope never read
    """
    if not WARNINGS:
        return

    BUILTIN_NAMES: set[str] = set(BUILTIN_FUNCTIONS.keys())
    SKIP_PREFIXES = ("_",)  # Convention: _ prefix = intentionally unused

    for slot_name, slot in mem._slots.items():
        if slot_name in BUILTIN_NAMES:
            continue
        if slot_name in STDLIB_SYMBOLS:
            continue
        if any(slot_name.startswith(p) for p in SKIP_PREFIXES):
            continue

        val = slot.value
        line = slot.defined_line
        fp = source_path

        # Class warnings: always emit, never skip due to empty body or lack of instantiation.
        # Both conditions (empty body AND never instantiated) can be reported independently.
        if isinstance(val, ClassDefinition):
            non_blank = [l for l in val.body if l.strip() and not l.strip().startswith("--")]
            if not non_blank:
                print_warning(f"Class '{slot_name}' has an empty body", fp, line)
            if not slot.accessed:
                print_warning(f"Class '{slot_name}' is defined but never instantiated", fp, line)
            continue  # Class warnings fully handled above; skip generic unused-symbol block

        # Unused symbol
        if not slot.accessed:
            if isinstance(val, FunctionDefinition):
                non_blank = [l for l in val.body if l.strip() and not l.strip().startswith("--")]
                if not non_blank:
                    print_warning(f"Function '{slot_name}' has an empty body", fp, line)
                else:
                    print_warning(f"Function '{slot_name}' is defined but never called", fp, line)
            elif isinstance(val, EnumDefinition):
                print_warning(f"Enum '{slot_name}' is defined but never used", fp, line)
            elif not (isinstance(val, dict) and "__lang__" in val):
                kind = "Constant" if slot.immutable else "Variable"
                print_warning(f"{kind} '{slot_name}' is declared but never read", fp, line)

                # ── Potential memory leak: large unreleased global container ─
                if isinstance(val, (list, dict)) and len(val) > 256:
                    print_warning(
                        f"  └─ '{slot_name}' is a large {type(val).__name__} ({len(val)} items) "
                        f"at global scope and never read — possible memory leak",
                        fp, line,
                    )

        # Multi-type variable with >3 distinct used types
        if slot.allowed_types and slot.used_types and len(slot.used_types) > 3:
            print_warning(
                f"'{slot_name}' has been assigned {len(slot.used_types)} different types "
                f"({', '.join(sorted(slot.used_types))}); consider splitting into separate variables",
                fp, line,
            )


def _gc_release_unused(mem: MemoryManager) -> None:
    """Garbage-collect global-scope symbols that were never read."""
    BUILTIN_NAMES: set[str] = set(BUILTIN_FUNCTIONS.keys())
    to_release = []
    for name, slot in mem._slots.items():
        if name in BUILTIN_NAMES:
            continue
        if name in STDLIB_SYMBOLS:
            continue
        if name.startswith("_"):
        # Keep all definitions and imported namespaces
            continue
        if isinstance(slot.value, (FunctionDefinition, EnumDefinition)):
            continue
        if isinstance(slot.value, ClassDefinition):
            continue  # Always keep classes (even empty ones — per spec)
        if isinstance(slot.value, dict) and "__lang__" in slot.value:
            continue
        if not slot.accessed:
            to_release.append(name)
    for name in to_release:
        mem.release(name)
