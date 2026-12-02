"""Watched folders, a record of what a run wrote into them, and delivery.

A run's outputs are found by looking, after the run, at which files in the
watched folders changed since it started. The walk is bounded (depth, time,
number of entries) and never lists the app's own state folder.

Delivery puts those files where the team reads them: by a setting the
script honours (planned before the steps run) or by copy (after the run).
Nothing in a target is ever deleted; a copy goes to a temporary name in the
target folder and replaces only the file of the same name.
"""
from __future__ import annotations

import os
import re
import time
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Callable, Mapping

from control_center.config import (
    HOW_RE, Config, Job, OutputRule, is_absolute_text,
)
from control_center.outputs import (
    DATE_MARK, generalize, match, rule_key, target_folder, with_option,
)
from control_center.platform import Platform
from control_center.script_scan import ScanResult, Setting
from control_center.state import HEARTBEAT_EVERY, RunRecord, StateStore

_SEP = re.compile(r"[\\/]")


def _key(path: Path) -> str:
    return str(path).replace("\\", "/").lower()


def _check_folder(target: str) -> Path | None:
    """The folder a post-check target lives in: the part before the first
    wildcard; when that part does not end in a separator, its parent."""
    cut = [i for i in (target.find("*"), target.find("?")) if i >= 0]
    head = target[:min(cut)] if cut else target
    if not head:
        return None
    if not _SEP.match(head[-1]):
        parts = re.split(r"[\\/]", head)
        head = head[:len(head) - len(parts[-1])]
    head = head.rstrip("\\/") or head[:1]
    return Path(head) if head else None


def watched_folders(job: Job, scan: ScanResult,
                    targets: Mapping[int, Path] | None = None,
                    ) -> list[tuple[Path, str]]:
    """Folders to look in after a run, with why each is watched; the first
    origin of a folder wins (compared case-insensitively). A setting rule's
    folder is watched, and the target `targets` names for it (this run's,
    from the plan); a copy rule's target never: it only grows with each
    delivery and holds nothing the run wrote."""
    found: list[tuple[Path, str]] = []
    seen: set[str] = set()

    def add(path: Path | None, origin: str) -> None:
        if path is None or not str(path):
            return
        k = _key(path)
        if k not in seen:
            seen.add(k)
            found.append((path, origin))

    add(job.cwd, "job folder")
    for step in job.steps:
        if step.cwd is not None:
            add(step.cwd, "step folder")
    for check in job.post:
        folder = _check_folder(check.target)
        if folder is not None and not folder.is_absolute():
            folder = Path(job.cwd) / folder  # as checks.py resolves targets
        add(folder, "post-check")
    for s in scan.settings:
        if s.folder_like and s.default and is_absolute_text(s.default):
            add(Path(s.default), "setting default")
    for p in scan.paths:
        add(Path(p.folder), f"written in {p.file}")
    for r, rule in enumerate(job.outputs):
        if rule.how == "copy":
            continue
        add(rule.setting_folder, "setting folder")
        if targets is not None:
            add(targets.get(r), "delivery target")
    for folder in job.watch:
        add(folder, "added")
    return found


@dataclass
class Written:
    entries: list[dict]  # {"path": str, "size": int, "mtime": str}
    # "time" | "cap" | "unreachable: <folder>, ..."; the error text when the
    # recording failed outright
    incomplete: str | None = None
    unreachable: list[str] = field(default_factory=list)  # folders, as text


def _is_dir(path: Path) -> bool:
    """A folder that cannot be looked at (share denied) counts as missing."""
    try:
        return path.is_dir()
    except OSError:
        return False


