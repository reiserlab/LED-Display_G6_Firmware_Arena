"""Command check: the firmware's opcode table against the test suite's copy.

    pixi run check-commands          (python scripts/check_commands.py)

Compares, by NAME and by VALUE:

  * the opcodes of `enum ArenaCommands` in src/commands.h with the `*_CMD`
    constants of tests/commands.py, in both directions;
  * the 0xC2 feature bits, `feature_bit_<name>` in src/constants.h with
    `FEATURE_<NAME>` in tests/commands.py, in both directions.

and reports a value used by two names in either file, and a name assigned
twice in tests/commands.py (the second assignment would win without a word).

It reads the files as text and imports nothing from the repo, so it needs no
controller and no build. Exit code 0 = the tables agree, 1 = they do not (each
difference on its own line), 2 = a file could not be read or parsed.

What it does not check:
  * the other hosts' tables (webDisplayTools, the arena-interface library) and
    the opcode constants that some scripts under scripts/ and bench-10-10-v2/
    define for themselves;
  * history: a value changed in BOTH files at once agrees and passes. There is
    no record here of the values that released firmware uses;
  * which feature bits a build reports (the bitmap built in src/constants.h).
"""

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HEADER = ROOT / "src" / "commands.h"
CONSTANTS = ROOT / "src" / "constants.h"
PYTHON = ROOT / "tests" / "commands.py"

# Names tests/commands.py keeps for an opcode the firmware no longer has. The
# value is retired: no opcode of commands.h may use it again.
RETIRED = {"PSRAM_PLAY_REMOVED_CMD": 0x3B, "GET_PATTERN_FILE_CMD": 0x84, "SET_PATTERN_FILE_CMD": 0x85,
           "GET_SD_ARCHIVE_CMD": 0x8A, "SET_FIRMWARE_FILE_CMD": 0xE0}

# A value is a hex literal or a decimal without a leading zero: `010` is 8 in C
# and 10 to a careless reader, and a suffix or an expression is not read at all.
_VALUE = r"(0[xX][0-9A-Fa-f]+|0|[1-9][0-9]*)"
_ENUM_ENTRY = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*" + _VALUE + r"\s*,?\s*(?://.*)?$")
_FEATURE_BIT = re.compile(r"^\s*constexpr\s+uint8_t\s+feature_bit_([a-z0-9_]+)\s*=\s*" + _VALUE + r"\s*;\s*(?://.*)?$")
# A `feature_bit_<name>` anywhere in the code of src/constants.h is either declared on
# that line (the form above) or used as a shift count (`1u << feature_bit_<name>`).
_FEATURE_BIT_NAME = re.compile(r"\bfeature_bit_[A-Za-z0-9_]+")
_FEATURE_BIT_USE = re.compile(r"<<\s*feature_bit_[A-Za-z0-9_]+")
_FEATURE_BYTES = re.compile(r"^\s*constexpr\s+uint8_t\s+controller_feature_byte_count\s*=\s*([1-9][0-9]*)\s*;")


def _watched(name):
    """The names of tests/commands.py this check compares."""
    return name.endswith("_CMD") or name.startswith("FEATURE_")


class ParseError(Exception):
    pass


def _strip_block_comments(text):
    """Blank out /* ... */ so an entry inside one is not read; line count kept."""
    return re.sub(r"/\*.*?\*/", lambda m: re.sub(r"[^\n]", " ", m.group(0)), text, flags=re.S)


def header_commands(text):
    """[(name, value, line)] of `enum ArenaCommands` in src/commands.h, in file order."""
    text = _strip_block_comments(text)
    start = re.search(r"\benum\s+ArenaCommands\b[^{]*\{", text)
    if not start:
        raise ParseError("src/commands.h: `enum ArenaCommands {` not found")
    end = text.find("};", start.end())
    if end < 0:
        raise ParseError("src/commands.h: the end of `enum ArenaCommands` not found")
    first_line = text.count("\n", 0, start.end()) + 1
    out = []
    for i, line in enumerate(text[start.end():end].split("\n")):
        code = line.split("//", 1)[0].strip()
        if not code:
            continue
        m = _ENUM_ENTRY.match(line)
        if not m:
            # An entry this reader does not understand (no value, an expression,
            # two entries on a line) must not pass as "not an opcode".
            raise ParseError(f"src/commands.h line {first_line + i}: cannot read `{code}`")
        value = int(m.group(2), 0)
        if value > 0xFF:
            raise ParseError(f"src/commands.h line {first_line + i}: {m.group(1)} = {m.group(2)} does not fit the opcode byte")
        out.append((m.group(1), value, first_line + i))
    if not out:
        raise ParseError("src/commands.h: `enum ArenaCommands` has no entries")
    return out


def header_feature_bits(text):
    """[(NAME, bit, line)] of `constexpr uint8_t feature_bit_<name> = N;` in src/constants.h."""
    out, n_bytes = [], None
    for i, line in enumerate(_strip_block_comments(text).split("\n")):
        code = line.split("//", 1)[0]
        m = _FEATURE_BYTES.match(code)
        if m:
            n_bytes = int(m.group(1))
        if not _FEATURE_BIT_NAME.search(_FEATURE_BIT_USE.sub("", code)):
            continue
        m = _FEATURE_BIT.match(line)
        if not m:
            # A feature bit written in a new way (20u, 19 + 1, 010, another type, {20},
            # (20), the value on the next line) must not pass as "not a feature bit".
            raise ParseError(f"src/constants.h line {i + 1}: cannot read `{code.strip()}`")
        out.append((m.group(1).upper(), int(m.group(2), 0), i + 1))
    if not out:
        raise ParseError("src/constants.h: no `feature_bit_<name>` constants found")
    if n_bytes is None:
        raise ParseError("src/constants.h: `controller_feature_byte_count` not found")
    for name, bit, line in out:
        if bit >= 8 * n_bytes:
            raise ParseError(f"src/constants.h line {line}: feature bit {bit} ({name}) is outside the "
                             f"{n_bytes}-byte feature list")
    return out


def python_constants(text):
    """[(name, value, line)] of the module-level integer constants of tests/commands.py."""
    try:
        tree = ast.parse(text)
    except SyntaxError as e:
        raise ParseError(f"tests/commands.py: {e}") from e
    out, read = [], set()
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        for t in targets:
            if isinstance(t, ast.Name) and isinstance(value, ast.Constant) and type(value.value) is int:
                out.append((t.id, value.value, node.lineno))
                read.add(id(t))
    # A watched name that gets its value in any other way is not read above, so it is
    # not allowed: inside `if` / `try` / a function, `A_CMD, B_CMD = 1, 2`, `X_CMD = 0x10 + 1`,
    # `X_CMD += 1`, an import or a definition under that name.
    for node in ast.walk(tree):
        name = None
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)) and id(node) not in read:
            name = node.id
        elif isinstance(node, ast.alias):
            name = (node.asname or node.name).split(".")[0]
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            name = node.name
        if name and _watched(name):
            raise ParseError(f"tests/commands.py line {node.lineno}: {name} is not a plain `NAME = integer` "
                             "at the top level of the module")
    return out


