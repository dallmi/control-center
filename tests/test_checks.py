import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from control_center.checks import (
    CheckResult,
    evaluate_post,
    evaluate_pre,
    cached_hasher,
    content_hash,
    expand_glob,
    fingerprint,
    input_periods,
    legacy_seen_hashes,
    unmet,
)
from control_center.config import Check


def _pre(checks, cwd, seen=None, cloud=lambda p: False, http=lambda u, t: 200,
         **kw):
    return evaluate_pre(checks, cwd, seen or set(), is_cloud_only=cloud,
                        http_get=http, **kw)


def test_new_file_detects_unseen_even_if_older(tmp_path):
    f = tmp_path / "a.csv"
    f.write_text("x")
    os.utime(f, (1577836800, 1577836800))  # 2020
    chk = [Check("new_file", str(tmp_path / "*.csv"))]
    res = _pre(chk, tmp_path)[0]
    assert res.ok
    assert res.fingerprints == [content_hash(f)]
    seen = {content_hash(f)}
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
    assert res.fingerprints == [content_hash(tmp_path / "export.xlsx")]


def test_file_vanishing_between_glob_and_stat_is_skipped(tmp_path, monkeypatch):
    from control_center import checks
    real = tmp_path / "real.csv"
    real.write_text("x")
    gone = tmp_path / "gone.csv"
    monkeypatch.setattr(checks, "expand_glob", lambda t, cwd: [gone, real])
    res = _pre([Check("new_file", "*.csv")], tmp_path)[0]
    assert res.fingerprints == [content_hash(real)]
    started = datetime.now() - timedelta(seconds=5)
    post = evaluate_post([Check("modified", "*.csv")], tmp_path, started)[0]
    assert post.ok and post.detail == "1 file(s) written"


def test_content_hash_is_sha256_hex(tmp_path):
    import hashlib
    f = tmp_path / "a.bin"
    f.write_bytes(b"abc" * 1000)
    assert content_hash(f) == hashlib.sha256(b"abc" * 1000).hexdigest()


def test_identical_copy_with_new_mtime_is_not_new(tmp_path):
    f = tmp_path / "GEDULD.xlsx"
    f.write_bytes(b"november data")
    seen = {content_hash(f)}
    f.unlink()
    copy = tmp_path / "GEDULD.xlsx"
    copy.write_bytes(b"november data")
    os.utime(copy, (1893456000, 1893456000))  # 2030: a different mtime
    other = tmp_path / "copy of GEDULD.xlsx"
    other.write_bytes(b"november data")
    res = _pre([Check("new_file", "*.xlsx", "input")], tmp_path, seen=seen)[0]
    assert not res.ok and res.fingerprints == []


def test_changed_content_same_name_is_new(tmp_path):
    f = tmp_path / "GEDULD.xlsx"
    f.write_bytes(b"november v1")
    seen = {content_hash(f)}
    f.write_bytes(b"november v2")  # same name and size, other content
    res = _pre([Check("new_file", "*.xlsx", "input")], tmp_path, seen=seen)[0]
    assert res.ok
    assert res.fingerprints == [content_hash(f)]


def test_identical_new_copies_count_once(tmp_path):
    (tmp_path / "a.csv").write_text("same")
    (tmp_path / "b.csv").write_text("same")
    res = _pre([Check("new_file", "*.csv")], tmp_path)[0]
    assert res.ok and res.detail == "1 new file(s)"
    assert res.fingerprints == [content_hash(tmp_path / "a.csv")]


def test_legacy_fingerprint_counts_as_seen_without_hashing(tmp_path):
    f = tmp_path / "GEDULD_2026_10_31.xlsx"
    f.write_bytes(b"october")
    calls = []

    def hasher(p):
        calls.append(p)
        return content_hash(p)
    res = _pre([Check("new_file", "*.xlsx", "input")], tmp_path,
               seen={fingerprint(f)}, hasher=hasher)[0]
    assert not res.ok
    assert calls == []


