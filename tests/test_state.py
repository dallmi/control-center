from datetime import datetime, timedelta

import pytest

from control_center import state
from control_center.state import (
    KEEP_RUNS, STALE_AFTER, RunRecord, StateStore, StepResult, machine_id,
)

T0 = datetime(2026, 3, 2, 9, 0, 0)


def make_store(tmp_path, alive=True, machine="m1"):
    flag = {"alive": alive}
    store = StateStore(tmp_path / "state", machine, lambda pid: flag["alive"])
    return store, flag


def test_machine_id():
    mid = machine_id("PC-01")
    assert len(mid) == 8
    assert mid == machine_id("PC-01")
    assert mid != machine_id("PC-02")


def test_record_roundtrip(tmp_path):
    store, _ = make_store(tmp_path)
    rec = store.new_run("job", "manual", ["a", "b"], 42, T0)
    rec.steps[0] = StepResult("a", "ok", 0, "2026-03-02T09:00:01", "2026-03-02T09:00:05")
    rec.checks = [{"name": "c", "ok": True}]
    rec.outcome = "succeeded"
    rec.ended = T0 + timedelta(seconds=9)
    rec.reason = "done"
    store.save(rec)
    back = store.get("job", rec.run_id, T0)
    assert back == rec
    assert RunRecord.from_dict(rec.to_dict()) == rec
    assert rec.to_dict()["started"] == "2026-03-02T09:00:00"


def test_run_id_collision_suffix(tmp_path):
    store, _ = make_store(tmp_path)
    ids = [store.new_run("job", "manual", [], 1, T0).run_id for _ in range(3)]
    assert ids == ["20260302-090000", "20260302-090000-2", "20260302-090000-3"]


def test_interrupted_when_pid_gone_same_machine(tmp_path):
    store, flag = make_store(tmp_path)
    store.new_run("job", "manual", [], 7, T0)
    assert store.runs("job", T0)[0].outcome == "running"
    flag["alive"] = False
    rec = store.runs("job", T0)[0]
    assert rec.outcome == "interrupted"
    on_disk = store.runs("job", T0)[0]
    assert on_disk.outcome == "interrupted"
    flag["alive"] = True
    assert store.runs("job", T0)[0].outcome == "running"  # not rewritten


def test_foreign_machine_running_is_trusted_until_heartbeat_stale(tmp_path):
    store, flag = make_store(tmp_path, alive=False)
    rec = RunRecord("job", "20260302-090000", "manual", "other", 1, T0, T0)
    store.save(rec)
    assert store.runs("job", T0 + timedelta(minutes=1))[0].outcome == "running"
    assert store.runs("job", T0 + timedelta(minutes=4))[0].outcome == "interrupted"


def test_runs_newest_first(tmp_path):
    store, _ = make_store(tmp_path)
    a = store.new_run("job", "manual", [], 1, T0)
    b = store.new_run("job", "manual", [], 1, T0 + timedelta(minutes=5))
    assert [r.run_id for r in store.runs("job", T0)] == [b.run_id, a.run_id]
    assert store.runs("nope", T0) == []


def test_lock_exclusive_and_stale_takeover(tmp_path):
    store, flag = make_store(tmp_path)
    lock = store.acquire("job", 1, T0)
    assert lock is not None
    assert store.acquire("job", 2, T0) is None
    flag["alive"] = False
    taken = store.acquire("job", 2, T0)
    assert taken is not None
    flag["alive"] = True
    taken.release()
    again = store.acquire("job", 3, T0)
    assert again is not None
    # old holder releasing must not delete the new holder's lock
    lock.release()
    assert store.acquire("job", 4, T0) is None


def test_lock_stale_by_heartbeat_and_refresh(tmp_path):
    store, _ = make_store(tmp_path)
    lock = store.acquire("job", 1, T0)
    later = T0 + timedelta(minutes=2)
    lock.refresh(later)
    assert store.acquire("job", 2, T0 + timedelta(minutes=4)) is None
    assert store.acquire("job", 2, T0 + timedelta(minutes=6)) is not None


def test_no_new_data_keeps_only_latest(tmp_path):
    store, _ = make_store(tmp_path)
    ids = []
    for i in range(3):
        rec = store.new_run("job", "auto", [], 1, T0 + timedelta(minutes=i))
        rec.outcome = "no_new_data"
        store.save(rec)
        ids.append(rec.run_id)
    ok = store.new_run("job", "auto", [], 1, T0 + timedelta(minutes=9))
    ok.outcome = "succeeded"
    store.save(ok)
    got = {r.run_id for r in store.runs("job", T0)}
    assert got == {ids[2], ok.run_id}


