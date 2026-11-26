import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from control_center.checks import (
    CheckResult,
    evaluate_post,
    evaluate_pre,
    expand_glob,
    fingerprint,
    unmet,
)
from control_center.config import Check


def _pre(checks, cwd, seen=None, cloud=lambda p: False, http=lambda u, t: 200):
    return evaluate_pre(checks, cwd, seen or set(), is_cloud_only=cloud, http_get=http)


def test_new_file_detects_unseen_even_if_older(tmp_path):
    f = tmp_path / "a.csv"
    f.write_text("x")
    os.utime(f, (1577836800, 1577836800))  # 2020
    chk = [Check("new_file", str(tmp_path / "*.csv"))]
    res = _pre(chk, tmp_path)[0]
    assert res.ok
    assert res.fingerprints == [fingerprint(f)]
    seen = {fingerprint(f)}
    res = _pre(chk, tmp_path, seen=seen)[0]
    assert not res.ok
    assert res.detail.startswith("no new file for ")
    assert res.fingerprints == []


def test_new_file_relative_to_cwd(tmp_path):
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "a.csv").write_text("x")
    assert _pre([Check("new_file", os.path.join("in", "*.csv"))], tmp_path)[0].ok


def test_files_local(tmp_path):
    a = tmp_path / "a.csv"
    b = tmp_path / "b.csv"
    a.write_text("x")
    b.write_text("y")
    chk = [Check("files_local", str(tmp_path / "*.csv"))]
    res = _pre(chk, tmp_path, cloud=lambda p: p.name == "b.csv")[0]
    assert not res.ok
    assert "1 file(s) only in the cloud" in res.detail
    assert "b.csv" in res.detail
    assert _pre(chk, tmp_path)[0].ok
    none = _pre([Check("files_local", str(tmp_path / "*.xyz"))], tmp_path)[0]
    assert not none.ok and none.detail.startswith("no file matches ")


def test_exists(tmp_path):
    (tmp_path / "here.txt").write_text("x")
    ok = _pre([Check("exists", "here.txt")], tmp_path)[0]
    bad = _pre([Check("exists", "gone.txt")], tmp_path)[0]
    assert ok.ok
    assert not bad.ok and bad.detail.startswith("missing: ")


def test_http_reachable(tmp_path):
    chk = [Check("http_reachable", "http://x.example/")]
    assert _pre(chk, tmp_path, http=lambda u, t: 404)[0].ok
    res = _pre(chk, tmp_path, http=lambda u, t: None)[0]
    assert not res.ok
    assert res.detail == "no answer from http://x.example/"


def test_http_timeout_is_20(tmp_path):
    seen = []
    _pre([Check("http_reachable", "http://x/")], tmp_path,
         http=lambda u, t: seen.append(t) or 200)
    assert seen == [20.0]


def test_all_checks_evaluated(tmp_path):
    chk = [
        Check("exists", "nope1"),
        Check("exists", "nope2", "input"),
        Check("http_reachable", "http://x/"),
    ]
    res = _pre(chk, tmp_path, http=lambda u, t: None)
    assert len(res) == 3
    assert len(unmet(res, "blocking")) == 2
    assert len(unmet(res, "input")) == 1


def test_modified_post(tmp_path):
    f = tmp_path / "out.csv"
    f.write_text("x")
    started = datetime.now() - timedelta(seconds=5)
    chk = [Check("modified", str(tmp_path / "out.csv"))]
    assert evaluate_post(chk, tmp_path, started)[0].ok
    os.utime(f, (1577836800, 1577836800))
    res = evaluate_post(chk, tmp_path, started)[0]
    assert not res.ok
    assert "not written by this run" in res.detail


def test_wrong_phase_raises(tmp_path):
    with pytest.raises(ValueError):
        _pre([Check("modified", "x")], tmp_path)
    with pytest.raises(ValueError):
        evaluate_post([Check("exists", "x")], tmp_path, datetime.now())


def test_glob_with_spaces_and_parentheses(tmp_path):
    d = tmp_path / "OneDrive - Org (x)" / "Input"
    d.mkdir(parents=True)
    (d / "a.csv").write_text("x")
    matches = expand_glob(str(tmp_path / "OneDrive - Org (x)" / "Input" / "*.csv"), tmp_path)
    assert matches == [d / "a.csv"]


def test_glob_brackets_in_literal_dir(tmp_path):
    d = tmp_path / "data [old]"
    d.mkdir()
    (d / "a.csv").write_text("x")
    assert expand_glob(str(d / "*.csv"), tmp_path) == [d / "a.csv"]


def test_to_dict():
    r = CheckResult("exists", "t", "blocking", True, "ok", ["f"])
    assert r.to_dict() == {"check": "exists", "target": "t", "kind": "blocking",
                           "ok": True, "detail": "ok", "fingerprints": ["f"]}


def test_excel_lock_files_are_ignored(tmp_path):
    (tmp_path / "~$export.xlsx").write_text("lock")
    (tmp_path / "export.xlsx").write_text("data")
    assert expand_glob("*.xlsx", tmp_path) == [tmp_path / "export.xlsx"]
    res = _pre([Check("new_file", "*.xlsx")], tmp_path)[0]
    assert res.fingerprints == [fingerprint(tmp_path / "export.xlsx")]


def test_file_vanishing_between_glob_and_stat_is_skipped(tmp_path, monkeypatch):
    from control_center import checks
    real = tmp_path / "real.csv"
    real.write_text("x")
    gone = tmp_path / "gone.csv"
    monkeypatch.setattr(checks, "expand_glob", lambda t, cwd: [gone, real])
    res = _pre([Check("new_file", "*.csv")], tmp_path)[0]
    assert res.fingerprints == [fingerprint(real)]
    started = datetime.now() - timedelta(seconds=5)
    post = evaluate_post([Check("modified", "*.csv")], tmp_path, started)[0]
    assert post.ok and post.detail == "1 file(s) written"


def test_renamed_inputs_found_by_size_and_mtime(tmp_path):
    from control_center.checks import renamed_inputs
    src = tmp_path / "export.xlsx"
    src.write_text("data")
    before = {fingerprint(src)}
    src.rename(tmp_path / "GEDULD_2026_11_01.xlsx")
    (tmp_path / "other.xlsx").write_text("different size")
    found = renamed_inputs([Check("new_file", "*.xlsx", "input"),
                            Check("exists", "x")], tmp_path, before)
    assert found == {fingerprint(tmp_path / "GEDULD_2026_11_01.xlsx")}
    assert renamed_inputs([Check("new_file", "*.xlsx")], tmp_path, set()) \
        == set()