def _norm(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def _at_or_below(path: Path, root: Path) -> bool:
    p, r = _norm(path), _norm(root)
    return p == r or p.startswith(r.rstrip("\\/") + os.sep)


def record_written(folders: list[Path], since: datetime, skip: Path, *,
                   depth: int = 4, budget: float = 30.0, cap: int = 1000,
                   monotonic: Callable[[], float] = time.monotonic) -> Written:
    """Files in `folders` (and up to `depth` levels below) whose mtime is at
    or after `since`, compared in whole seconds. `skip` and everything below
    it is never listed. Stops early on `budget` seconds or `cap` entries;
    folders that cannot be read are named in `incomplete` and `unreachable`.
    A watched folder that does not exist while its parent does holds nothing
    the run wrote, so it is skipped silently."""
    start = monotonic()
    floor = since.replace(microsecond=0).timestamp()
    entries: dict[str, dict] = {}
    unreachable: list[str] = []
    stop: str | None = None

    # One root after the other, each breadth-first: the job's own folders
    # (listed first) are seen in full before the budget or cap runs out.
    roots = [f for f in folders if not _at_or_below(f, skip)]
    queue: deque[tuple[Path, int]] = deque()
    while (queue or roots) and stop is None:
        if not queue:
            queue.append((roots.pop(0), 0))
        folder, level = queue.popleft()
        if monotonic() - start > budget:
            stop = "time"
            break
        try:
            with os.scandir(folder) as it:
                children = list(it)
        except OSError as exc:
            if (level == 0 and isinstance(exc, FileNotFoundError)
                    and _is_dir(folder.parent) and folder.parent != folder):
                continue  # not there (yet): nothing written in it
            unreachable.append(str(folder))
            continue
        for child in children:
            if monotonic() - start > budget:
                stop = "time"
                break
            try:
                if child.is_dir(follow_symlinks=False):
                    sub = Path(child.path)
                    if level < depth and not _at_or_below(sub, skip):
                        queue.append((sub, level + 1))
                    continue
                if not child.is_file(follow_symlinks=False):
                    continue
                st = child.stat(follow_symlinks=False)
            except OSError:
                continue
            if st.st_mtime < floor:
                continue
            k = _norm(Path(child.path))
            if k in entries:
                continue
            if len(entries) >= cap:
                stop = "cap"
                break
            entries[k] = {
                "path": child.path, "size": st.st_size,
                "mtime": datetime.fromtimestamp(st.st_mtime).isoformat(
                    timespec="seconds")}
    out = sorted(entries.values(), key=lambda e: e["path"])
    if stop is None and unreachable:
        stop = "unreachable: " + ", ".join(unreachable)
    return Written(out, stop, unreachable)


# -- delivery ---------------------------------------------------------

CHUNK = 1024 * 1024
COPIED_INSTEAD = "setting had no effect - copied instead"


@dataclass
class SettingPlan:
    """What the setting rules change for one run, fixed before its steps."""
    env: dict[str, str] = field(default_factory=dict)
    cmds: dict[int, str] = field(default_factory=dict)  # step index -> cmd
    targets: dict[int, Path] = field(default_factory=dict)  # rule index
    missing: list[str] = field(default_factory=list)  # deliver_to not there


def plan_settings(job: Job, run_start: datetime) -> SettingPlan:
    """Point each setting rule's setting at its target for this run, and
    create the dated subfolder; `deliver_to` itself is never created."""
    plan = SettingPlan()
    for r, rule in enumerate(job.outputs):
        if rule.how == "copy":
            continue
        target = target_folder(rule, run_start, None)
        plan.targets[r] = target
        if rule.how.startswith("env:"):
            plan.env[rule.how[len("env:"):]] = str(target)
        else:
            m = HOW_RE.fullmatch(rule.how)
            step_name, flag = m.group(1), m.group(2)
            for i, step in enumerate(job.steps):
                if step.name == step_name:
                    plan.cmds[i] = with_option(plan.cmds.get(i, step.cmd),
                                               flag, str(target))
        if not _is_dir(rule.deliver_to):
            if str(rule.deliver_to) not in plan.missing:
                plan.missing.append(str(rule.deliver_to))
            continue
        if target != rule.deliver_to:
            try:
                target.mkdir(exist_ok=True)
            except OSError as exc:
                plan.missing.append(f"{target} (could not create: {exc})")
    return plan


def copy_into(src: Path, folder: Path, relative: Path,
              beat: Callable[[], None]) -> None:
    """Copy `src` to `folder / relative` through a temporary file next to
    the target, so a reader never sees half a file; `beat` is called after
    each chunk. On any error the temporary file is removed and the error
    raised; the old target file is then unchanged."""
    dest = folder / relative
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / f".{dest.name}.cc-tmp"
    created = False
    try:
        with open(src, "rb") as fin:
            with open(tmp, "wb") as fout:
                created = True
                while True:
                    chunk = fin.read(CHUNK)
                    if not chunk:
                        break
                    fout.write(chunk)
                    beat()
        os.replace(tmp, dest)
    except BaseException:
        if created:
            try:
                tmp.unlink()
            except OSError:
                pass
        raise


@dataclass
class Delivery:
    # {"rule", "status", "target", "files", "reason", "key"}: "rule" is the
    # rule's number at the time (for display), "key" its rule_key()
    items: list[dict]
    missing_required: list[str]  # sources of required rules with nothing


def _parts(path) -> list[str]:
    return [p for p in str(path).replace("\\", "/").split("/") if p]


def _below(path, folder: Path) -> list[str] | None:
    """The parts of `path` below `folder` (case-insensitive, / equals \\),
    or None when it is not below it."""
    p, f = _parts(path), _parts(folder)
    if len(p) <= len(f):
        return None
    if [x.casefold() for x in p[:len(f)]] != [x.casefold() for x in f]:
        return None
    return p[len(f):]


def _item(r: int, status: str, target: Path, files: int = 0,
          reason: str = "") -> dict:
    return {"rule": r, "status": status, "target": str(target),
            "files": files, "reason": reason}


def _folder_missing(r: int, rule: OutputRule) -> dict:
    return _item(r, "failed", rule.deliver_to,
                 reason=f"delivery folder missing: {rule.deliver_to}")


def _copy_all(r: int, files: list[tuple[Path, Path, Path]],
              beat: Callable[[], None], status: str, reason: str = "") -> dict:
    """Copy (source, folder, relative) triples. One failed copy fails the
    item, which names the first failure; the other files are still copied
    and the ones copied stay."""
    copied = 0
    failure = ""
    for src, folder, rel in files:
        try:
            copy_into(src, folder, rel, beat)
            copied += 1
        except Exception as exc:
            if not failure and not os.path.exists(src):
                failure = f"source file no longer exists: {src}"
            failure = failure or f"could not write {folder / rel}: {exc}"
    if failure:
        return _item(r, "failed", files[0][1], copied, failure)
    return _item(r, status, files[0][1], copied, reason)


def _deliver_copy(r: int, rule: OutputRule, written: Written,
                  run_start: datetime, beat: Callable[[], None]) -> dict:
    files = []
    for e in written.entries:
        m = match(rule, e["path"])
        if m is not None:
            files.append((Path(e["path"]),
                          target_folder(rule, run_start, m.when),
                          Path(*m.relative.split("/"))))
    if not files:
        return _item(r, "not_produced", rule.deliver_to)
    if not _is_dir(rule.deliver_to):
        return _folder_missing(r, rule)
    return _copy_all(r, files, beat, "delivered")


def _deliver_setting(r: int, rule: OutputRule, written: Written,
                     target: Path, beat: Callable[[], None]) -> dict:
    """When one folder holds the other, a file belongs to the deeper one:
    a file in a setting folder below the target was not redirected."""
    setting = rule.setting_folder
    setting_deeper = (setting is not None
                      and len(_parts(setting)) > len(_parts(target)))
    there, files = [], []
    for e in written.entries:
        in_target = _below(e["path"], target) is not None
        rest = _below(e["path"], setting) if setting is not None else None
        if rest and (setting_deeper or not in_target):
            files.append((Path(e["path"]), target, Path(*rest)))
        elif in_target:
            there.append(e)
    if there:
        return _item(r, "delivered", target, len(there))
    if not files:
        return _item(r, "not_produced", target)
    if not _is_dir(rule.deliver_to):
        return _folder_missing(r, rule)
    return _copy_all(r, files, beat, "copied_instead", COPIED_INSTEAD)


def _overlaps(a, b) -> bool:
    """One folder at or below the other (case-insensitive, / equals \\)."""
    pa = [x.casefold() for x in _parts(a)]
    pb = [x.casefold() for x in _parts(b)]
    n = min(len(pa), len(pb))
    return pa[:n] == pb[:n]


def _rule_folders(rule: OutputRule, target: Path | None) -> list[str]:
    """The folders a rule's files are written in: for a copy rule the part
    of the source before its first date marker (a file rule's own folder);
    for a setting rule the setting folder and the target."""
    if rule.how != "copy":
        return [str(f) for f in (rule.setting_folder, target) if f is not None]
    text = rule.source.replace("\\", "/")
    if DATE_MARK in text:
        return [text[:text.index(DATE_MARK)].rsplit("/", 1)[0]]
    if rule.kind == "file":
        return [text.rsplit("/", 1)[0]]
    return [text]


def _blind_spot(rule: OutputRule, target: Path | None,
                written: Written) -> str | None:
    """Why the run's list cannot tell whether the rule's files were written,
    or None when it can."""
    inc = written.incomplete
    if inc is None:
        return None
    if not inc.startswith("unreachable: "):
        return inc  # time, cap, or the recording failed
    own = _rule_folders(rule, target)
    hit = [u for u in written.unreachable
           if any(_overlaps(u, f) for f in own)]
    return "unreachable: " + ", ".join(hit) if hit else None


def deliver(job: Job, written: Written, run_start: datetime,
            plan: SettingPlan, beat: Callable[[], None]) -> Delivery:
    """Deliver the files this run wrote, one item per output rule. A problem
    becomes a `failed` item, never an exception."""
    items: list[dict] = []
    missing: list[str] = []
    for r, rule in enumerate(job.outputs):
        target = None
        try:
            if rule.how == "copy":
                item = _deliver_copy(r, rule, written, run_start, beat)
            else:
                target = plan.targets.get(r) or target_folder(
                    rule, run_start, None)
                item = _deliver_setting(r, rule, written, target, beat)
        except Exception as exc:
            item = _item(r, "failed", rule.deliver_to,
                         reason=f"{type(exc).__name__}: {exc}")
        blind = (_blind_spot(rule, target, written)
                 if item["status"] == "not_produced" else None)
        if blind:
            # Not seen is not proof of not written: never fail the run.
            item = _item(r, "failed", rule.deliver_to, reason=(
                f"could not record what the run wrote ({blind})"))
        item["key"] = rule_key(rule)
        items.append(item)
        if item["status"] == "not_produced" and rule.required:
            missing.append(rule.source)
    return Delivery(items, missing)


def item_rules(job: Job, items: list[dict]) -> list[tuple[int, dict]]:
    """(index of the job's current rule, item) for each delivery item whose
    key names a current rule. Items of removed or changed rules, and items
    written before items had a key, belong to no rule."""
    index: dict[str, int] = {}
    for r, rule in enumerate(job.outputs):
        index.setdefault(rule_key(rule), r)
    return [(index[d["key"]], d) for d in items
            if isinstance(d.get("key"), str) and d["key"] in index]


def failed_rules(job: Job, items: list[dict]) -> list[int]:
    """The current rules whose item failed, each once, in rule order."""
    return sorted({r for r, d in item_rules(job, items)
                   if d.get("status") == "failed"})


def _contains(folder, path) -> bool:
    """`path` is `folder` itself or below it (case-insensitive)."""
    return _below(path, folder) is not None or (
        [x.casefold() for x in _parts(path)]
        == [x.casefold() for x in _parts(folder)])


_SEGMENT = re.compile(r"[^\\/]+")


def _folder_text(text: str, upto: int, segs: list[re.Match]) -> str:
    """`text` up to and including segment `upto` (the root kept)."""
    out = text[:segs[upto].end()]
    return out + "\\" if re.fullmatch(r"[A-Za-z]:", out) else out


def propose_setting_folder(written: Written, source: str, kind: str,
                           found_in: Path | None) -> Path:
    """Where a setting most likely points, from the output's own folder:
    start at the folder of the file (a folder output: the folder itself),
    go up while the folder is a date (2027_02, 2027), then one level more
    only when a date folder was climbed and the run also wrote an entry of
    the same shape in a sibling (same number of segments below the parent,
    a different first segment, a date wherever the source has one): one
    setting, a subfolder per report. Never above the watched folder
    `found_in`."""
    segs = list(_SEGMENT.finditer(source))
    at = len(segs) - (2 if kind == "file" else 1)
    start = at
    while at > 0 and generalize(segs[at].group(0)) == DATE_MARK:
        at -= 1
    if at > 0 and at < start:
        name = segs[at].group(0).casefold()
        parent = Path(_folder_text(source, at - 1, segs))
        mine = _below(source, parent) or []
        dates = [generalize(x) == DATE_MARK for x in mine]
        for e in written.entries:
            rest = _below(e["path"], parent)
            if (rest and len(rest) == len(mine)
                    and rest[0].casefold() != name
                    and all(not d or generalize(x) == DATE_MARK
                            for d, x in zip(dates, rest))):
                at -= 1
                break
    if at < 0:
        return Path(source)
    folder = Path(_folder_text(source, at, segs))
    if (found_in is not None and _contains(folder, found_in)
            and len(_parts(folder)) < len(_parts(found_in))):
        return found_in
    return folder


def setting_value(job: Job, s: Setting) -> str | None:
    """Where a scanned setting points today: the job's var for an env
    setting, else the script's default. A relative value is read where the
    script runs: the setting's step folder, else the job folder."""
    value = s.default
    if s.how.startswith("env:") and job.vars.get(s.name):
        value = job.vars[s.name]
    if not value:
        return None
    if is_absolute_text(value):
        return value
    step = job.steps[s.step] if 0 <= s.step < len(job.steps) else None
    base = step.cwd if step is not None and step.cwd is not None else job.cwd
    return os.path.normpath(os.path.join(str(base), value))


def later_step_reads(job: Job, scan: ScanResult, setting_step: int,
                     folder: Path) -> bool:
    """Does a step after `setting_step` name a path at or below `folder`?"""
    return any(p.step > setting_step and _contains(folder, p.folder)
               for p in scan.paths)


def redeliver(cfg: Config, job_id: str, run_id: str, store: StateStore,
              platform: Platform,
              now: Callable[[], datetime] = datetime.now) -> RunRecord | None:
    """Deliver again the outputs of a finished run whose item `failed`, from
    the files the run recorded; the run's outcome and the other items stay.
    Takes the job lock (and the group lock) like a run; None when busy."""
    job = cfg.job(job_id)
    pid = os.getpid()
    job_lock = store.acquire(job.id, pid, now())
    if job_lock is None:
        print(f"{job.id}: another run holds the job lock; not delivered")
        return None
    locks = [job_lock]
    try:
        if job.group:
            group_lock = store.acquire(f"group-{job.group}", pid, now())
            if group_lock is None:
                print(f"{job.id}: another run holds the group lock "
                      f"'{job.group}'; not delivered")
                return None
            locks.append(group_lock)
        rec = store.get(job_id, run_id, now())
        written = store.read_written(job_id, run_id)
        failed = failed_rules(job, rec.deliveries)
        if written is None or not failed:
            return rec
        sub = replace(job, outputs=tuple(job.outputs[r] for r in failed))
        last = time.monotonic()

        def beat() -> None:
            nonlocal last
            if time.monotonic() - last < HEARTBEAT_EVERY.total_seconds():
                return
            last = time.monotonic()
            try:
                for lock in locks:
                    lock.refresh(now())
            except OSError as exc:
                print(f"{job.id}: could not refresh lock, retrying: {exc}")

        new = deliver(sub, written, rec.started, plan_settings(sub, rec.started),
                      beat).items
        for item in new:
            item["rule"] = failed[item["rule"]]
        by_key = {item["key"]: item for item in new}
        rec.deliveries = [by_key.get(d.get("key"), d)
                          for d in rec.deliveries]
        store.save(rec)
    finally:
        for lock in reversed(locks):
            try:
                lock.release()
            except Exception as exc:
                print(f"{job.id}: could not release lock: {exc}")
    undelivered = [d["reason"] for d in new if d["status"] == "failed"]
    if undelivered:
        try:
            platform.notify(f"{job.name}: output not delivered",
                            "; ".join(undelivered))
        except Exception as exc:
            print(f"{job.id}: notification failed: {exc}")
    return rec
