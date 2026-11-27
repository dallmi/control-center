from dataclasses import replace
from pathlib import Path

from control_center.config import Schedule, load_config
from control_center.platform import TaskSpec, TaskTrigger
from control_center.scheduler import (
    REMIND_TASK, desired_tasks, sync_schedules, task_python,
)
from tests.fakes import FakePlatform

ROOT = Path(__file__).resolve().parent.parent
PY = Path("D:/Tools/py/python.exe")
APP = Path("D:/Tools/control-center")


def _cfg():
    return load_config(ROOT / "jobs.example.toml",
                       env={"OneDriveCommercial": "O", "LOCALAPPDATA": "L"})


def test_desired_tasks():
    tasks = {t.name: t for t in desired_tasks(_cfg(), PY, APP)}
    assert set(tasks) == {"CC-cplan", "CC-geduld", "CC-brightcove",
                          "CC-remind"}
    cplan = tasks["CC-cplan"]
    assert cplan.triggers == tuple(
        TaskTrigger("weekdays", t) for t in ("07:30", "09:00", "11:00"))
    assert cplan.arguments == "-m control_center run cplan --trigger scheduled"
    assert cplan.workdir == str(APP)
    assert tasks["CC-brightcove"].triggers == (TaskTrigger("daily", "18:00"),)
    remind = tasks[REMIND_TASK]
    assert remind.arguments == "-m control_center remind"
    assert remind.triggers == (TaskTrigger("daily", "08:30"),)


def test_desired_tasks_weekdays_schedule():
    cfg = _cfg()
    job = cfg.jobs[0]
    job = replace(job, schedule=Schedule("weekdays", None, None,
                                         ("09:00", "14:00"),
                                         ("tue", "thu")))
    cfg = replace(cfg, jobs=(job,))
    spec = next(t for t in desired_tasks(cfg, PY, APP)
                if t.name == "CC-" + job.id)
    assert spec.triggers == tuple(
        TaskTrigger("weekly", t, ("Tuesday", "Thursday"))
        for t in ("09:00", "14:00"))


def test_sync_removes_only_cc_tasks():
    fake = FakePlatform()
    for n in ("CC-old", "CC-cplan", "Other"):
        fake.tasks[n] = TaskSpec(n, "e", "a", "w", ())
    res = sync_schedules(_cfg(), fake, PY, APP)
    assert res.removed == ["CC-old"]
    assert "Other" in fake.tasks and "CC-old" not in fake.tasks
    assert set(res.registered) == {"CC-cplan", "CC-geduld", "CC-brightcove",
                                   "CC-remind"}
    assert fake.tasks["CC-cplan"].triggers[0].time == "07:30"
    assert fake.deleted == ["CC-old"]


def test_task_python_prefers_pythonw(tmp_path):
    py = tmp_path / "python.exe"
    py.write_text("")
    assert task_python(py) == py
    (tmp_path / "pythonw.exe").write_text("")
    assert task_python(py) == tmp_path / "pythonw.exe"


def test_sync_matches_task_names_case_insensitively():
    fake = FakePlatform()
    fake.tasks["cc-cplan"] = TaskSpec("cc-cplan", "e", "a", "w", ())
    res = sync_schedules(_cfg(), fake, PY, APP)
    assert "cc-cplan" not in res.removed
    assert "cc-cplan" in fake.tasks


def test_sync_continues_after_a_failed_registration():
    fake = FakePlatform()
    fake.tasks["CC-old"] = TaskSpec("CC-old", "e", "a", "w", ())
    real = fake.register_task

    def flaky(spec):
        if spec.name == "CC-cplan":
            raise RuntimeError("registering task CC-cplan failed: denied")
        real(spec)
    fake.register_task = flaky
    try:
        sync_schedules(_cfg(), fake, PY, APP)
    except RuntimeError as e:
        assert "CC-cplan failed: denied" in str(e)
    else:
        raise AssertionError("expected RuntimeError")
    assert {"CC-geduld", "CC-brightcove", "CC-remind"} <= set(fake.tasks)
    assert fake.deleted == ["CC-old"]


def test_sync_deletes_nothing_while_ui_file_broken():
    fake = FakePlatform()
    fake.tasks["CC-page"] = TaskSpec("CC-page", "e", "a", "w", ())
    cfg = replace(_cfg(), ui_error="jobs.ui.toml: invalid TOML")
    res = sync_schedules(cfg, fake, PY, APP)
    assert res.removed == [] and fake.deleted == []
    assert "CC-page" in fake.tasks and "CC-cplan" in fake.tasks
