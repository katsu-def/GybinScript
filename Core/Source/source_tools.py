from __future__ import annotations

import re

# (C) 2025 - 2026 Kātsu D. <jensaki152@gmail.com>

# ALL:
# Este archivo contiene herramientas puras de lectura de codigo fuente.
# Las funciones no ejecutan programas ni modifican memoria; solo convierten
# texto gbn en piezas que el motor puede interpretar.
# `parse_annotation` entiende tipos, limites y elementos de arrays/dicts.
# `str[N]` limita la cantidad de caracteres; `int[N]`/`float[N]` reusan el
# mismo campo `max_size` para declarar el ancho en bits (8/16/32/64 para
# int, 16/32/64 para float) en vez de una cantidad de elementos. Sin ese
# anotador extra el numero se comporta como hasta ahora (64 bits, sin
# limite explicito). Ver `_BRACKET_SIZE_RE` mas abajo.
# Tambien reconoce "ptr" como pseudo-tipo primitivo: solo puede contener un
# Pointer (creado con $$objetivo); su validacion real ocurre en el motor,
# ya que la clase Pointer vive en engine.py y no en TYPE_MAP.
# Los tipos primitivos se normalizan a minusculas; cualquier identificador
# desconocido (posible nombre de clase o enum) conserva su mayus/minus
# original, ya que su existencia real se valida despues en el motor
# (este modulo no tiene acceso a memoria/clases/enums declarados).
# `replace_pointer_syntax` transforma `$$x` en una llamada interna segura.
# Los parsers de declaraciones y headers separan nombres, tipos y cuerpos.
# Los helpers de comentarios/bloques limpian texto preservando strings.
# `is_blank` e `is_comment` ayudan al despachador de lineas del motor.

from Core.runtime import TYPE_MAP, PTR_KIND_KEYWORDS


def _is_identifier(name: str) -> bool:
    """Mirrors engine.is_valid_identifier(): ASCII-only, starts with a letter or
    underscore, followed by letters/digits/underscores. Used to recognize potential
    class/enum names without needing to know whether they actually exist — this
    module has no access to memory/runtime, so existence is checked by the engine."""
    if not name:
        return False
    if not name[0].isalpha() and name[0] != "_":
        return False
    return all(c.isalnum() or c == "_" for c in name)


def _normalize_type_or_identifier(type_text: str, context: str) -> str:
    """Lowercase known primitive type names; otherwise keep the original casing so a
    class or enum name (case-sensitive identifiers) can later be resolved by the
    engine, which has access to the declared classes/enums."""
    lowered = type_text.lower()
    if lowered in TYPE_MAP:
        return lowered
    if _is_identifier(type_text):
        return type_text
    raise TypeError(f"Unsupported {context} type: {type_text}")


# Matches `str[164]`, `int[16]`, `float[32]` and also tolerates a space before the
# bracket (`float [32]`) since that's the shorthand the language documents for
# choosing a bit width instead of C/Rust-style short_int/long_int type names.
_BRACKET_SIZE_RE = re.compile(r"^(str|int|float)\s*\[\s*(-?\d+)\s*\]$", re.IGNORECASE)

# int[N]: signed two's-complement range for each supported width.
_VALID_INT_BITS: tuple[int, ...] = (8, 16, 32, 64)
# float[N]: matches IEEE-754 half/single/double precision, the widths Python's
# own `struct` module can pack via format codes 'e'/'f'/'d'.
_VALID_FLOAT_BITS: tuple[int, ...] = (16, 32, 64)