def test_cached_hasher_reads_each_file_once(tmp_path):
    class Cache(dict):
        def put(self, k, v):
            self[k] = v
    f = tmp_path / "big.xlsx"
    f.write_bytes(b"x" * 100)
    reads = []

    def counting(p):
        reads.append(p)
        return content_hash(p)
    cache = Cache()
    first = cached_hasher(cache, counting)
    chk = [Check("new_file", "*.xlsx", "input")]
    assert _pre(chk, tmp_path, hasher=first)[0].ok
    assert len(reads) == 1
    # A later listing with a new hasher on the same cache: no re-read.
    second = cached_hasher(cache, counting)
    assert _pre(chk, tmp_path, hasher=second)[0].fingerprints \
        == [content_hash(f)]
    assert len(reads) == 1
    (key,) = cache
    st = f.stat()
    assert key == f"{f}|{st.st_size}|{st.st_mtime_ns}"
    # A changed file (new size and mtime) is read again.
    f.write_bytes(b"y" * 101)
    _pre(chk, tmp_path, hasher=second)
    assert len(reads) == 2


def test_cached_hasher_skips_caching_a_file_changing_while_read(tmp_path):
    class Cache(dict):
        def put(self, k, v):
            self[k] = v
    f = tmp_path / "growing.xlsx"
    f.write_bytes(b"part")

    def appending(p):
        h = content_hash(p)
        with open(p, "ab") as fh:
            fh.write(b" more")
        return h
    cache = Cache()
    cached_hasher(cache, appending)(f)
    assert cache == {}


def test_file_vanishing_before_hashing_is_skipped(tmp_path):
    (tmp_path / "a.csv").write_text("x")
    (tmp_path / "b.csv").write_text("y")

    def hasher(p):
        if p.name == "a.csv":
            raise FileNotFoundError(p)
        return content_hash(p)
    res = _pre([Check("new_file", "*.csv")], tmp_path, hasher=hasher)[0]
    assert res.fingerprints == [content_hash(tmp_path / "b.csv")]


def test_unreadable_file_is_named_in_detail(tmp_path):
    (tmp_path / "locked.xlsx").write_text("x")

    def hasher(p):
        raise PermissionError(13, "Access is denied")
    res = _pre([Check("new_file", "*.xlsx", "input")], tmp_path,
               hasher=hasher)[0]
    assert not res.ok
    assert res.detail.startswith("no new file for *.xlsx")
    assert "cannot read 1 file(s): locked.xlsx" in res.detail
    (tmp_path / "fine.xlsx").write_text("y")
    res = _pre([Check("new_file", "*.xlsx", "input")], tmp_path,
               hasher=lambda p: hasher(p) if p.name == "locked.xlsx"
               else content_hash(p))[0]
    assert res.ok
    assert res.detail == "1 new file(s); cannot read 1 file(s): locked.xlsx"


def test_legacy_seen_hashes(tmp_path):
    old = tmp_path / "GEDULD_2026_10_31.xlsx"
    old.write_bytes(b"october")
    known = tmp_path / "GEDULD_2026_09_30.xlsx"
    known.write_bytes(b"september")
    (tmp_path / "unseen.xlsx").write_bytes(b"new")
    seen = {fingerprint(old), fingerprint(known), content_hash(known)}
    checks = [Check("new_file", "*.xlsx", "input"), Check("exists", "x")]
    assert legacy_seen_hashes(checks, tmp_path, seen, content_hash) \
        == {content_hash(old)}


RX = "GEDULD_(?P<y>[0-9]{4})_(?P<m>[0-9]{2})"


def test_input_periods_from_names_of_new_inputs(tmp_path):
    raw = tmp_path / "export.xlsx"
    raw.write_bytes(b"november")
    new = {content_hash(raw)}
    raw.rename(tmp_path / "GEDULD_2026_11_30.xlsx")  # what step 1 does
    (tmp_path / "GEDULD_2026_10_31.xlsx").write_bytes(b"october")  # old
    (tmp_path / "GEDULD_2026_13_01.xlsx").write_bytes(b"november")  # bad month
    checks = [Check("new_file", "*.xlsx", "input", RX)]
    assert input_periods(checks, [new], tmp_path, content_hash) == ["2026-11"]
    plain = [Check("new_file", "*.xlsx", "input")]
    assert input_periods(plain, [new], tmp_path, content_hash) == []


def test_input_periods_only_hashes_files_whose_name_matches(tmp_path):
    (tmp_path / "GEDULD_2026_12_01.xlsx").write_bytes(b"dec")
    (tmp_path / "unrelated.xlsx").write_bytes(b"other")
    calls = []

    def hasher(p):
        calls.append(p.name)
        return content_hash(p)
    checks = [Check("new_file", "*.xlsx", "input", RX)]
    got = input_periods(checks, [{content_hash(tmp_path / "GEDULD_2026_12_01.xlsx")}],
                        tmp_path, hasher)
    assert got == ["2026-12"]
    assert calls == ["GEDULD_2026_12_01.xlsx"]
