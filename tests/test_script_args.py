"""Reading a script's argparse options without running it."""
from control_center.script_args import options_from_source, script_options

SCRIPT = '''
import argparse

MODES = ["daily", "monthly"]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("input", help="file to read")
    p.add_argument("-f", "--full", action="store_true",
                   help="rebuild "
                        "everything")
    p.add_argument("--mode", choices=MODES, default="daily",
                   help="what to build (default: %(default)s)")
    p.add_argument("--year", type=int, default=2026, required=True)
    p.add_argument("--tag", nargs="+", metavar="TAG")
    p.add_argument("--color", action=argparse.BooleanOptionalAction)
    p.add_argument("--version", action="version", version="1")
    p.add_argument("--limit", type=int, default=-1)
    p.add_argument("extra", nargs="*")
    return p.parse_args()
'''


def by_name(source=SCRIPT):
    return {o["name"]: o for o in options_from_source(source)["options"]}


def test_options_in_the_order_they_are_defined():
    names = [o["name"] for o in options_from_source(SCRIPT)["options"]]
    assert names == ["input", "--full", "--mode", "--year", "--tag",
                     "--color", "--limit", "extra"]


def test_flag_and_its_help():
    full = by_name()["--full"]
    assert full["kind"] == "flag" and full["flags"] == ["-f", "--full"]
    assert full["help"] == "rebuild everything"
    assert full["choices"] is None and full["negative"] is None


def test_choices_from_a_module_constant_and_default_in_help():
    mode = by_name()["--mode"]
    assert mode["kind"] == "choice"
    assert mode["choices"] == ["daily", "monthly"]
    assert mode["default"] == "daily"
    assert mode["help"] == "what to build (default: daily)"


def test_value_option_with_type_default_and_required():
    year = by_name()["--year"]
    assert year["kind"] == "value" and year["type"] == "int"
    assert year["default"] == "2026" and year["required"] is True
    assert by_name()["--limit"]["default"] == "-1"


def test_multiple_values_and_metavar():
    tag = by_name()["--tag"]
    assert tag["multiple"] is True and tag["metavar"] == "TAG"


def test_boolean_optional_action_has_a_negative_form():
    color = by_name()["--color"]
    assert color["kind"] == "flag" and color["negative"] == "--no-color"


def test_positionals_required_unless_optional_nargs():
    opts = by_name()
    assert opts["input"]["kind"] == "positional" and opts["input"]["required"]
    assert opts["extra"]["required"] is False and opts["extra"]["multiple"]


def test_version_and_help_actions_are_left_out():
    assert "--version" not in by_name()


def test_computed_flags_and_values_are_left_out():
    src = '''
import argparse
p = argparse.ArgumentParser()
name = "--" + "dyn"
p.add_argument(name)
p.add_argument("--when", default=today(), choices=load())
p.add_argument("--same")
p.add_argument("--same")
'''
    opts = options_from_source(src)["options"]
    assert [o["name"] for o in opts] == ["--when", "--same"]
    assert opts[0]["default"] is None and opts[0]["choices"] is None
    assert opts[0]["kind"] == "value"


def test_subcommands_are_reported():
    src = "import argparse\np = argparse.ArgumentParser()\ns = p.add_subparsers()\n"
    assert options_from_source(src) == {"options": [], "subcommands": True}


def test_script_without_argparse_or_with_a_syntax_error_has_no_options():
    assert options_from_source("print('hi')\n") == {
        "options": [], "subcommands": False}
    assert options_from_source("def broken(:\n") == {
        "options": [], "subcommands": False}


def test_script_options_reads_a_file_and_never_runs_it(tmp_path):
    marker = tmp_path / "ran.txt"
    script = tmp_path / "s.py"
    script.write_text(
        "import argparse\n"
        f"open({str(marker)!r}, 'w').write('x')\n"
        "p = argparse.ArgumentParser()\n"
        "p.add_argument('--über', action='store_true')\n",
        encoding="utf-8")
    out = script_options(script)
    assert [o["name"] for o in out["options"]] == ["--über"]
    assert not marker.exists()