def parse_annotation(annotation: str) -> tuple[str, int | None, str | None]:
    annotation_text = annotation.strip()
    lowered = annotation_text.lower()
    if annotation_text == "":
        return "", None, None

    bracket_match = _BRACKET_SIZE_RE.match(annotation_text)
    if bracket_match:
        base_type = bracket_match.group(1).lower()
        size = int(bracket_match.group(2))
        if base_type == "str":
            if size <= 0:
                raise TypeError(f"Invalid string size: {size}")
            return "str", size, None
        if base_type == "int":
            if size not in _VALID_INT_BITS:
                raise TypeError(
                    f"Invalid int bit width: {size}. Must be one of {', '.join(map(str, _VALID_INT_BITS))}"
                )
            return "int", size, None
        # base_type == "float"
        if size not in _VALID_FLOAT_BITS:
            raise TypeError(
                f"Invalid float bit width: {size}. Must be one of {', '.join(map(str, _VALID_FLOAT_BITS))}"
            )
        return "float", size, None

    # `ptr` is a pseudo-primitive: it never holds a real value directly, only a
    # Pointer (reference) created via `$$target`. It behaves like a primitive type
    # annotation (no array/dict-style brackets), but isn't in TYPE_MAP since Pointer
    # is defined in Core.engine and TYPE_MAP lives here in Core.runtime — the engine
    # validates it at runtime via isinstance(value, Pointer) instead.
    #
    # Two OPTIONAL bracket groups narrow what the pointer is allowed to target:
    #   ptr[var,const]        — only a pointer to a variable or constant (any value type)
    #   ptr[var][int,float]   — a pointer to a variable holding specifically an int or float
    #   ptr[][int]            — first bracket empty = any kind, still requires an int value
    #   ptr[class][Fighter]   — a pointer to a class — for `class`, the SECOND bracket isn't
    #                           a "data type" (a class doesn't hold one the way a variable
    #                           holds an int/float/etc.) but WHICH class(es) specifically are
    #                           accepted: `Fighter` itself, or any class that `extends` it
    #                           (walked the same way instance-of-class checks already are).
    #   ptr / ptr[] / ptr[][] — no restriction at all (equivalent to today's bare `ptr`).
    # Kind keywords reuse the exact words already used to declare each of these
    # (var/const/func/class/event) — see PTR_KIND_KEYWORDS. Multiple comma-separated
    # kinds/types are allowed in each bracket, same comma-list convention used
    # everywhere else in this file (array[T1,T2], multi-type annotations, ...).
    if lowered == "ptr" or lowered.startswith("ptr["):
        if lowered == "ptr":
            return "ptr", None, None
        if not annotation_text.endswith("]"):
            raise TypeError(f"Invalid ptr annotation: {annotation}")
        content = annotation_text[len("ptr["):-1]
        if "][" in content:
            parts = content.split("][")
            if len(parts) != 2:
                raise TypeError(f"Invalid ptr annotation: {annotation}")
            kinds_text, types_text = parts[0].strip(), parts[1].strip()
        else:
            kinds_text, types_text = content.strip(), ""

        kinds_spec = ""
        if kinds_text:
            kind_list = [k.strip().lower() for k in kinds_text.split(",") if k.strip()]
            if "any" not in kind_list:
                for k in kind_list:
                    if k not in PTR_KIND_KEYWORDS:
                        raise TypeError(
                            f"Invalid ptr kind '{k}': must be one of 'any', "
                            f"{', '.join(sorted(PTR_KIND_KEYWORDS))}"
                        )
                kinds_spec = ",".join(kind_list)
            # else: "any" anywhere in the list makes the whole bracket unrestricted —
            # same as leaving it empty (`ptr[]`) — since "any" already covers every
            # other kind that could be listed alongside it.

        types_spec = ""
        if types_text:
            type_list = [
                _normalize_type_or_identifier(t.strip(), "ptr value type")
                for t in types_text.split(",") if t.strip()
            ]
            if "any" not in type_list:
                types_spec = ",".join(type_list)
            # else: same "any wins" rule as the kind bracket above.

        if not kinds_spec and not types_spec:
            return "ptr", None, None
        # Packed into element_type as "kinds||types" (either half may be empty, meaning
        # "no restriction" for that half specifically) — "||" can't collide with a real
        # kind/type name, so the engine can tell a ptr spec apart from a plain array/dict
        # element_type on sight (see MemoryManager._validate_element_types in engine.py).
        return "ptr", None, f"{kinds_spec}||{types_spec}"

    if "," in annotation_text and not (lowered.startswith("array[") or lowered.startswith("dict[")):
        types_list = [t.strip() for t in annotation_text.split(",")]
        normalized_list = [t.lower() for t in types_list]
        for t in normalized_list:
            if t not in TYPE_MAP and t != "ptr":
                raise TypeError(f"Unsupported type in multi-type annotation: {t}")
        return ",".join(normalized_list), None, None

    if lowered.startswith("array[") or lowered.startswith("dict["):
        base_type = "array" if lowered.startswith("array[") else "dict"
        if not annotation_text.endswith("]"):
            raise TypeError(f"Invalid {base_type} annotation: {annotation}")
        content = annotation_text[len(base_type) + 1:-1]  # casing preserved
        max_size: int | None = None
        element_type: str | None = None

        if "][" in content:
            parts = content.split("][")
            if len(parts) == 2:
                element_type = parts[0].strip()
                try:
                    max_size = int(parts[1].strip())
                except ValueError:
                    raise TypeError(f"Invalid {base_type} size: {parts[1]}")
            else:
                raise TypeError(f"Invalid {base_type} annotation: {annotation}")
        else:
            element_type = content.strip() if content.strip() != "" else None

        if element_type is not None:
            if base_type == "array":
                element_types = [t.strip() for t in element_type.split(",")]
                element_type = ",".join(
                    _normalize_type_or_identifier(t, "array element") for t in element_types
                )
            else:
                if "," in element_type:
                    key_type, value_type = [part.strip() for part in element_type.split(",", 1)]
                    key_type = _normalize_type_or_identifier(key_type, "dict key")
                    value_type = _normalize_type_or_identifier(value_type, "dict value")
                    element_type = f"{key_type},{value_type}"
                else:
                    element_type = _normalize_type_or_identifier(element_type, "dict value")

        return base_type, max_size, element_type

    if annotation_text.startswith("[") and annotation_text.endswith("]"):
        inner = annotation_text[1:-1].strip()
        if inner == "":
            return "", None, None
        if inner.isdigit():
            return "", int(inner), None
        inner_lower = inner.lower()
        if inner_lower in TYPE_MAP:
            return "", None, inner_lower
        if "," in inner or _is_identifier(inner):
            return "", None, inner
        raise TypeError(f"Invalid bracket annotation: {annotation}")

    if lowered in TYPE_MAP:
        return lowered, None, None

    raise TypeError(f"Invalid type annotation: {annotation}")


