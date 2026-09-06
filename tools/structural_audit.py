#!/usr/bin/env python3
import ast
import os
import sys
from dataclasses import dataclass

ROOTS = ("services", "core", "routes")
FILE_LOC_LIMIT = 600
FUNCTION_LOC_LIMIT = 100


@dataclass(frozen=True)
class FileViolation:
    path: str
    lines: int


@dataclass(frozen=True)
class FunctionViolation:
    path: str
    name: str
    start: int
    end: int
    lines: int


@dataclass(frozen=True)
class ImportViolation:
    path: str
    line: int
    text: str
    reason: str


def _iter_python_files():
    for root in ROOTS:
        if not os.path.isdir(root):
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [name for name in dirnames if name != "__pycache__"]
            for filename in filenames:
                if filename.endswith(".py"):
                    yield os.path.join(dirpath, filename)


def _read_file(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def find_file_violations():
    violations = []
    for path in _iter_python_files():
        lines = _read_file(path).splitlines()
        if len(lines) > FILE_LOC_LIMIT:
            violations.append(FileViolation(path=path, lines=len(lines)))
    return sorted(violations, key=lambda item: (-item.lines, item.path))


def find_function_violations():
    violations = []
    for path in _iter_python_files():
        source = _read_file(path)
        try:
            tree = ast.parse(source, filename=path)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            end = getattr(node, "end_lineno", None)
            if end is None:
                continue
            lines = end - node.lineno + 1
            if lines > FUNCTION_LOC_LIMIT:
                violations.append(
                    FunctionViolation(
                        path=path,
                        name=node.name,
                        start=node.lineno,
                        end=end,
                        lines=lines,
                    )
                )
    return sorted(violations, key=lambda item: (-item.lines, item.path, item.start))


def _classify_module(path):
    if path.startswith("routes/"):
        return "routes"
    if path.startswith("core/"):
        return "core"
    if path.startswith("services/"):
        return "services"
    return "other"


def _import_reason(source_kind, import_text):
    if source_kind == "services" and import_text.startswith(("from core.", "import core.")):
        return "service imports runtime orchestration"
    if source_kind == "services" and import_text.startswith(("from routes.", "import routes.")):
        return "service imports route module"
    if source_kind == "core" and import_text.startswith(("from routes.", "import routes.")):
        return "core imports route module"
    if source_kind == "routes" and import_text.startswith(("from core.", "import core.")):
        return "route imports core module"
    return ""


def find_import_violations():
    violations = []
    for path in _iter_python_files():
        source_kind = _classify_module(path)
        for line_number, line in enumerate(_read_file(path).splitlines(), start=1):
            stripped = line.strip()
            if not stripped.startswith(("from ", "import ")):
                continue
            reason = _import_reason(source_kind, stripped)
            if reason:
                violations.append(
                    ImportViolation(
                        path=path,
                        line=line_number,
                        text=stripped,
                        reason=reason,
                    )
                )
    return sorted(violations, key=lambda item: (item.path, item.line))


def _print_section(title, rows):
    print(f"\n## {title}")
    if not rows:
        print("None")
        return
    for row in rows:
        if isinstance(row, FileViolation):
            print(f"- {row.path}: {row.lines} lines")
        elif isinstance(row, FunctionViolation):
            print(f"- {row.path}:{row.start}-{row.end} {row.name} ({row.lines} lines)")
        else:
            print(f"- {row.path}:{row.line} {row.reason}: {row.text}")


def main(argv):
    strict = "--strict" in argv
    file_violations = find_file_violations()
    function_violations = find_function_violations()
    import_violations = find_import_violations()

    print("# Structural Audit")
    print(f"Roots: {', '.join(ROOTS)}")
    print(f"File limit: {FILE_LOC_LIMIT} lines")
    print(f"Function limit: {FUNCTION_LOC_LIMIT} lines")

    _print_section("Files Over Limit", file_violations)
    _print_section("Functions Over Limit", function_violations)
    _print_section("Import Boundary Violations", import_violations)

    total = len(file_violations) + len(function_violations) + len(import_violations)
    print(f"\nTotal findings: {total}")
    if strict and total:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