def test_prune_keeps_50_and_deletes_logs(tmp_path):
    store, _ = make_store(tmp_path)
    ids = []
    for i in range(KEEP_RUNS + 5):
        rec = store.new_run("job", "auto", [], 1, T0 + timedelta(minutes=i))
        rec.outcome = "succeeded"
        store.log_path("job", rec.run_id).parent.mkdir(parents=True, exist_ok=True)
        store.log_path("job", rec.run_id).write_text("x")
        store.save(rec)
        ids.append(rec.run_id)
    runs = store.runs("job", T0)
    assert len(runs) == KEEP_RUNS
    assert runs[0].run_id == ids[-1]
    assert not store.log_path("job", ids[0]).exists()
    assert store.log_path("job", ids[-1]).exists()


def test_seen_union(tmp_path):
    store, _ = make_store(tmp_path)
    assert store.read_seen("job") == set()
    store.write_seen("job", {"a", "b"})
    store.write_seen("job", {"b", "c"})
    assert store.read_seen("job") == {"a", "b", "c"}


def test_cancel_flag(tmp_path):
    store, _ = make_store(tmp_path)
    assert not store.cancel_requested("job", "r1")
    store.request_cancel("job", "r1")
    assert store.cancel_requested("job", "r1")
    assert not store.cancel_requested("job", "r2")


def test_last_remind(tmp_path):
    store, _ = make_store(tmp_path)
    assert store.last_remind() is None
    store.set_last_remind(T0)
    assert store.last_remind() == T0


def _lock_file(store, name="job"):
    return store.root / "locks" / f"{name}.lock"


def test_empty_lock_fresh_mtime_is_held(tmp_path):
    store, _ = make_store(tmp_path)
    p = _lock_file(store)
    p.parent.mkdir(parents=True)
    p.write_text("")
    now = datetime.fromtimestamp(p.stat().st_mtime)
    assert store.acquire("job", 1, now) is None
    assert p.exists()


def test_empty_lock_old_mtime_is_stale(tmp_path):
    store, _ = make_store(tmp_path)
    p = _lock_file(store)
    p.parent.mkdir(parents=True)
    p.write_text("")
    now = datetime.fromtimestamp(p.stat().st_mtime) + STALE_AFTER + timedelta(seconds=5)
    assert store.acquire("job", 1, now) is not None
    assert not list(p.parent.glob("*.stale-*"))


def test_second_takeover_finds_fresh_lock(tmp_path):
    store, flag = make_store(tmp_path)
    store.acquire("job", 1, T0)
    flag["alive"] = False
    first = store.acquire("job", 2, T0)
    assert first is not None
    flag["alive"] = True
    assert store.acquire("job", 3, T0) is None
    assert _lock_file(store).exists()
    assert not list(_lock_file(store).parent.glob("*.stale-*"))


def test_write_atomic_retries_permission_error(tmp_path, monkeypatch):
    real_replace = state.os.replace
    calls = []

    def flaky(src, dst):
        calls.append(dst)
        if len(calls) <= 2:
            raise PermissionError(13, "Access is denied")
        return real_replace(src, dst)

    monkeypatch.setattr(state.os, "replace", flaky)
    monkeypatch.setattr(state, "REPLACE_RETRY_DELAY", 0)
    target = tmp_path / "x.json"
    state._write_atomic(target, "{}")
    assert len(calls) == 3
    assert target.read_text(encoding="utf-8") == "{}"
    assert [p.name for p in tmp_path.iterdir()] == ["x.json"]


def test_write_atomic_gives_up_and_cleans_tmp(tmp_path, monkeypatch):
    calls = []

    def always_denied(src, dst):
        calls.append(dst)
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(state.os, "replace", always_denied)
    monkeypatch.setattr(state, "REPLACE_RETRY_DELAY", 0)
    target = tmp_path / "x.json"
    with pytest.raises(PermissionError):
        state._write_atomic(target, "{}")
    assert len(calls) == state.REPLACE_ATTEMPTS
    assert list(tmp_path.iterdir()) == []


def _flaky_open(monkeypatch, failures):
    """Patch open() in state: the first `failures` calls raise PermissionError
    (a share hiccup, a file pending delete); later calls are real."""
    import builtins
    calls = []

    def fake(*a, **k):
        calls.append(a[0])
        if len(calls) <= failures:
            raise PermissionError(13, "Access is denied")
        return builtins.open(*a, **k)

    monkeypatch.setattr(state, "open", fake, raising=False)
    monkeypatch.setattr(state, "LOCK_RETRY_DELAY", 0)
    return calls


def test_acquire_permission_error_counts_as_held(tmp_path, monkeypatch):
    store, _ = make_store(tmp_path)
    calls = _flaky_open(monkeypatch, failures=100)
    assert store.acquire("job", 1, T0) is None
    assert len(calls) == 1 + state.LOCK_OS_RETRIES