def parse_annotation_legacy(annotation: str) -> str:
    """Version legada para compatibilidad."""
    annotation_text = annotation.strip().lower()
    if annotation_text == "":
        return ""
    base_type, _, _ = parse_annotation(annotation)
    if base_type not in TYPE_MAP and base_type != "ptr":
        raise TypeError(f"Invalid type annotation: {annotation}")
    return base_type


def is_escaped_at(text: str, index: int) -> bool:
    """True when the character at `index` is escaped, i.e. preceded by an ODD number of
    consecutive backslashes. Looking only at the single previous character (the old check)
    misread `"\\\\"` — a string that ends in an escaped backslash — as an escaped closing quote,
    so the string never ended and everything after it (a `)`, the block's `end`...) was
    swallowed into it."""
    backslashes = 0
    position = index - 1
    while position >= 0 and text[position] == "\\":
        backslashes += 1
        position -= 1
    return backslashes % 2 == 1


def replace_pointer_syntax(expression: str) -> str:
    result: list[str] = []
    i = 0
    in_string: str | None = None
    while i < len(expression):
        char = expression[i]
        if in_string is not None:
            result.append(char)
            if char == in_string and not is_escaped_at(expression, i):
                in_string = None
            i += 1
            continue
        if char in ('"', "'"):
            in_string = char
            result.append(char)
            i += 1
            continue
        if expression.startswith("$$", i):
            j = i + 2
            if j < len(expression) and (expression[j].isalpha() or expression[j] == "_"):
                start = j
                while j < len(expression) and (expression[j].isalnum() or expression[j] == "_"):
                    j += 1
                while True:
                    if j < len(expression) and expression[j] == ".":
                        j += 1
                        if j < len(expression) and (expression[j].isalpha() or expression[j] == "_"):
                            while j < len(expression) and (expression[j].isalnum() or expression[j] == "_"):
                                j += 1
                            continue
                        break
                    if j < len(expression) and expression[j] == "[":
                        bracket_depth = 1
                        j += 1
                        while j < len(expression) and bracket_depth > 0:
                            if expression[j] == "[":
                                bracket_depth += 1
                            elif expression[j] == "]":
                                bracket_depth -= 1
                            elif expression[j] in ('"', "'"):
                                quote = expression[j]
                                j += 1
                                while j < len(expression) and expression[j] != quote:
                                    if expression[j] == "\\":
                                        j += 2
                                    else:
                                        j += 1
                                continue
                            j += 1
                        continue
                    break
                target = expression[start:j]
                result.append(f"__pointer__({repr(target)})")
                i = j
                continue
        result.append(char)
        i += 1
    return "".join(result)