def _twice(entries, what, where):
    """Problems for a name or a value that appears twice in one file."""
    problems, by_name, by_value = [], {}, {}
    for name, value, line in entries:
        if name in by_name:
            problems.append(f"{where}: {name} is defined twice (lines {by_name[name]} and {line})")
        else:
            by_name[name] = line
            by_value.setdefault(value, []).append(name)
    for value, names in sorted(by_value.items()):
        if len(names) > 1:
            shown = f"0x{value:02X}" if what == "opcode" else str(value)
            problems.append(f"{where}: {what} {shown} is used by {' and '.join(names)}")
    return problems


def compare(header_text, constants_text, python_text):
    """Every difference between the firmware's tables and tests/commands.py, as text lines."""
    h_cmds = header_commands(header_text)
    h_bits = header_feature_bits(constants_text)
    py = python_constants(python_text)
    p_cmds = [e for e in py if e[0].endswith("_CMD")]
    p_bits = [(n[len("FEATURE_"):], v, ln) for n, v, ln in py if n.startswith("FEATURE_")]

    problems = []
    problems += _twice(h_cmds, "opcode", "src/commands.h")
    problems += _twice(p_cmds, "opcode", "tests/commands.py")
    problems += _twice(h_bits, "feature bit", "src/constants.h")
    problems += _twice(p_bits, "feature bit", "tests/commands.py")

    H = {n: v for n, v, _ in h_cmds}
    P = {n: v for n, v, _ in p_cmds}
    for name, value, _ in h_cmds:
        if name not in P:
            problems.append(f"{name} = 0x{value:02X} is in src/commands.h, not in tests/commands.py")
        elif P[name] != value:
            problems.append(f"{name} is 0x{value:02X} in src/commands.h and 0x{P[name]:02X} in tests/commands.py")
    for name, value, _ in p_cmds:
        if name in H:
            continue
        if name in RETIRED:
            if value != RETIRED[name]:
                problems.append(f"{name} is 0x{value:02X} in tests/commands.py; the retired value is 0x{RETIRED[name]:02X}")
        else:
            problems.append(f"{name} = 0x{value:02X} is in tests/commands.py, not in src/commands.h")
    for name, value in sorted(RETIRED.items()):
        users = [n for n, v in H.items() if v == value]
        if users:
            problems.append(f"0x{value:02X} is retired ({name}) and src/commands.h uses it again for {users[0]}")

    HB = {n: v for n, v, _ in h_bits}
    PB = {n: v for n, v, _ in p_bits}
    for name, bit, _ in h_bits:
        if name not in PB:
            problems.append(f"feature_bit_{name.lower()} = {bit} is in src/constants.h, FEATURE_{name} is not in tests/commands.py")
        elif PB[name] != bit:
            problems.append(f"feature bit {name} is {bit} in src/constants.h and {PB[name]} in tests/commands.py")
    for name, bit, _ in p_bits:
        if name not in HB:
            problems.append(f"FEATURE_{name} = {bit} is in tests/commands.py, feature_bit_{name.lower()} is not in src/constants.h")

    return problems, len(h_cmds), len(h_bits)


def main():
    try:
        problems, n_cmds, n_bits = compare(HEADER.read_text(encoding="utf-8"),
                                           CONSTANTS.read_text(encoding="utf-8"),
                                           PYTHON.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ParseError) as e:
        print(f"command check: cannot run: {e}")
        return 2
    if problems:
        print(f"command check: {len(problems)} difference(s) between the firmware and tests/commands.py")
        for p in problems:
            print("  " + p)
        return 1
    print(f"command check: OK, {n_cmds} opcodes and {n_bits} feature bits agree by name and value")
    return 0


if __name__ == "__main__":
    sys.exit(main())
