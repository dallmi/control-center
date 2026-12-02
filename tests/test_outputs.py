from datetime import date, datetime
from pathlib import Path

import pytest

from control_center.config import OutputRule
from control_center.outputs import (
    PRESETS, date_width, generalize, match, rule_key, shift_date, subfolder_name,
    target_folder,
    with_option,
)


def rule(**kw):
    base = dict(source=r"D:\R\a.csv", kind="file", deliver_to=Path("T"))
    base.update(kw)
    return OutputRule(**base)


@pytest.mark.parametrize("raw, out", [
    (r"R\Circle\2027_01\a.csv", r"R\Circle\<date>\a.csv"),
    (r"R\daily_2027-01-31.csv", r"R\daily_<date>.csv"),
    (r"R\x_202701.csv", r"R\x_<date>.csv"),
    (r"R\x_20270131.csv", r"R\x_<date>.csv"),
    (r"R\2027\a.csv", r"R\<date>\a.csv"),
    (r"R\report_2027_13.csv", r"R\report_2027_13.csv"),
    (r"R\1234567890123.json", r"R\1234567890123.json"),
    (r"R\v2027x\a.csv", r"R\v2027x\a.csv")])
def test_generalize(raw, out):
    assert generalize(raw) == out


def test_presets():
    assert PRESETS["Year_Month"] == "{YYYY}_{MM}"
    assert PRESETS["Date and time"] == "{YYYY}-{MM}-{DD}_{hhmm}"


def test_match_is_case_insensitive_and_reads_the_date():
    r = rule(source=r"D:\R\<date>\a.csv")
    m = match(r, Path(r"d:\r\2027_02\A.CSV"))
    assert m and m.when == date(2027, 2, 1) and m.relative == "A.CSV"


def test_match_rejects_other_files_and_fake_dates():
    r = rule(source=r"D:\R\<date>\a.csv")
    assert match(r, Path(r"D:\R\2027_02\b.csv")) is None
    assert match(r, Path(r"D:\R\2027_13\a.csv")) is None
    assert match(r, Path(r"D:\R\12027_02\a.csv")) is None


def test_match_works_with_real_posix_paths(tmp_path):
    r = rule(source=str(tmp_path / "<date>" / "a.csv"))
    m = match(r, tmp_path / "20270215" / "a.csv")
    assert m and m.when == date(2027, 2, 15)


def test_match_without_date_marker():
    m = match(rule(), Path(r"d:\r\A.csv"))
    assert m and m.when is None and m.relative == "A.csv"


def test_folder_rule_keeps_relative_path():
    r = rule(source=r"D:\R\pack", kind="folder")
    m = match(r, Path(r"D:\R\pack\sub\x.md"))
    assert m and m.relative == "sub/x.md"
    assert match(r, Path(r"D:\R\pack")) is None
    assert match(r, Path(r"D:\R\packed\x.md")) is None


def test_shift_clamps_to_month_end():
    assert shift_date(datetime(2027, 1, 31), 1, "month") == datetime(2027, 2, 28)
    assert shift_date(datetime(2028, 2, 29), 1, "year") == datetime(2029, 2, 28)
    assert shift_date(datetime(2027, 1, 15), -1, "month") == datetime(2026, 12, 15)
    assert shift_date(datetime(2027, 1, 31), 1, "day") == datetime(2027, 2, 1)


def test_subfolder_name():
    when = datetime(2027, 2, 3, 7, 5)
    assert subfolder_name("{YYYY}-{MM}-{DD}_{hhmm}", when) == "2027-02-03_0705"


def test_target_newest_is_deliver_to(tmp_path):
    r = rule(deliver_to=tmp_path)
    assert target_folder(r, datetime(2027, 1, 15), None) == tmp_path


def test_target_history_run_date_plus_one_month(tmp_path):
    r = rule(versions="history", subfolder="{YYYY}_{MM}", shift=1, deliver_to=tmp_path)
    assert target_folder(r, datetime(2027, 1, 15, 7, 30), None) == tmp_path / "2027_02"


def test_target_from_source_date(tmp_path):
    r = rule(versions="history", subfolder="{YYYY}_{MM}", date="source", deliver_to=tmp_path)
    assert target_folder(r, datetime(2027, 1, 15), date(2026, 11, 1)) == tmp_path / "2026_11"


def test_with_option_replaces_and_appends():
    assert with_option('agentpack.ps1 -Out "C:\\a b" -NoOpen', "-Out", r"D:\T") == 'agentpack.ps1 -Out "D:\\T" -NoOpen'
    assert with_option("x.py --out C:\\old --a 1", "--out", r"D:\T") == 'x.py --out "D:\\T" --a 1'
    assert with_option("x.py --a 1", "--out", r"D:\T") == 'x.py --a 1 --out "D:\\T"'


def test_rule_with_several_date_parts_matches():
    r = rule(source=generalize(r"D:\R\2027\2027_01\a.csv"))
    assert r.source.count("<date>") == 2
    m = match(r, Path(r"d:\r\2027\2027_01\A.csv"))
    assert m and m.when == date(2027, 1, 1)
    assert match(r, Path(r"d:\r\2027\2027_13\A.csv")) is None


def test_date_width_is_the_widest_part():
    assert date_width(r"D:\R\2027_02\a_2027_02_03.csv") == "day"
    assert date_width(r"D:\R\a_202702.csv") == "month"
    assert date_width(r"D:\R\2027\a.csv") == "year"
    assert date_width(r"D:\R\2027\a_2027_02.csv") == "month"
    assert date_width(r"D:\R\a.csv") is None
    assert date_width(r"D:\R\report_2027_13.csv") is None


def test_rule_key_names_kind_source_how_and_target():
    r = rule(source=r"D:\R\<date>\a.csv", deliver_to=Path(r"D:\T"),
             how="env:OUT", setting_folder=Path(r"D:\S"))
    assert rule_key(r) == "file|" + r"D:\R\<date>\a.csv" + "|env:OUT|" \
        + str(Path(r"D:\T"))
    # versions, subfolder and the setting folder do not change the identity
    assert rule_key(r) == rule_key(rule(
        source=r"D:\R\<date>\a.csv", deliver_to=Path(r"D:\T"), how="env:OUT",
        versions="history", subfolder="{YYYY}"))
    assert rule_key(r) != rule_key(rule(source=r"D:\R\<date>\b.csv",
                                        deliver_to=Path(r"D:\T"),
                                        how="env:OUT"))


def test_with_option_doubles_a_trailing_backslash():
    # "X:\" would end the quote with \" on the Windows command line
    assert with_option("run.py", "--out", "X:\\") == 'run.py --out "X:\\\\"'
    assert with_option('run.py --out "D:\\a"', "--out", "D:\\b\\") \
        == 'run.py --out "D:\\b\\\\"'
    assert with_option("run.py", "--out", "D:\\b") == 'run.py --out "D:\\b"'
    # the doubled value is replaced cleanly by the next run's value
    once = with_option("run.py", "--out", "X:\\")
    assert with_option(once, "--out", "Y:\\T") == 'run.py --out "Y:\\T"'