def parse_variable_declaration(source: str) -> tuple[str, str, str]:
    text = source.strip()[len("var"):].strip()
    if "=" not in text:
        raise SyntaxError("Variable declaration requires '='")

    left, right = map(str.strip, text.split("=", 1))
    if ":" in left:
        name, annotation = map(str.strip, left.split(":", 1))
    else:
        name, annotation = left, ""

    if not name:
        raise SyntaxError("Invalid variable name")

    return name, annotation, right


def parse_constant_declaration(source: str) -> tuple[str, str, str]:
    text = source.strip()[len("const"):].strip()
    if "=" not in text:
        raise SyntaxError("Constant declaration requires '='")

    left, right = map(str.strip, text.split("=", 1))
    if ":" in left:
        name, annotation = map(str.strip, left.split(":", 1))
    else:
        name, annotation = left, ""

    if not name:
        raise SyntaxError("Invalid constant name")

    return name, annotation, right


def split_top_level_commas(text: str) -> list[str]:
    """Split `text` on commas that are NOT nested inside (), [] or {} and not inside a
    quoted string, dropping empty pieces. This is what lets one parameter carry several
    sub-annotations — `func f(a: array[int, str], p: ptr[var, const][int, float])` is two
    parameters, not four — and keeps `$f(1, [2, 3], "a,b")` at three arguments."""
    parts: list[str] = []
    current: list[str] = []
    depth = 0
    in_string: str | None = None
    escaped = False
    for char in text:
        if in_string is not None:
            current.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == in_string:
                in_string = None
            continue
        if char in ('"', "'"):
            in_string = char
            current.append(char)
            continue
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
    return [part.strip() for part in parts if part.strip()]


def parse_function_header(line: str) -> tuple[str, list[str], str]:
    header = line.strip()[len("func"):].strip()
    if "(" not in header or (")" not in header and "->" not in header):
        raise SyntaxError("Invalid function header: missing parentheses or return type")

    if "->" in header:
        func_part, return_part = header.rsplit("->", 1)
        return_type = return_part.strip()
        if return_type.lower() == "null":
            return_type = "NULL"
    else:
        func_part = header
        return_type = "any"

    func_part = func_part.strip()
    if not func_part.endswith(")"):
        raise SyntaxError("Invalid function header: missing closing parenthesis")

    name, args_text = func_part.split("(", 1)
    name = name.strip()
    args_text = args_text[:-1].strip()  # remove trailing )
    params = split_top_level_commas(args_text) if args_text else []
    if not name:
        raise SyntaxError("Invalid function header: missing function name")

    return name, params, return_type


