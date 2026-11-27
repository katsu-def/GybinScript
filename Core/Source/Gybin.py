#!/usr/bin/env python3

# (C) 2025 - 2026 Kātsu D. <jensaki152@gmail.com>

from __future__ import annotations

# ALL:
# Este archivo es el punto de entrada principal por consola.
# Ajusta `sys.path` cuando se ejecuta como `python3 Core/Parser.py`.
# Importa `engine` y reexporta su API para conservar compatibilidad.
# Construye y procesa argumentos como `--sm`, `--trace`, `--c`, `--nc`.
# Valida el archivo `.gbn`, carga `stdutils.gbn` y ejecuta el programa.
# Gestiona errores, resumen de memoria, warnings, compilacion y tiempos.
# La logica del lenguaje se encuentra en `engine.py`; este archivo coordina CLI.

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    _here = Path(__file__).resolve().parent
    
    if getattr(sys, "frozen", False):
        pass
    elif _here.name == "Core":
        # Development tree: Core/Gybin.py beside Core/engine.py. The repository root holds the
        # `Core` package, so it is the folder to put on sys.path.
        sys.path.insert(0, str(_here.parent))
    else:
        # Published tree: Core/Source/Gybin.py beside Core/Source/engine.py (the folder that has
        # no package of its own named `Core`). Present THIS folder as the `Core` package, which is
        # what every `from Core import ...` in the interpreter expects — so running the file
        # directly works, e.g. `python Core/Source/Gybin.py script.gbn` where there is no
        # compiled binary (Termux).
        import importlib.util

        _spec = importlib.util.spec_from_file_location("Core", _here / "__init__.py", submodule_search_locations=[str(_here)])
        _core_package = importlib.util.module_from_spec(_spec)
        sys.modules["Core"] = _core_package
        _spec.loader.exec_module(_core_package)

from Core import engine
from Core.engine import *  # Re-export the interpreter API for older imports.


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="Core.Compiler",
        description=f"Reads and processes .{engine.EXTFILE} files with static typing and managed memory",
    )
    parser.add_argument("file", help=f"Path to the .{engine.EXTFILE} file to process")
    parser.add_argument("--sm", action="store_true",
                        help="Show memory state after execution")
    parser.add_argument("--pr", action="store_true",
                        help="Print automatically all values returned by return")
    parser.add_argument("--t", action="store_true",
                        help="Show execution time")
    parser.add_argument("--tr", action="store_true",
                        help="Show executed lines (only with trace) and not normal output")
    parser.add_argument("--c", action="store_true",
                        help="Compile the script into an executable if there are no errors. Does NOT run the script; only checks it for errors and reports the compiled executable's path")
    parser.add_argument("--fc", action="store_true",
                        help="Compile the script even if errors occur. Does NOT run the script at all, not even to check for errors")
    parser.add_argument("--n", type=str, default=None, metavar="NAME",
                        help="Custom name for the compiled executable. Only relevant with --c/--fc. Defaults to the script's own filename (without extension)")
    parser.add_argument("--ad", action="append", default=None, metavar="PATH[=DEST]",
                        help="Extra file or folder to bundle into the compiled executable. Only relevant with --c/--fc. Can be given multiple times. 'DEST' is the folder inside the bundle (default: '.', the bundle root)")
    parser.add_argument("--i", type=str, default=None, metavar="ICON_PATH",
                        help="Path to an icon file (.ico on Windows, .icns on macOS) for the compiled executable. Only relevant with --c/--fc")
    parser.add_argument("--w", action="store_true",
                        help="Enable warning messages")
    parser.add_argument("--nc", action="store_true",
                        help="No console: suppress all stdout output (stderr/errors still shown)")
    parser.add_argument("--nch", action="store_true",
                        help="No cache: disable #onready func memoization and preload() caching for this run")
    parser.add_argument("--nstdu", action="store_true",
                        help="No stdutils: do not import stdutils.gbn automatically. With --c/--fc this is permanent: the compiled executable never imports it (and does not bundle it)")
    return parser


def apply_runtime_flags(args: argparse.Namespace) -> None:
    engine.SHOW_MEMORY = args.sm
    engine.SHOW_RETURNS = args.pr
    engine.TRACE = args.tr
    engine.WARNINGS = args.w
    engine.NO_CACHE = args.nch
    engine.NO_STDUTILS = args.nstdu


def redirect_stdout_for_no_console(no_console: bool) -> Any:
    original_stdout = sys.stdout
    if no_console:
        sys.stdout = open(os.devnull, "w")
    return original_stdout


def restore_stdout_for_no_console(no_console: bool, original_stdout: Any) -> None:
    if no_console:
        sys.stdout.close()
        sys.stdout = original_stdout


def validate_program_path(file_name: str) -> Path:
    path = Path(file_name)
    if not path.exists():
        print(f"Error: file not found: {path}", file=sys.stderr)
        sys.exit(2)

    if path.suffix.lstrip(".").lower() != engine.EXTFILE.lower():
        print(f"Error: Invalid extension. Expected .{engine.EXTFILE}", file=sys.stderr)
        sys.exit(3)
    return path


