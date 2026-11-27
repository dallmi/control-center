"""Read the command-line options a Python script defines with argparse.

The script is parsed as text, never imported or run, so looking at a script
has no side effects. What can be read reliably is what is written literally
in `add_argument(...)` calls: the flags, the action, choices, default, help,
required, nargs and type. Anything computed at run time is left out; the page
keeps a free-text field for the rest.
"""
from __future__ import annotations

import ast
from pathlib import Path

MAX_BYTES = 2_000_000
MAX_OPTIONS = 60
SKIP_ACTIONS = frozenset({"help", "version"})
FLAG_ACTIONS = frozenset({"store_true", "store_false", "count", "store_const",
                          "append_const"})
_MISSING = object()


def _literal(node: ast.AST, names: dict):
    """The value a node spells out, or _MISSING when it is computed."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name) and node.id in names:
        return names[node.id]
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        items = [_literal(e, names) for e in node.elts]
        return _MISSING if any(i is _MISSING for i in items) else items
    if (isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub)
            and isinstance(node.operand, ast.Constant)
            and isinstance(node.operand.value, (int, float))):
        return -node.operand.value
    return _MISSING


def _module_names(tree: ast.Module) -> dict:
    """Module-level `NAME = <literal>` assignments (choices are often kept
    in such a constant)."""
    names: dict = {}
    for node in tree.body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)):
            value = _literal(node.value, names)
            if value is not _MISSING:
                names[node.targets[0].id] = value
    return names


def _action(node: ast.AST | None) -> str:
    if node is None:
        return "store"
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Attribute):  # argparse.BooleanOptionalAction
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return "store"


def _type_name(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Name) and node.id in ("int", "float", "str"):
        return node.id
    return None


def _text(value) -> str | None:
    """A default or choice as the text one would type on the command line."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (str, int, float)):
        return str(value)
    return None


def _option(call: ast.Call, names: dict) -> dict | None:
    flags = []
    for arg in call.args:
        value = _literal(arg, names)
        if not isinstance(value, str) or not value:
            return None  # a computed flag: nothing reliable to show
        flags.append(value)
    if not flags:
        return None
    kw = {k.arg: k.value for k in call.keywords if k.arg}
    action = _action(kw.get("action"))
    if action in SKIP_ACTIONS:
        return None
    optional = flags[0].startswith("-")
    if optional and not all(f.startswith("-") for f in flags):
        return None
    name = next((f for f in flags if f.startswith("--")), flags[0])

    def lit(key):
        return _literal(kw[key], names) if key in kw else _MISSING

    choices = lit("choices")
    choice_texts = None
    if isinstance(choices, list):
        choice_texts = [t for t in (_text(c) for c in choices)
                        if t is not None]
    default = lit("default")
    help_text = lit("help")
    nargs = lit("nargs")
    required = lit("required") is True
    negative = None
    if action == "BooleanOptionalAction" and name.startswith("--"):
        kind, negative = "flag", "--no-" + name[2:]
    elif optional and action in FLAG_ACTIONS:
        kind = "flag"
    elif not optional:
        kind = "positional"
        required = nargs not in ("?", "*")
    elif choice_texts:
        kind = "choice"
    else:
        kind = "value"
    if kind == "positional" and action in FLAG_ACTIONS:
        return None
    default_text = None if default is _MISSING else _text(default)
    if isinstance(help_text, str):
        help_text = " ".join(help_text.replace(
            "%(default)s", default_text or "").split())
    else:
        help_text = ""
    metavar = lit("metavar")
    return {
        "flags": flags,
        "name": name,
        "kind": kind,
        "choices": choice_texts if kind != "flag" else None,
        "default": default_text,
        "help": help_text,
        "required": required,
        "multiple": nargs in ("+", "*") or (
            isinstance(nargs, int) and not isinstance(nargs, bool)
            and nargs > 1) or action in ("append", "extend"),
        "metavar": metavar if isinstance(metavar, str) else None,
        "negative": negative,
        "type": _type_name(kw.get("type")),
    }


def options_from_source(source: str) -> dict:
    """{"options": [...], "subcommands": bool} for a script's source text.
    A script that does not parse, or uses no argparse, has no options."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return {"options": [], "subcommands": False}
    names = _module_names(tree)
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute)]
    calls.sort(key=lambda n: (n.lineno, n.col_offset))
    options, seen = [], set()
    for call in calls:
        if call.func.attr != "add_argument":
            continue
        opt = _option(call, names)
        if opt is None or opt["name"] in seen:
            continue
        seen.add(opt["name"])
        options.append(opt)
        if len(options) >= MAX_OPTIONS:
            break
    return {"options": options,
            "subcommands": any(c.func.attr == "add_subparsers"
                               for c in calls)}


def script_options(path: Path) -> dict:
    """The options of the script at `path`; raises OSError when it cannot
    be read."""
    data = Path(path).read_bytes()[:MAX_BYTES + 1]
    if len(data) > MAX_BYTES:
        return {"options": [], "subcommands": False}
    return options_from_source(data.decode("utf-8", errors="replace"))
