"""Pure logic for output rules: date parts, matching, targets, option splicing."""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from control_center.config import OutputRule

DATE_MARK = "<date>"

PRESETS: dict[str, str] = {
    "Year_Month": "{YYYY}_{MM}",
    "Date": "{YYYY}-{MM}-{DD}",
    "Date and time": "{YYYY}-{MM}-{DD}_{hhmm}",
    "Year": "{YYYY}",
}

# One date part, bounded by non-digits; a bare year only as a whole segment.
_DATE_PART = (
    r"(?<!\d)(?:(?P<ymd>\d{4}[_-]\d{2}[_-]\d{2})|(?P<ymd8>\d{8})"
    r"|(?P<ym>\d{4}[_-]\d{2})|(?P<ym6>\d{6}))(?!\d)"
    r"|(?<![^\\/])(?P<y>\d{4})(?![^\\/])"
)
_DATE_RE = re.compile(_DATE_PART)


def _parse_parts(digits: str) -> date | None:
    """Digits of a date part (4, 6 or 8) -> date, or None when out of range."""
    year = int(digits[:4])
    month = int(digits[4:6]) if len(digits) >= 6 else 1
    day = int(digits[6:8]) if len(digits) == 8 else 1
    if not 1990 <= year <= 2099 or not 1 <= month <= 12 or not 1 <= day <= 31:
        return None
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def generalize(path: str) -> str:
    """Replace each date part in a path with the <date> marker."""
    def repl(m: re.Match) -> str:
        return DATE_MARK if _parse_parts(_digits(m.group(0))) else m.group(0)
    return _DATE_RE.sub(repl, path)


def date_width(source: str) -> str | None:
    """The widest date part in a source: "day", "month" or "year"; None
    when it holds none. Parts already written as the marker count as month."""
    found = []
    for m in _DATE_RE.finditer(source):
        if _parse_parts(_digits(m.group(0))) is None:
            continue
        found.append("day" if m.group("ymd") or m.group("ymd8")
                     else "year" if m.group("y") else "month")
    if not found and DATE_MARK in source:
        return "month"
    for w in ("day", "month", "year"):
        if w in found:
            return w
    return None


@dataclass(frozen=True)
class Match:
    relative: str  # "/"-separated: a file rule's name, or the path below the folder
    when: date | None


def _norm(text: str) -> str:
    return text.replace("\\", "/").rstrip("/")


def _source_regex(source: str) -> str:
    parts = [re.escape(p) for p in _norm(source).split(DATE_MARK)]
    out = parts[0]
    for i, part in enumerate(parts[1:]):
        out += (rf"(?<!\d)(?P<d{i}>\d{{4}}(?:[_-]?\d{{2}}(?:[_-]?\d{{2}})?)?)(?!\d)"
                + part)
    return out


def match(rule: OutputRule, path: Path | str) -> Match | None:
    """Does a written path belong to the rule? Case-insensitive, / equals \\."""
    text = _norm(str(path))
    pattern = _source_regex(rule.source)
    if rule.kind == "folder":
        pattern += r"/(?P<rest>.+)"
    m = re.fullmatch(pattern, text, re.IGNORECASE)
    if not m:
        return None
    when = None
    for i in range(len(m.re.groupindex) - (1 if rule.kind == "folder" else 0)):
        found = _parse_parts(_digits(m.group(f"d{i}")))
        if found is None:
            return None  # every date part must be a real date
        when = when or found
    if rule.kind == "folder":
        return Match(m.group("rest"), when)
    return Match(text.rsplit("/", 1)[-1], when)


def rule_key(rule: OutputRule) -> str:
    """A rule's identity across edits of the job: a delivery item names the
    rule it belongs to by this key, so a removed or moved rule never takes
    over another rule's status. The source is the one loaded (placeholders
    expanded, the date marker kept)."""
    return f"{rule.kind}|{rule.source}|{rule.how}|{rule.deliver_to}"


def shift_date(d: datetime, n: int, unit: str) -> datetime:
    """Shift by n days, months or years; month and year shifts clamp to month end."""
    if unit == "day":
        return d + timedelta(days=n)
    months = d.year * 12 + (d.month - 1) + (n * 12 if unit == "year" else n)
    year, month = divmod(months, 12)
    month += 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return d.replace(year=year, month=month, day=day)


def subfolder_name(pattern: str, when: datetime) -> str:
    return (pattern.replace("{YYYY}", f"{when.year:04d}")
            .replace("{MM}", f"{when.month:02d}")
            .replace("{DD}", f"{when.day:02d}")
            .replace("{hhmm}", f"{when.hour:02d}{when.minute:02d}"))


def target_folder(rule: OutputRule, run_start: datetime, source_date: date | None) -> Path:
    """Folder a delivered file goes into."""
    if rule.versions == "newest":
        return rule.deliver_to
    if rule.date == "source" and source_date is not None:
        when = datetime(source_date.year, source_date.month, source_date.day)
    else:
        when = shift_date(run_start, rule.shift, rule.shift_unit)
    return rule.deliver_to / subfolder_name(rule.subfolder, when)


def with_option(cmd: str, flag: str, value: str) -> str:
    """Set `flag "value"` in a command line: replace it when present, else
    append. Backslashes at the end of the value are doubled, so a drive root
    (X:\\) does not escape the closing quote on the Windows command line."""
    tail = value[len(value.rstrip("\\")):]
    new = f'{flag} "{value}{tail}"'
    pattern = re.compile(r'(?<!\S)' + re.escape(flag) + r'\s+(?:"[^"]*"|\S+)')
    if pattern.search(cmd):
        return pattern.sub(lambda _m: new, cmd, count=1)
    return f"{cmd} {new}"
