import importlib.util
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent / "tools" / "sleep_check.py"
spec = importlib.util.spec_from_file_location("sleep_check", TOOL)
sc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sc)

KP, KG = "Microsoft-Windows-Kernel-Power", "Microsoft-Windows-Kernel-General"
PT = "Microsoft-Windows-Power-Troubleshooter"


def ev(time, provider, id, data=None, message=""):
    return {"time": time, "provider": provider, "id": id,
            "data": data or {}, "message": message}


def jump(time, old, new):
    return ev(time, KG, 1, {"OldTime": old, "NewTime": new})


def base(**kw):
    data = {"events": [], "sessions": [], "errors": [],
            "power": {"sleep": ["0x00000000", "0xffffffff", "0x00000001",
                                "0x00000708", "0x00000384"],
                      "unattended": [], "hibernate": ["0x00000000",
                                                      "0x00000000"],
                      "states": ["", "The following sleep states are "
                                 "available on this system:",
                                 "    Standby (S3)", "",
                                 "The following sleep states are not "
                                 "available:", "    Hibernate"]},
            "machine": {"now": "2026-12-02T09:20:00", "model": "Vendor VM",
                        "boot": "2026-11-20T07:00:00",
                        "quser": [" USERNAME  SESSIONNAME  ID  STATE",
                                  ">someone   console      1   Active"]}}
    data.update(kw)
    return data


def test_the_tool_file_is_ascii():
    TOOL.read_bytes().decode("ascii")


def test_windows_sleep_gives_the_keep_awake_verdict():
    data = base(events=[
        ev("2026-11-26T18:04:00", KP, 42,
           message="Sleep Reason: System Idle"),
        ev("2026-11-27T01:15:00", PT, 1, message="Wake Source: Timer"),
        ev("2026-11-27T01:17:00", KP, 42, message="Sleep Reason: System Idle"),
    ])
    out = sc.render(data, 7)
    assert "VERDICT: Windows itself put the machine to sleep (2 times" in out
    assert "Thu 26.11. 18:04  SLEEP  Windows goes to sleep. Sleep Reason: " \
           "System Idle" in out
    assert "Fri 27.11. 01:15  WAKE   Wake Source: Timer" in out


def test_clock_jump_without_sleep_means_paused_from_outside():
    data = base(events=[
        jump("2026-11-27T08:44:05", "2026-11-26T17:31:00.0000000Z",
             "2026-11-27T07:44:00.5000000Z"),
        jump("2026-11-27T09:00:00", "2026-11-27T08:00:00Z",
             "2026-11-27T08:00:02Z"),  # ordinary time sync: left out
    ])
    out = sc.render(data, 7)
    assert "clock jumped +853 min (machine was paused)" in out
    assert out.count("JUMP") == 1
    assert "VERDICT: Windows never slept, but the clock jumped 1 times" in out


def test_nothing_found_asks_for_a_night_with_disconnect():
    out = sc.render(base(), 3)
    assert "(no sleep, wake, pause or session events found)" in out
    assert "VERDICT: no sleep and no pause in the last 3 days." in out


def test_timeline_merges_sessions_in_time_order():
    data = base(events=[ev("2026-11-26T18:04:00", KP, 42)],
                sessions=[{"time": "2026-11-26T17:31:00", "id": 24},
                          {"time": "2026-11-27T09:15:00", "id": 25}])
    kinds = [line.split()[3] for line in sc.timeline(data)]
    assert kinds == ["DISC", "SLEEP", "RECON"]


def test_power_lines_read_ac_and_battery_and_the_available_states():
    lines = sc.power_lines(base())
    assert lines[0] == ("Power (AC / battery): sleep after 30 min / 15 min, "
                        "unattended n/a, hibernate after never / never")
    assert lines[1] == ("Sleep states: The following sleep states are "
                        "available on this system: | Standby (S3)")


def test_long_timelines_keep_the_newest_lines_on_screen():
    events = [ev(f"2026-11-{d:02d}T18:00:00", KP, 42) for d in range(1, 29)]
    events += [ev(f"2026-11-{d:02d}T08:44:00", KP, 107) for d in range(2, 30)]
    out = sc.render(base(events=events), 30, limit=10)
    assert "... 46 older lines in sleep_check.txt" in out
    assert "Sun 29.11. 08:44  WAKE" in out
    assert "Sun 01.11." not in out
    full = sc.render(base(events=events), 30, limit=None)
    assert "Sun 01.11. 18:00  SLEEP" in full


def test_read_errors_are_shown():
    out = sc.render(base(errors=["session log: Access is denied"]), 7)
    assert "Could not read: session log: Access is denied" in out