def test_acquire_retries_transient_permission_error(tmp_path, monkeypatch):
    store, _ = make_store(tmp_path)
    calls = _flaky_open(monkeypatch, failures=2)
    lock = store.acquire("job", 1, T0)
    assert lock is not None
    assert len(calls) == 3


def test_acquire_takeover_rename_denied_counts_as_held(tmp_path, monkeypatch):
    store, flag = make_store(tmp_path)
    assert store.acquire("job", 1, T0) is not None
    flag["alive"] = False  # stale: a takeover is attempted
    renames = []

    def denied(src, dst):
        renames.append(dst)
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(state.os, "rename", denied)
    monkeypatch.setattr(state, "LOCK_RETRY_DELAY", 0)
    assert store.acquire("job", 2, T0) is None
    assert len(renames) == 1 + state.LOCK_OS_RETRIES


# -- periods and the hash cache ---------------------------------------

H1, H2, H3 = "1" * 64, "2" * 64, "3" * 64


def test_record_periods_roundtrip_and_legacy_none(tmp_path):
    store, _ = make_store(tmp_path)
    rec = store.new_run("job", "manual", ["a"], 1, T0)
    assert rec.periods is None
    rec.periods = ["2026-11"]
    rec.outcome = "succeeded"
    store.save(rec)
    assert store.get("job", rec.run_id, T0).periods == ["2026-11"]
    old = rec.to_dict()
    del old["periods"]  # a record written before the field existed
    assert RunRecord.from_dict(old).periods is None
    rec.periods = []
    assert RunRecord.from_dict(rec.to_dict()).periods == []


def test_record_deliveries_roundtrip_and_legacy_empty(tmp_path):
    store, _ = make_store(tmp_path)
    rec = store.new_run("job", "manual", ["a"], 1, T0)
    assert rec.deliveries == []
    item = {"rule": 0, "status": "failed", "target": "T", "files": 0,
            "reason": "delivery folder missing: T"}
    rec.deliveries = [item]
    store.save(rec)
    assert store.get("job", rec.run_id, T0).deliveries == [item]
    old = rec.to_dict()
    del old["deliveries"]  # a record written before the field existed
    assert RunRecord.from_dict(old).deliveries == []


def test_hash_cache_persists_after_flush(tmp_path):
    store, _ = make_store(tmp_path)
    cache = store.hash_cache()
    assert cache.get("k") is None
    cache.put("k", H1)
    assert cache.get("k") == H1
    assert not (store.root / "hash-cache.json").exists()  # not yet flushed
    cache.flush()
    assert store.hash_cache().get("k") == H1


def test_hash_cache_flush_writes_once(tmp_path, monkeypatch):
    store, _ = make_store(tmp_path)
    writes = []
    orig = state._write_atomic
    monkeypatch.setattr(state, "_write_atomic",
                        lambda path, text, **kw: (writes.append(path),
                                                  orig(path, text, **kw)))
    cache = store.hash_cache()
    cache.put("a", H1)
    cache.put("b", H2)
    cache.flush()
    cache.flush()  # nothing new: no write
    assert len(writes) == 1


def test_hash_cache_merges_with_other_writers(tmp_path):
    store, _ = make_store(tmp_path)
    a, b = store.hash_cache(), store.hash_cache()
    a.get("x")  # both loaded before either writes
    b.get("x")
    a.put("ka", H1)
    a.flush()
    b.put("kb", H2)
    b.flush()
    fresh = store.hash_cache()
    assert fresh.get("ka") == H1 and fresh.get("kb") == H2


def test_hash_cache_corrupt_file_and_bad_values_are_ignored(tmp_path):
    store, _ = make_store(tmp_path)
    path = store.root / "hash-cache.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json")
    cache = store.hash_cache()
    assert cache.get("k") is None
    cache.put("k", H1)
    cache.flush()
    assert store.hash_cache().get("k") == H1
    path.write_text('["a list", 1]')
    assert store.hash_cache().get("k") is None
    path.write_text('{"k": 5, "j": "%s", "short": "abc", "upper": "%s"}'
                    % (H3, "A" * 64))
    c = store.hash_cache()
    assert c.get("k") is None and c.get("j") == H3
    assert c.get("short") is None and c.get("upper") is None


def test_hash_cache_write_failure_is_ignored(tmp_path, monkeypatch):
    store, _ = make_store(tmp_path)

    def down(*a, **k):
        raise OSError(64, "The specified network name is no longer available")
    monkeypatch.setattr(state, "_write_atomic", down)
    cache = store.hash_cache()
    cache.put("k", H1)
    cache.flush()  # no exception
    assert cache.get("k") == H1  # still known for this evaluation


def test_hash_cache_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "HASH_CACHE_MAX", 3)
    store, _ = make_store(tmp_path)
    cache = store.hash_cache()
    hs = [str(i) * 64 for i in range(5)]
    for i in range(5):
        cache.put(f"k{i}", hs[i])
    cache.flush()
    fresh = store.hash_cache()
    assert [fresh.get(f"k{i}") for i in range(5)] == [None, None] + hs[2:]



