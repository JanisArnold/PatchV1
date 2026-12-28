"""Understands spoken times: "in an hour and a half", "tomorrow at half past
nine", "on Friday evening".

Plain rules, no language model. A wrong reminder is worse than none, and rules
can be tested sentence by sentence; a 2B model cannot. What the rules do not
understand is asked back.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

_ONES = ("one two three four five six seven eight nine ten eleven twelve "
         "thirteen fourteen fifteen sixteen seventeen eighteen nineteen").split()
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60}
_NUMBERS = {w: i for i, w in enumerate(_ONES, 1)} | _TENS | {
    "a": 1, "an": 1, "a couple of": 2, "a few": 3}
_SECONDS = {"sec": 1, "min": 60, "hour": 3600, "hr": 3600, "day": 86400,
            "week": 604800}
_DAYS = "monday tuesday wednesday thursday friday saturday sunday".split()

_N = (r"(?:\d+(?:\.\d+)?|(?:twenty|thirty|forty|fifty)[- ](?:"
      + "|".join(_ONES[:9]) + r")|a couple of|a few|"
      + "|".join(sorted([*_ONES, *_TENS], key=len, reverse=True)) + r"|an?)")
_U = r"(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?)"
DURATION = (rf"(?:half an hour|(?:a |three )?quarters? of an hour|"
            rf"{_N} and a half {_U}|"
            rf"{_N}[\s-]+{_U}(?:(?:\s+and\s+|\s+)(?:a half|{_N}\s+{_U}))?)")
_PART = r"(?:morning|afternoon|evening|night)"
_H = rf"(?:\d{{1,2}}|{'|'.join(sorted(_ONES[:12], key=len, reverse=True))})"
_AMPM = r"(?:\s*(?:a\.?m\b\.?|p\.?m\b\.?))"

_RELATIVE = re.compile(rf"\b(?:in|after|for)\s+({DURATION})\b(?:\s+from now)?",
                       re.I)
_DAY = re.compile(
    rf"\b(?:(today|tonight|tomorrow)|(?:on |next |this )?({'|'.join(_DAYS)}))"
    rf"(?:\s+({_PART}))?\b", re.I)
_PART_ONLY = re.compile(rf"\b(?:this|in the|at)\s+({_PART})\b", re.I)
_CLOCK = re.compile(
    rf"\b(?:(?:at|by|for|around)\s+)?(?:"
    rf"(?P<named>noon|midday|midnight)|"
    rf"(?P<frac>half|(?:a )?quarter|{_N}(?: minutes)?)\s+(?P<dir>past|to)\s+"
    rf"(?P<fh>{_H})(?P<fap>{_AMPM})?|"
    rf"(?P<h>\d{{1,2}})[:.](?P<m>\d{{2}})(?P<ap>{_AMPM})?|"
    rf"(?P<h2>{_H})(?P<ap2>{_AMPM}|\s+o'?clock))"
    rf"(?!\s*{_U}\b)(?![\w:])", re.I)
# A bare number is only a time after "at" or "by".
_CLOCK_BARE = re.compile(
    rf"\b(?:at|by|around)\s+(?P<h2>{_H})(?:\s+(?P<m2>[0-5]\d|thirty|fifteen|"
    rf"forty[- ]five))?\b(?!\s*{_U}\b)(?![:.]\d)", re.I)


def _number(s: str) -> float:
    s = " ".join(s.lower().replace("-", " ").split())
    if s in _NUMBERS:
        return _NUMBERS[s]
    if " " in s:
        tens, ones = s.split()
        return _NUMBERS[tens] + _NUMBERS[ones]
    return float(s)


def seconds(text: str) -> int | None:
    """The first duration in the text, in seconds."""
    m = re.search(rf"\b{DURATION}\b", text, re.I)
    if not m:
        return None
    s = m.group().lower()
    if "half an hour" in s:
        return 1800
    if "quarter" in s:
        return 2700 if s.startswith("three") else 900
    unit = 0.0
    total = 0.0
    if half := re.match(rf"({_N}) and a half ({_U})", s):
        return int((_number(half[1]) + 0.5) * _unit(half[2]))
    for n, u in re.findall(rf"({_N})[\s-]+({_U})", s):
        unit = _unit(u)
        total += _number(n) * unit
    if s.endswith("a half"):
        total += unit / 2
    return int(total)


def _unit(word: str) -> int:
    return next(v for k, v in _SECONDS.items() if word.startswith(k))


def find(text: str, now: datetime, morning: bool = False
         ) -> tuple[datetime | None, str]:
    """The time a sentence names, and the sentence without it. `morning`
    settles "at seven" for alarms. The time is None if there is none, or if
    it has already passed."""
    if m := _RELATIVE.search(text):
        due = now + timedelta(seconds=seconds(m[1]))
        return due, _cut(text, m)

    day = part = None
    if m := _DAY.search(text):
        day, part = (m[1] or m[2]).lower(), (m[3] or "").lower() or None
        text = _cut(text, m)
    if part is None and (m := _PART_ONLY.search(text)):
        part, text = m[1].lower(), _cut(text, m)
    if day == "tonight":
        day, part = "today", "night"
    clock = _CLOCK.search(text) or _CLOCK_BARE.search(text)
    if clock:
        text = _cut(text, clock)
    if not (day or part or clock):
        return None, text

    date = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if day == "tomorrow":
        date += timedelta(days=1)
    elif day in _DAYS:
        date += timedelta(days=(_DAYS.index(day) - now.weekday()) % 7)

    if clock is None:
        hour = {"morning": 9, "afternoon": 15, "evening": 19, "night": 20,
                None: 9}[part]
        if day == "today" and part is None:
            return None, text  # "today" alone says nothing about when
        options = [date.replace(hour=hour)]
    else:
        hour, minute, fixed = _read_clock(clock, part)
        if hour > 23 or minute > 59:
            return None, text
        if hour == 24 or (fixed and hour == 0 and day in (None, "today")):
            options = [date + timedelta(days=1)]
        elif fixed:
            options = [date.replace(hour=hour, minute=minute)]
        elif morning:
            options = [date.replace(hour=hour % 12, minute=minute)]
        else:
            both = [date.replace(hour=hour % 12, minute=minute),
                    date.replace(hour=hour % 12 + 12, minute=minute)]
            # On another day, "at three" is the afternoon and "at nine" is
            # the morning. Today it is whichever comes next.
            options = ([both[0 if 7 <= hour <= 11 else 1]]
                       if date.date() > now.date() else both)
    for due in options:
        if due > now:
            return due, text
    if day in _DAYS:
        return options[0] + timedelta(days=7), text
    if day is None:
        due = options[0] + timedelta(days=1)
        if clock and not fixed and not morning and not 7 <= hour <= 11:
            due = options[-1] + timedelta(days=1)
        return due, text
    return None, text


def _read_clock(m: re.Match, part: str | None) -> tuple[int, int, bool]:
    """Hour, minute, and whether that is unambiguous."""
    g = m.groupdict()
    if g.get("named"):
        return (0 if g["named"].lower() == "midnight" else 12), 0, True
    ampm = g.get("fap") or g.get("ap") or g.get("ap2") or ""
    if g.get("frac"):
        f = g["frac"].lower()
        minute = (30 if f == "half" else 15 if "quarter" in f
                  else int(_number(f.replace(" minutes", ""))))
        hour = int(_number(g["fh"]))
        if g["dir"].lower() == "to":
            hour, minute = (hour - 1) or 12, 60 - minute
    else:
        hour = int(_number(g.get("h") or g["h2"]))
        minute = int(_number(g.get("m") or g.get("m2") or "0"))
    ampm = ampm.strip().lower()[:1]
    if ampm == "o":
        ampm = ""
    if not ampm and hour <= 12 and part:
        ampm = "a" if part == "morning" else "p"
    if ampm in ("a", "p") and hour <= 12:
        return hour % 12 + (12 if ampm == "p" else 0), minute, True
    return hour, minute, hour > 12 or hour == 0


def _cut(text: str, m: re.Match) -> str:
    return " ".join((text[:m.start()] + " " + text[m.end():]).split())


# --- saying times ------------------------------------------------------------

def say_duration(secs: float) -> str:
    secs = max(1, round(secs))
    if secs >= 86400:
        parts = [(secs // 86400, "day"), (secs % 86400 // 3600, "hour")]
    elif secs >= 3600:
        parts = [(secs // 3600, "hour"), (secs % 3600 // 60, "minute")]
    elif secs >= 60:
        # Nobody wants "nine minutes and fifty-eight seconds".
        parts = [(secs // 60, "minute"), (secs % 60 if secs < 300 else 0, "second")]
    else:
        parts = [(secs, "second")]
    return " and ".join(f"{n} {unit}{'s' if n != 1 else ''}"
                        for n, unit in parts if n)


def say_clock(t: datetime) -> str:
    if (t.hour, t.minute) == (12, 0):
        return "noon"
    if (t.hour, t.minute) == (0, 0):
        return "midnight"
    minute = f":{t.minute:02d}" if t.minute else ""
    return f"{t.hour % 12 or 12}{minute} {'AM' if t.hour < 12 else 'PM'}"


def say_time(t: datetime, now: datetime) -> str:
    days = (t.date() - now.date()).days
    if days == 0:
        return f"at {say_clock(t)}"
    if days == 1:
        return f"tomorrow at {say_clock(t)}"
    if days < 7:
        return f"on {t:%A} at {say_clock(t)}"
    return f"on {t:%A}, {t:%B} {t.day}, at {say_clock(t)}"