def load_standard_library() -> None:
    stdutils_path = engine.get_resource_path("stdutils.gbn")
    if stdutils_path.exists():
        names_before = set(engine.memory._slots.keys())
        engine.execute_use(stdutils_path, engine.memory)
        # Mark every symbol introduced by the standard library so that
        # emit_post_execution_warnings() can skip them silently.
        engine.STDLIB_SYMBOLS.update(engine.memory._slots.keys() - names_before)


def execute_program_file(path: Path, args: argparse.Namespace) -> tuple[bool, float | None]:
    lines = engine.read_lines(str(path))
    start_time = time.perf_counter() if args.t else None
    had_error = False
    try:
        engine.process_source_lines(lines, engine.memory, path.parent, trace=args.tr, source_path=path)
    except Exception as exc:
        had_error = True
        print(f"{engine.format_error_display(exc)}", file=sys.stderr)
        if args.fc:
            if engine.WARNINGS:
                print("Warning: forcing compilation despite errors", file=sys.stderr)
        else:
            raise
    return had_error, start_time


def exit_after_execution_error(args: argparse.Namespace, original_stdout: Any) -> None:
    if engine.SHOW_MEMORY:
        print("Total memory:", engine.memory.summary(), file=sys.stderr)
    engine.memory._slots.clear()
    restore_stdout_for_no_console(args.nc, original_stdout)
    sys.exit(1)


def emit_memory_summary() -> None:
    if engine.SHOW_MEMORY:
        print("Total memory:", engine.memory.summary())


def _run_silently_to_check_for_errors(path: Path) -> bool:
    """Run the script exactly once, with stdout AND stderr fully redirected to
    the void, purely to find out whether it raises an error — this is the only
    way `--c` can honor 'no compiles si hay errores' without a separate
    static-analysis pass, since the interpreter has none: it is a tree-walking
    interpreter, so 'checking for errors' and 'running the script' are the same
    operation here. Nothing this run prints, writes, or does is ever shown to
    the person — from their perspective nothing happened. Memory is cleared
    immediately after so this validation pass never leaks into whatever runs
    next (the real compilation, which never touches script memory).
    """
    devnull = open(os.devnull, "w")
    original_stdout, original_stderr = sys.stdout, sys.stderr
    had_error = False
    try:
        sys.stdout = devnull
        sys.stderr = devnull
        lines = engine.read_lines(str(path))
        engine.process_source_lines(lines, engine.memory, path.parent, trace=False, source_path=path)
        # (async threads are NOT waited for here: this run only decides whether the script has
        # errors, and a never-ending async loop must not hang the compilation)
    except Exception:
        had_error = True
    finally:
        sys.stdout = original_stdout
        sys.stderr = original_stderr
        devnull.close()
        engine.memory._slots.clear()
    return had_error


def run_compile_only(path: Path, args: argparse.Namespace) -> None:
    """Entry point for `--c`/`--fc`. Never runs the script visibly: `--fc` skips
    even the silent error check (it compiles unconditionally, so there is no
    reason to run the script at all), while plain `--c` still needs to know
    whether the script errors, so it runs it once via
    `_run_silently_to_check_for_errors` — silently — before deciding whether to
    proceed. Either way, the only thing printed to the person is the path of
    the resulting executable (or an error explaining why compilation was
    skipped).
    """
    if not args.fc:
        had_error = _run_silently_to_check_for_errors(path)
        if had_error:
            print(
                "Compilation skipped because errors were detected. Use --fc to compile anyway.",
                file=sys.stderr,
            )
            sys.exit(1)

    exe_path = engine.compile_to_executable(
        path,
        name=args.n,
        add_data=args.ad,
        icon=args.i,
        no_stdutils=args.nstdu,
    )
    print(f"Executable generated: {exe_path}")


def maybe_print_execution_time(args: argparse.Namespace, start_time: float | None) -> None:
    if args.t and start_time is not None:
        elapsed = time.perf_counter() - start_time
        print(f"Executed time: {elapsed:.6f}s", file=sys.stderr if args.nc else sys.stdout)


def finish_program(path: Path, args: argparse.Namespace, had_error: bool, start_time: float | None, original_stdout: Any) -> None:
    # The main flow is over; the program lives on while `#async` code is still running.
    engine.wait_for_async_threads()
    emit_memory_summary()
    engine.emit_post_execution_warnings(engine.memory, source_path=path)
    engine._gc_release_unused(engine.memory)
    maybe_print_execution_time(args, start_time)
    engine.memory._slots.clear()
    restore_stdout_for_no_console(args.nc, original_stdout)
    if engine.async_failed():
        sys.exit(1)  # an async function or block ended with an error (already reported)


def main() -> None:
    parser = build_argument_parser()
    args = parser.parse_args()
    apply_runtime_flags(args)

    path = validate_program_path(args.file)
    if not args.nstdu:
        load_standard_library()

    if args.c or args.fc:
        run_compile_only(path, args)
        return

    original_stdout = redirect_stdout_for_no_console(args.nc)
    try:
        had_error, start_time = execute_program_file(path, args)
    except Exception:
        exit_after_execution_error(args, original_stdout)
        return
    finish_program(path, args, had_error, start_time, original_stdout)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nProgram stopped: KeyInterrupt")