def parse_event_header(line: str) -> tuple[str, list[str]]:
    """Parsea `event nombre(params)`. Es como un header de `func` pero nunca lleva
    `-> tipo` (los eventos no retornan valor) ni cuerpo/`end`: es una declaracion de
    una sola linea, igual que `enum`."""
    header = line.strip()[len("event"):].strip()
    if "(" not in header or not header.endswith(")"):
        raise SyntaxError("Invalid event header: missing parentheses")

    name, args_text = header.split("(", 1)
    name = name.strip()
    args_text = args_text[:-1].strip()  # remove trailing )
    params = split_top_level_commas(args_text) if args_text else []
    if not name:
        raise SyntaxError("Invalid event header: missing event name")

    return name, params


def parse_class_header(line: str) -> tuple[str, str | None]:
    header = line.strip()[len("class"):].strip()
    if not header:
        raise SyntaxError("Invalid class header: missing class name")

    if " extends " in header:
        name, parent = header.split(" extends ", 1)
        return name.strip(), parent.strip()

    return header, None


def remove_comments(lines: list[str]) -> list[str]:
    cleaned_lines: list[str] = []
    in_block_comment = False

    for raw_line in lines:
        line = raw_line.rstrip("\n")
        result: list[str] = []
        i = 0
        in_string = None

        while i < len(line):
            char = line[i]
            if in_string is not None:
                # Defensive: with the guard below, we can never actually be
                # inside a tracked string while also inside a block comment
                # (starting a string requires `not in_block_comment`, and a
                # block-comment toggle can only be seen when `in_string` is
                # None) — but keep the check anyway rather than rely on that
                # invariant holding forever.
                if not in_block_comment:
                    result.append(char)
                if char == in_string and not is_escaped_at(line, i):
                    in_string = None
                i += 1
                continue

            if not in_block_comment and char in ('"', "'"):
                in_string = char
                result.append(char)
                i += 1
                continue

            if line.startswith("!*", i):
                in_block_comment = not in_block_comment
                i += 2
                continue

            if not in_block_comment and line.startswith("--", i):
                break

            if not in_block_comment:
                result.append(char)

            i += 1

        if raw_line.endswith("\n"):
            cleaned_lines.append("".join(result) + "\n")
        else:
            cleaned_lines.append("".join(result))

    if in_block_comment:
        raise SyntaxError("Block comment not terminated")

    return cleaned_lines


def strip_comments(line: str) -> str:
    in_string = None
    result: list[str] = []
    i = 0
    while i < len(line):
        char = line[i]
        if in_string is not None:
            result.append(char)
            if char == in_string and not is_escaped_at(line, i):
                in_string = None
            i += 1
            continue

        if char in ('"', "'"):
            in_string = char
            result.append(char)
            i += 1
            continue

        if line.startswith("--", i):
            break

        result.append(char)
        i += 1

    return "".join(result)


def parse_for_header(line: str) -> tuple[str, str, str]:
    header = line.strip()[len("for"):].strip()
    if " in " not in header:
        raise SyntaxError("Invalid for header: missing ' in '")
    target_part, source = map(str.strip, header.split(" in ", 1))
    if not target_part or not source:
        raise SyntaxError("Invalid for header: target and source cannot be empty")

    if ":" in target_part:
        target, target_annotation = map(str.strip, target_part.split(":", 1))
    else:
        target, target_annotation = target_part, ""

    if not target:
        raise SyntaxError("Invalid for header: target name cannot be empty")

    return target, target_annotation, source


def split_call_arguments(argument_text: str) -> list[str]:
    raw_args = [part.strip() for part in argument_text.split(",")]
    return [arg for arg in raw_args if arg != ""]


def is_comment(line: str) -> bool:
    stripped = line.strip()
    return stripped.startswith("--") or stripped.startswith("!*")


def is_blank(line: str) -> bool:
    return not line.strip()
