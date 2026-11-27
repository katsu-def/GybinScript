
# (C) 2025 - 2026 Kātsu D. <jensaki152@gmail.com>

# ALL:
# Este archivo hace invocables los scripts de otros lenguajes que GybinScript importa:
#   .c / .cpp      -> se compilan a una biblioteca compartida (gcc / g++, o $CC / $CXX) y sus
#                     funciones se llaman con ctypes
#   .sh / .bash    -> cada funcion del script se ejecuta en un subproceso
# Importar sigue sin compilar ni ejecutar nada: la compilacion ocurre en la PRIMERA llamada a una
# funcion del archivo (y se guarda en cache), de modo que un `@use x.c` que solo lee el texto
# (`__source__`) funciona igual que antes, con o sin compilador instalado.

from __future__ import annotations

import ast
import ctypes
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable

NATIVE_EXTENSIONS: tuple[str, ...] = (".c", ".cpp", ".sh", ".bash")

# Set by the engine: runs a call that waits outside the interpreter (a compiled C function, a
# subprocess) WITHOUT holding the interpreter lock, so `#async` code keeps running meanwhile.
_BLOCKING_RUNNER: Callable[..., Any] | None = None


def set_blocking_runner(runner: Callable[..., Any]) -> None:
    global _BLOCKING_RUNNER
    _BLOCKING_RUNNER = runner


def _run_blocking(function: Callable[..., Any], *args: Any) -> Any:
    if _BLOCKING_RUNNER is not None:
        return _BLOCKING_RUNNER(function, *args)
    return function(*args)


# ---------------------------------------------------------------------------------------
# C / C++ types
# ---------------------------------------------------------------------------------------

_SCALAR_TYPES: dict[str, Any] = {
    "char": ctypes.c_byte, "signed char": ctypes.c_byte, "unsigned char": ctypes.c_ubyte,
    "short": ctypes.c_short, "short int": ctypes.c_short, "signed short": ctypes.c_short,
    "unsigned short": ctypes.c_ushort, "unsigned short int": ctypes.c_ushort,
    "int": ctypes.c_int, "signed": ctypes.c_int, "signed int": ctypes.c_int,
    "unsigned": ctypes.c_uint, "unsigned int": ctypes.c_uint,
    "long": ctypes.c_long, "long int": ctypes.c_long, "signed long": ctypes.c_long,
    "unsigned long": ctypes.c_ulong, "unsigned long int": ctypes.c_ulong,
    "long long": ctypes.c_longlong, "long long int": ctypes.c_longlong,
    "unsigned long long": ctypes.c_ulonglong, "unsigned long long int": ctypes.c_ulonglong,
    "float": ctypes.c_float, "double": ctypes.c_double,
    "size_t": ctypes.c_size_t, "ssize_t": ctypes.c_ssize_t,
    "bool": ctypes.c_bool, "_Bool": ctypes.c_bool,
    "int8_t": ctypes.c_int8, "int16_t": ctypes.c_int16, "int32_t": ctypes.c_int32, "int64_t": ctypes.c_int64,
    "uint8_t": ctypes.c_uint8, "uint16_t": ctypes.c_uint16, "uint32_t": ctypes.c_uint32, "uint64_t": ctypes.c_uint64,
}
_QUALIFIERS = {"const", "volatile", "register", "restrict", "__restrict", "__restrict__", "static", "inline", "extern", "__inline", "__inline__"}
_FLOAT_TYPES = (ctypes.c_float, ctypes.c_double)


class _Kind:
    """How one C type crosses the boundary: 'void' | 'scalar' | 'string' | 'array'."""

    __slots__ = ("kind", "ctype", "text")

    def __init__(self, kind: str, ctype: Any, text: str) -> None:
        self.kind = kind
        self.ctype = ctype
        self.text = text


def _parse_type(text: str) -> _Kind | None:
    """Maps the text of a C type to how it is passed, or None when it is not supported (structs,
    references, function pointers, pointers to pointers, `void *`...)."""
    if "&" in text:
        return None
    stars = text.count("*")
    base = " ".join(token for token in text.replace("*", " ").split() if token not in _QUALIFIERS)
    if stars == 0:
        if base == "void":
            return _Kind("void", None, text)
        if base in _SCALAR_TYPES:
            return _Kind("scalar", _SCALAR_TYPES[base], text)
        return None
    if stars == 1:
        if base in ("char", "signed char"):
            return _Kind("string", ctypes.c_char_p, text)
        if base in _SCALAR_TYPES:
            return _Kind("array", _SCALAR_TYPES[base], text)
    return None


