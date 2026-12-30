#!/usr/bin/env python3
"""Catch ACS name collisions before acc does.

ACC treats identifiers case-insensitively, so a function RS_AI_Lane and an array rs_ai_lane
are the same name. acc then reports "Missing '['" at the call, far from the cause. This checks every *.acs file given (and the generated tables) for a
function, file-level variable or #define whose name equals another one of a different kind,
ignoring case.

It also counts map variables: every file-level int/str declaration (each name of a
comma-separated one) across the files. ACC allows 128 per module and reports overflow as
"Too many map variables" at whatever declaration comes next. Over MAP_VAR_WARN warns, over
MAP_VAR_LIMIT fails. Pack same-shaped arrays into one table (rs_hud_tab, rs_unit_tab) or use
functions for constants rather than adding arrays.

Usage: lint-acs.py <file-or-dir>...
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

FUNC_RE = re.compile(r"^\s*function\s+\w+\s+(\w+)\s*\(", re.MULTILINE | re.IGNORECASE)
VAR_RE = re.compile(r"^(?:int|str|bool|fixed)\s+(\w+)", re.MULTILINE | re.IGNORECASE)
DEF_RE = re.compile(r"^\s*#define\s+(\w+)", re.MULTILINE | re.IGNORECASE)
MAP_VAR_LIMIT = 128   # ACC's per-module limit (acc common.h MAX_MAP_VARIABLES)
IDENT_LIMIT = 32      # acc common.h MAX_IDENTIFIER_LENGTH; also MAX_SCRIPT_VARIABLES 20 per function (acc reports that one itself)
MAP_VAR_WARN = 112

def map_variables(text: str) -> int:
    """Count file-level variable names (outside any braces) in one ACS file."""
    count, depth = 0, 0
    for line in text.splitlines():
        code = re.sub(r"//.*", "", line)
        if depth == 0 and re.match(r"\s*(int|str|bool|fixed)\s+\w+", code, re.IGNORECASE) \
                and not re.match(r"\s*(int|str|bool|fixed)\s+\w+\s*\(", code, re.IGNORECASE):
            decl = re.sub(r"\[[^\]]*\]", "", code.split("=")[0])
            count += len([name for name in decl.split(",") if name.strip()])
        depth += code.count("{") - code.count("}")
    return count

def main() -> int:
    """Entry point: print every collision, exit 1 if any."""
    files: list[Path] = []
    for arg in sys.argv[1:]:
        p = Path(arg)
        files += sorted(p.rglob("*.acs")) if p.is_dir() else [p]
    kinds: dict[str, dict[str, str]] = {"function": {}, "variable": {}, "define": {}}
    map_vars = 0
    for f in files:
        text = f.read_text(errors="replace")
        map_vars += map_variables(text)
        for m in FUNC_RE.finditer(text):
            kinds["function"][m.group(1).lower()] = f"{f.name}: function {m.group(1)}"
        # Only top-level declarations (no leading whitespace): globals and file-level arrays.
        for m in VAR_RE.finditer(text):
            kinds["variable"][m.group(1).lower()] = f"{f.name}: {m.group(0).strip()[:60]}"
        for m in DEF_RE.finditer(text):
            kinds["define"][m.group(1).lower()] = f"{f.name}: #define {m.group(1)}"
    failed = False
    for kind in kinds.values():
        for name, where in kind.items():
            if len(name) > IDENT_LIMIT:
                print(f"lint-acs: {where}: name longer than {IDENT_LIMIT} characters (ACC's limit)", file=sys.stderr)
                failed = True
    for a, b in (("function", "variable"), ("function", "define"), ("variable", "define")):
        for c in sorted(set(kinds[a]) & set(kinds[b])):
            print(f"lint-acs: {kinds[a][c]} has the same name as {kinds[b][c]} (ACC names ignore case)", file=sys.stderr)
            failed = True
    if map_vars > MAP_VAR_LIMIT:
        print(f"lint-acs: {map_vars} map variables, ACC allows {MAP_VAR_LIMIT}: pack arrays into tables", file=sys.stderr)
        failed = True
    elif map_vars > MAP_VAR_WARN:
        print(f"lint-acs: warning: {map_vars} of {MAP_VAR_LIMIT} map variables used", file=sys.stderr)
    print(f"lint-acs: {map_vars} of {MAP_VAR_LIMIT} map variables")
    return 1 if failed else 0

if __name__ == "__main__":
    sys.exit(main())