# ------------------------------------------------------------ history

def finished(store, job, started, outcome="succeeded", secs=10, steps=(("a", 4), ("b", 6))):
    rec = store.new_run(job, "scheduled", [n for n, _ in steps], 1, started)
    t = started
    for i, (n, d) in enumerate(steps):
        rec.steps[i] = StepResult(n, "ok", 0, t.isoformat(timespec="seconds"),
                                  (t + timedelta(seconds=d)).isoformat(timespec="seconds"))
        t += timedelta(seconds=d)
    rec.outcome = outcome
    rec.ended = started + timedelta(seconds=secs)
    store.save(rec)
    return rec


def test_history_appends_one_line_per_finished_run(tmp_path):
    store, _ = make_store(tmp_path)
    r1 = finished(store, "job", T0)
    store.append_history(r1)
    r2 = finished(store, "job", T0 + timedelta(days=1), outcome="failed", secs=3)
    store.append_history(r2)
    lines = store.history("job")
    assert [l["run_id"] for l in lines] == [r1.run_id, r2.run_id]
    assert lines[0] == {
        "run_id": r1.run_id, "trigger": "scheduled", "machine": "m1",
        "started": "2026-03-02T09:00:00", "ended": "2026-03-02T09:00:10",
        "seconds": 10, "outcome": "succeeded", "reason": "",
        "steps": [
            {"name": "a", "status": "ok", "exit_code": 0, "started": "2026-03-02T09:00:00",
             "ended": "2026-03-02T09:00:04", "seconds": 4},
            {"name": "b", "status": "ok", "exit_code": 0, "started": "2026-03-02T09:00:04",
             "ended": "2026-03-02T09:00:10", "seconds": 6},
        ]}
    assert lines[1]["outcome"] == "failed" and lines[1]["seconds"] == 3


def test_history_outlives_pruned_records(tmp_path):
    store, _ = make_store(tmp_path)
    for i in range(KEEP_RUNS + 5):
        store.append_history(finished(store, "job", T0 + timedelta(hours=i)))
    assert len(store.runs("job", T0)) == KEEP_RUNS
    assert len(store.history("job")) == KEEP_RUNS + 5


def test_history_starts_with_the_records_already_there(tmp_path):
    store, _ = make_store(tmp_path)
    old = [finished(store, "job", T0 + timedelta(hours=i)) for i in range(3)]
    running = store.new_run("job", "manual", ["a"], 1, T0 + timedelta(hours=5))
    new = finished(store, "job", T0 + timedelta(hours=6))
    store.append_history(new)  # first append: seeds from the finished records
    ids = [l["run_id"] for l in store.history("job")]
    assert ids == [r.run_id for r in old] + [new.run_id]
    assert running.run_id not in ids
    store.append_history(new)  # a second append never duplicates a run
    assert [l["run_id"] for l in store.history("job")] == ids


def test_history_skips_broken_lines(tmp_path):
    store, _ = make_store(tmp_path)
    store.append_history(finished(store, "job", T0))
    with open(store.history_path("job"), "a", encoding="utf-8") as f:
        f.write("{broken\n\n")
    store.append_history(finished(store, "job", T0 + timedelta(hours=1)))
    assert len(store.history("job")) == 2
    assert store.history("nope") == []


def test_written_round_trip_and_prune(tmp_path):
    from control_center.delivery import Written
    store, _ = make_store(tmp_path)
    assert store.read_written("job", "nope") is None
    w = Written([{"path": "D:/x/a.csv", "size": 3, "mtime": "2026-03-02T09:00:00"}],
                "cap")
    ids = []
    for i in range(KEEP_RUNS + 2):
        rec = store.new_run("job", "auto", [], 1, T0 + timedelta(minutes=i))
        rec.outcome = "succeeded"
        store.write_written("job", rec.run_id, w)
        store.save(rec)
        ids.append(rec.run_id)
    assert store.read_written("job", ids[-1]) == w
    assert store.read_written("job", ids[0]) is None
    assert not store._written_path("job", ids[0]).exists()


def test_written_keeps_unreachable_folders_and_legacy_is_empty(tmp_path):
    import json
    from control_center.delivery import Written
    store, _ = make_store(tmp_path)
    w = Written([], "unreachable: Q:/Team", ["Q:/Team"])
    store.write_written("job", "r1", w)
    assert store.read_written("job", "r1") == w
    path = store._written_path("job", "r1")
    data = json.loads(path.read_text())
    del data["unreachable"]  # a list written before the field existed
    path.write_text(json.dumps(data))
    assert store.read_written("job", "r1").unreachable == []