class _Parameter:
    __slots__ = ("name", "kind")

    def __init__(self, name: str | None, kind: _Kind) -> None:
        self.name = name
        self.kind = kind


def _split_top_level(text: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    for char in text:
        if char in "([<":
            depth += 1
        elif char in ")]>":
            depth -= 1
        if char == "," and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
    parts.append("".join(current))
    return [part.strip() for part in parts if part.strip()]


def _parse_parameters(text: str) -> list[_Parameter] | str:
    """The parameter list, or a string explaining why this function cannot be called."""
    text = text.strip()
    if text in ("", "void"):
        return []
    parameters: list[_Parameter] = []
    for index, raw in enumerate(_split_top_level(text)):
        if raw == "...":
            return "variadic functions are not supported"
        raw = raw.split("=")[0].strip()  # C++ default argument
        array_suffix = bool(re.search(r"\[[^\]]*\]\s*$", raw))
        raw = re.sub(r"\[[^\]]*\]\s*$", "", raw).strip()
        name: str | None = None
        type_text = raw
        match = re.match(r"^(.*?[\s\*&])([A-Za-z_]\w*)$", raw)
        if match and _parse_type(match.group(1)) is not None:
            type_text, name = match.group(1), match.group(2)
        if array_suffix:  # `int values[]` is `int *values`
            type_text += " *"
        kind = _parse_type(type_text)
        if kind is None:
            return f"unsupported parameter type '{type_text.strip()}'"
        parameters.append(_Parameter(name or f"gbn_arg{index}", kind))
    return parameters


# ---------------------------------------------------------------------------------------
# Reading the source
# ---------------------------------------------------------------------------------------

_STRING_OR_CHAR = re.compile(r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'')


def _strip_comments_and_literals(text: str) -> str:
    """The source with comments, string/char literals and preprocessor lines blanked out (same
    length, so positions still line up), leaving only the code that has structure to parse."""

    def blank(match: re.Match[str]) -> str:
        return re.sub(r"[^\n]", " ", match.group(0))

    text = re.sub(r"/\*.*?\*/", blank, text, flags=re.S)
    text = re.sub(r"//[^\n]*", blank, text)
    text = _STRING_OR_CHAR.sub(lambda match: match.group(0)[0] + " " * (len(match.group(0)) - 2) + match.group(0)[-1], text)
    text = re.sub(r"^[ \t]*#[^\n]*(?:\\\n[^\n]*)*", blank, text, flags=re.M)
    return text


class _FunctionInfo:
    __slots__ = ("name", "returns", "parameters", "export_symbol")

    def __init__(self, name: str, returns: _Kind, parameters: list[_Parameter], export_symbol: str) -> None:
        self.name = name
        self.returns = returns
        self.parameters = parameters
        self.export_symbol = export_symbol


def _find_c_functions(source: str, language: str) -> tuple[dict[str, _FunctionInfo], dict[str, str]]:
    """Top-level function DEFINITIONS in C / C++ source. Returns (callable ones, skipped ones with
    the reason). Static functions, templates, operators, members and anything inside a namespace
    are skipped; in C++ an overloaded name is skipped too (there is no way to pick one)."""
    cleaned = _strip_comments_and_literals(source)

    # Brace depth at every position. `extern "C" {` opens a block that does not nest anything.
    depth_at: list[int] = []
    stack: list[bool] = []
    for position, char in enumerate(cleaned):
        if char == "{":
            before = source[max(0, position - 20):position]
            neutral = bool(re.search(r'extern\s*"C"\s*$', before))
            stack.append(not neutral)
        depth_at.append(sum(stack))
        if char == "}" and stack:
            stack.pop()

    found: list[tuple[str, str, str]] = []  # (head, name, params)
    for match in re.finditer(r"([A-Za-z_]\w*)\s*\(([^()]*)\)\s*(?:const\s*)?(?:noexcept\s*)?\{", cleaned):
        if depth_at[match.start()] != 0:
            continue
        start = match.start()
        boundary = max(cleaned.rfind(";", 0, start), cleaned.rfind("}", 0, start), cleaned.rfind("{", 0, start))
        head = cleaned[boundary + 1:start].strip()
        head = re.sub(r'extern\s*"\s*"', " ", head)  # `extern "C"`, its literal already blanked
        if not head or match.group(1) in ("if", "while", "for", "switch", "catch", "return", "sizeof"):
            continue
        found.append((head, match.group(1), match.group(2)))

    counts: dict[str, int] = {}
    for _head, name, _params in found:
        counts[name] = counts.get(name, 0) + 1

    functions: dict[str, _FunctionInfo] = {}
    skipped: dict[str, str] = {}
    for head, name, params in found:
        if language == "cpp" and counts[name] > 1:
            skipped[name] = "overloaded (a C++ name with several definitions cannot be picked by name)"
            continue
        tokens = head.replace("*", " * ").split()
        if "static" in tokens:
            skipped[name] = "static (not visible outside its file)"
            continue
        if "template" in tokens or "operator" in head or head.endswith("::") or "class" in tokens or ("struct" in tokens and "*" not in tokens):
            skipped[name] = "not a plain function (template, operator, member or struct)"
            continue
        returns = _parse_type(head)
        if returns is None:
            skipped[name] = f"unsupported return type '{head}'"
            continue
        parameters = _parse_parameters(params)
        if isinstance(parameters, str):
            skipped[name] = parameters
            continue
        functions[name] = _FunctionInfo(name, returns, parameters, f"gbn_export_{name}" if language == "cpp" else name)
    return functions, skipped


def _find_defines(source: str) -> dict[str, Any]:
    """`#define NAME <number or "string">` — plain constants only (no function-like macros)."""
    constants: dict[str, Any] = {}
    for match in re.finditer(r"^[ \t]*#[ \t]*define[ \t]+([A-Za-z_]\w*)[ \t]+(.+?)[ \t]*(?://.*|/\*.*)?$", source, flags=re.M):
        name, value_text = match.group(1), match.group(2).strip()
        value_text = value_text.strip("()")
        try:
            if value_text.startswith(('"', "'")):
                constants[name] = ast.literal_eval(value_text)
                continue
            cleaned = re.sub(r"[uUlLfF]+$", "", value_text) if not value_text.lower().startswith("0x") else re.sub(r"[uUlL]+$", "", value_text)
            constants[name] = int(cleaned, 0)
        except (ValueError, SyntaxError):
            try:
                constants[name] = float(re.sub(r"[fFlL]$", "", value_text))
            except ValueError:
                continue
    return constants


# ---------------------------------------------------------------------------------------
# Compiling
# ---------------------------------------------------------------------------------------

def _find_compiler(language: str) -> str:
    if language == "c":
        candidates = [os.environ.get("CC", ""), "gcc", "cc", "clang"]
        label = "C compiler (gcc, cc or clang; or set CC)"
    else:
        candidates = [os.environ.get("CXX", ""), "g++", "c++", "clang++"]
        label = "C++ compiler (g++, c++ or clang++; or set CXX)"
    for candidate in candidates:
        if candidate and shutil.which(candidate):
            return candidate
    raise RuntimeError(f"No {label} found: it is needed to call this file's functions")


def _library_suffix() -> str:
    if sys.platform.startswith("win"):
        return ".dll"
    if sys.platform == "darwin":
        return ".dylib"
    return ".so"


def _compile_shared_library(path: Path, language: str, source: str, functions: dict[str, _FunctionInfo]) -> Path:
    compiler = _find_compiler(language)
    wrapper_text = ""
    if language == "cpp":
        # C++ names are mangled, so every exportable function gets an `extern "C"` twin that
        # simply forwards to it.
        lines = [f'#include "{path.resolve().as_posix()}"', 'extern "C" {']
        for info in functions.values():
            params = ", ".join(f"{parameter.kind.text.strip()} {parameter.name}" for parameter in info.parameters)
            arguments = ", ".join(parameter.name for parameter in info.parameters)
            call = f"{info.name}({arguments})"
            body = f"{call};" if info.returns.kind == "void" else f"return {call};"
            lines.append(f"{info.returns.text.strip()} {info.export_symbol}({params}) {{ {body} }}")
        lines.append("}")
        wrapper_text = "\n".join(lines) + "\n"

    key = hashlib.sha256("\0".join([language, compiler, source, wrapper_text]).encode("utf-8")).hexdigest()[:24]
    uid = os.getuid() if hasattr(os, "getuid") else 0
    out_dir = Path(tempfile.gettempdir()) / f"gybin_foreign_{uid}"
    out_dir.mkdir(parents=True, exist_ok=True)
    library = out_dir / f"{path.stem}_{key}{_library_suffix()}"
    if library.exists():
        return library

    partial = out_dir / f"{path.stem}_{key}.{os.getpid()}.{threading.get_ident()}.partial"
    if language == "cpp":
        unit = out_dir / f"{path.stem}_{key}.{os.getpid()}.{threading.get_ident()}.cpp"
        unit.write_text(wrapper_text, encoding="utf-8")
        source_arg = str(unit)
    else:
        unit = None
        source_arg = str(path)
    command = [compiler, "-shared", "-O2", "-o", str(partial), source_arg, f"-I{path.parent.resolve()}"]
    if not sys.platform.startswith("win"):
        command.insert(2, "-fPIC")
    if language == "c":
        command.append("-lm")
    try:
        result = subprocess.run(command, capture_output=True, text=True)
    finally:
        if unit is not None:
            unit.unlink(missing_ok=True)
    if result.returncode != 0:
        partial.unlink(missing_ok=True)
        raise RuntimeError(f"Could not compile '{path.name}' with {compiler}:\n{result.stderr.strip()}")
    os.replace(partial, library)
    return library


# ---------------------------------------------------------------------------------------
# Callable objects
# ---------------------------------------------------------------------------------------

class ForeignFunction:
    """A function of a C / C++ file. Compiling and loading happen on the first call."""

    def __init__(self, module: "ForeignModule", info: _FunctionInfo) -> None:
        self._module = module
        self._info = info
        self.__name__ = info.name
        self._cfunction: Any = None

    def _prepare(self) -> Any:
        if self._cfunction is None:
            library = self._module._load_library()
            cfunction = getattr(library, self._info.export_symbol)
            cfunction.restype = self._info.returns.ctype
            cfunction.argtypes = [
                ctypes.c_char_p if parameter.kind.kind == "string"
                else (ctypes.POINTER(parameter.kind.ctype) if parameter.kind.kind == "array" else parameter.kind.ctype)
                for parameter in self._info.parameters
            ]
            self._cfunction = cfunction
        return self._cfunction

    def __call__(self, *args: Any) -> Any:
        info = self._info
        if len(args) != len(info.parameters):
            raise TypeError(f"{info.name}() takes {len(info.parameters)} argument(s), got {len(args)}")
        converted: list[Any] = []
        arrays: list[tuple[list[Any], Any, Any]] = []
        for parameter, value in zip(info.parameters, args):
            kind = parameter.kind
            if kind.kind == "scalar":
                if kind.ctype in _FLOAT_TYPES:
                    converted.append(float(value))
                elif kind.ctype is ctypes.c_bool:
                    converted.append(bool(value))
                else:
                    converted.append(int(value))
            elif kind.kind == "string":
                if value is None:
                    converted.append(None)
                elif isinstance(value, str):
                    converted.append(value.encode("utf-8"))
                else:
                    raise TypeError(f"{info.name}(): argument '{parameter.name}' must be a string, got {type(value).__name__}")
            else:  # array
                if not isinstance(value, list):
                    raise TypeError(f"{info.name}(): argument '{parameter.name}' must be an array, got {type(value).__name__}")
                if kind.ctype in _FLOAT_TYPES:
                    items = [float(item) for item in value]
                elif kind.ctype is ctypes.c_bool:
                    items = [bool(item) for item in value]
                else:
                    items = [int(item) for item in value]
                buffer = (kind.ctype * max(len(items), 1))(*items)
                arrays.append((value, buffer, kind.ctype))
                converted.append(ctypes.cast(buffer, ctypes.POINTER(kind.ctype)))
        cfunction = self._prepare()  # compiles on the first call — after the arguments proved valid
        result = _run_blocking(cfunction, *converted)
        # The C function may have written through an array parameter: copy that back in place.
        for original, buffer, ctype in arrays:
            for index in range(len(original)):
                original[index] = bool(buffer[index]) if ctype is ctypes.c_bool else buffer[index]
        if info.returns.kind == "string":
            return result.decode("utf-8", errors="replace") if result is not None else None
        return result

    def __repr__(self) -> str:
        return f"<{self._module.language} function {self._info.name}>"


class ShellFunction:
    """A function defined by a shell script: runs in a subprocess and returns its output."""

    def __init__(self, module: "ForeignModule", name: str) -> None:
        self._module = module
        self.__name__ = name

    def __call__(self, *args: Any) -> str:
        path = self._module.path
        shell = self._module.shell
        loader = '. "$0"; "$@"' if shell in ("sh", "dash") else 'source "$0"; "$@"'
        if shutil.which(shell) is None:
            raise RuntimeError(f"'{shell}' was not found: it is needed to call this file's functions")
        command = [shell, "-c", loader, str(path), self.__name__, *[str(arg) for arg in args]]
        result = _run_blocking(lambda: subprocess.run(command, capture_output=True, text=True))
        if result.stderr:
            sys.stderr.write(result.stderr)
        if result.returncode != 0:
            raise RuntimeError(f"{self.__name__}() in '{path.name}' exited with status {result.returncode}")
        return result.stdout.rstrip("\n")

    def __repr__(self) -> str:
        return f"<{self._module.language} function {self.__name__}>"


class ForeignModule:
    """One imported C / C++ / shell file: its callable functions, its #define constants and its
    text. Nothing is compiled or run until a function is called."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.language = {".c": "c", ".cpp": "cpp", ".sh": "sh", ".bash": "bash"}[path.suffix.lower()]
        self.source = path.read_text(encoding="utf-8")
        self.functions: dict[str, Any] = {}
        self.constants: dict[str, Any] = {}
        self.skipped: dict[str, str] = {}
        self._infos: dict[str, _FunctionInfo] = {}
        self._library: Any = None
        self.shell = ""
        self._lock = threading.Lock()
        if self.language in ("c", "cpp"):
            self._infos, self.skipped = _find_c_functions(self.source, self.language)
            self.functions = {name: ForeignFunction(self, info) for name, info in self._infos.items()}
            self.constants = _find_defines(self.source)
        else:
            self.shell = _pick_shell(self.source, self.language)
            self.functions = {name: ShellFunction(self, name) for name in _find_shell_functions(self.source)}

    def _load_library(self) -> Any:
        with self._lock:
            if self._library is None:
                library = _compile_shared_library(self.path, self.language, self.source, self._infos)
                self._library = ctypes.CDLL(str(library))
            return self._library

    def public_names(self) -> list[str]:
        return [name for name in [*self.functions, *self.constants] if not name.startswith("_")]

    def get(self, name: str) -> Any:
        if name in self.functions:
            return self.functions[name]
        if name in self.constants:
            return self.constants[name]
        raise KeyError(name)

    def namespace(self) -> dict[str, Any]:
        """What `@from file @as alias` / `@use file` binds: the text and where it came from (what
        these imports always gave), plus every callable function and constant."""
        namespace: dict[str, Any] = {
            "__source__": self.source,
            "__path__": str(self.path),
            "__lang__": self.path.suffix.lstrip(".").lower(),
            "__functions__": list(self.functions),
            "__skipped__": dict(self.skipped),
        }
        for name in self.public_names():
            namespace[name] = self.get(name)
        return namespace


def _pick_shell(source: str, language: str) -> str:
    """The interpreter named by the script's `#!` line (`#!/bin/bash`, `#!/usr/bin/env bash`...),
    otherwise bash for .bash and plain sh for .sh."""
    first_line = source.split("\n", 1)[0]
    if first_line.startswith("#!"):
        name = os.path.basename(first_line[2:].split()[-1]) if first_line[2:].split() else ""
        if name in ("bash", "sh", "dash", "zsh", "ksh"):
            return name
    return "bash" if language == "bash" else "sh"


def _find_shell_functions(source: str) -> list[str]:
    names: list[str] = []
    pattern = re.compile(r"^[ \t]*(?:function[ \t]+([A-Za-z_][\w.\-]*)[ \t]*(?:\([ \t]*\))?|([A-Za-z_][\w.\-]*)[ \t]*\([ \t]*\))\s*\{", re.M)
    for match in pattern.finditer(source):
        name = match.group(1) or match.group(2)
        if name not in names:
            names.append(name)
    return names


_MODULES: dict[tuple[str, float], ForeignModule] = {}


def load_foreign_module(path: Path) -> ForeignModule:
    """The ForeignModule for `path`; one per file version, so a function compiled once stays
    compiled for every import of it."""
    resolved = path.resolve()
    key = (str(resolved), resolved.stat().st_mtime)
    module = _MODULES.get(key)
    if module is None:
        module = ForeignModule(resolved)
        _MODULES[key] = module
    return module
