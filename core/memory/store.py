"""SQLite storage for everything PATCH remembers.

    exchanges   every user/PATCH pair, forever; searchable with FTS5
    facts       durable statements about the user
    summaries   the running summary, one row per compaction
    reminders   timers, reminders and alarms
    meta        two pointers into exchanges (see below)

Two pointers describe where the conversation stands:

    prompt_from        first exchange still in the prompt word for word
    distilled_through  last exchange already folded into summary and facts

Normally distilled_through + 1 == prompt_from. They differ only if history
had to leave the prompt before there was idle time to summarise it; the
exchanges in between are then waiting for the distiller, not lost.

Used from the event loop thread only. Every call is a few rows.
"""
from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS exchanges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_text TEXT NOT NULL,
    reply TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS facts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject TEXT NOT NULL,
    predicate TEXT NOT NULL,
    value TEXT NOT NULL,
    mentions INTEGER NOT NULL DEFAULT 1,
    pinned INTEGER NOT NULL DEFAULT 0,
    retired_at TEXT,
    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    UNIQUE(subject, predicate, value)
);

CREATE TABLE IF NOT EXISTS summaries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL,
    through_id INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    due_at REAL NOT NULL,
    length INTEGER NOT NULL DEFAULT 0,
    spoken INTEGER NOT NULL DEFAULT 0,
    done_at TEXT
);

CREATE VIRTUAL TABLE IF NOT EXISTS exchanges_fts USING fts5(
    user_text, reply, content='exchanges', content_rowid='id',
    tokenize='porter unicode61'
);
CREATE TRIGGER IF NOT EXISTS exchanges_ai AFTER INSERT ON exchanges BEGIN
    INSERT INTO exchanges_fts(rowid, user_text, reply)
    VALUES (new.id, new.user_text, new.reply);
END;
CREATE TRIGGER IF NOT EXISTS exchanges_ad AFTER DELETE ON exchanges BEGIN
    INSERT INTO exchanges_fts(exchanges_fts, rowid, user_text, reply)
    VALUES ('delete', old.id, old.user_text, old.reply);
END;
"""

_WORD = re.compile(r"\w+")
# Words that carry no meaning for search. The second group is the wording of
# memory questions themselves ("what did I say about X"): matching on it
# would rank old memory questions above the thing being asked about.
_STOPWORDS = set("""
a an and are as at be but by did do does for from had has have how i in is it
its me my of on or so that the this to was we were what when where which who
why will with you your about can could would should just really
remember recall said say told tell talk talked mention mentioned last time
earlier previously yesterday ago know again once name called
""".split())


# Things one can have several of: a second sister does not replace the first.
_MANY = re.compile(
    r"\b(likes?|loves?|hates?|dislikes?|enjoys?|hobby|hobbies|interests?|"
    r"sisters?|brothers?|siblings?|friends?|sons?|daughters?|child|children|"
    r"kids?|cousins?|aunts?|uncles?|colleagues?|flatmates?|neighbou?rs?|"
    r"pets?|dogs?|cats?|allerg\w*|plans?|goals?|visited|speaks|plays|owns|"
    r"has)\b")


def fts_query(text: str) -> str:
    """OR of the meaningful words. Quoting keeps user text from being parsed
    as FTS syntax."""
    seen = dict.fromkeys(w for w in _WORD.findall(text.lower())
                         if w not in _STOPWORDS and len(w) > 1)
    return " OR ".join(f'"{w}"' for w in seen)


@dataclass(frozen=True)
class Exchange:
    id: int
    user_text: str
    reply: str
    created_at: str = ""


@dataclass(frozen=True)
class Fact:
    id: int
    subject: str
    predicate: str
    value: str
    pinned: bool = False

    def line(self) -> str:
        """As it reads in the prompt. Facts about the user drop the subject:
        the list's heading already says who it is about."""
        head = "" if self.subject == "user" else f"{self.subject} "
        return f"{head}{self.predicate}: {self.value}".replace("_", " ")


@dataclass(frozen=True)
class Reminder:
    id: int
    kind: str       # timer, reminder, alarm
    text: str       # "to call my mum"; for a timer, what it is for
    due_at: float   # Unix time
    length: int = 0  # of a timer, in seconds
    spoken: int = 0  # how often it was said already


class Store:
    def __init__(self, path: Path | str = ":memory:"):
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=30)
        self.db.row_factory = sqlite3.Row
        # WAL plus NORMAL: a turn's commit does not wait for the disk, so a
        # sleeping HDD cannot stall it.
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        self._set("schema_version", SCHEMA_VERSION)
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    # --- pointers ---------------------------------------------------------

    def _get(self, key: str, default: int) -> int:
        row = self.db.execute("SELECT value FROM meta WHERE key=?",
                              (key,)).fetchone()
        return int(row["value"]) if row else default

    def _set(self, key: str, value: int) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)",
                        (key, str(value)))

    @property
    def prompt_from(self) -> int:
        return self._get("prompt_from", 1)

    @property
    def distilled_through(self) -> int:
        return self._get("distilled_through", 0)

    def set_prompt_from(self, exchange_id: int) -> None:
        with self.db:
            self._set("prompt_from", exchange_id)

    # --- exchanges --------------------------------------------------------

    def add_exchange(self, user_text: str, reply: str) -> int:
        with self.db:
            return self.db.execute(
                "INSERT INTO exchanges(user_text, reply) VALUES (?, ?)",
                (user_text, reply)).lastrowid

    def exchanges(self, first: int, last: int | None = None) -> list[Exchange]:
        rows = self.db.execute(
            "SELECT * FROM exchanges WHERE id >= ? AND (? IS NULL OR id <= ?)"
            " ORDER BY id", (first, last, last))
        return [Exchange(r["id"], r["user_text"], r["reply"], r["created_at"])
                for r in rows]

    def search(self, text: str, limit: int = 2) -> list[Exchange]:
        """Best matches among exchanges that are no longer in the prompt."""
        q = fts_query(text)
        if not q:
            return []
        rows = self.db.execute(
            "SELECT e.* FROM exchanges_fts JOIN exchanges e"
            " ON e.id = exchanges_fts.rowid"
            " WHERE exchanges_fts MATCH ? AND e.id < ?"
            " ORDER BY bm25(exchanges_fts) LIMIT ?",
            (q, self.prompt_from, limit))
        return [Exchange(r["id"], r["user_text"], r["reply"], r["created_at"])
                for r in rows]

    # --- facts ------------------------------------------------------------

    def facts(self, limit: int | None = None) -> list[Fact]:
        """Active facts. With a limit, the pinned, most mentioned and most
        recent win. Always returned in id order, so that the same set gives
        the same prompt text."""
        rows = self.db.execute(
            "SELECT * FROM (SELECT * FROM facts WHERE retired_at IS NULL"
            " ORDER BY pinned DESC, mentions DESC, updated_at DESC, id DESC"
            " LIMIT ?) ORDER BY id", (-1 if limit is None else limit,))
        return [Fact(r["id"], r["subject"], r["predicate"], r["value"],
                     bool(r["pinned"])) for r in rows]

    def _add_fact(self, subject, predicate, value, pinned=False) -> None:
        self.db.execute(
            "INSERT INTO facts(subject, predicate, value, pinned)"
            " VALUES (?, ?, ?, ?)"
            " ON CONFLICT(subject, predicate, value) DO UPDATE SET"
            " mentions = mentions + 1, retired_at = NULL,"
            " pinned = MAX(pinned, excluded.pinned),"
            " updated_at = datetime('now', 'localtime')",
            (subject, predicate, value, int(pinned)))

    def pin_fact(self, subject: str, predicate: str, value: str) -> None:
        with self.db:
            self._add_fact(subject, predicate, value, pinned=True)

    def delete_fact(self, fact_id: int) -> bool:
        """Really delete it. This is the user's own "forget that"."""
        with self.db:
            return self.db.execute("DELETE FROM facts WHERE id=?",
                                   (fact_id,)).rowcount > 0

    # --- reminders --------------------------------------------------------

    def add_reminder(self, kind: str, text: str, due_at: float,
                     length: int = 0) -> int:
        with self.db:
            return self.db.execute(
                "INSERT INTO reminders(kind, text, due_at, length)"
                " VALUES (?, ?, ?, ?)", (kind, text, due_at, length)).lastrowid

    def reminders(self) -> list[Reminder]:
        """The open ones, soonest first."""
        return [Reminder(r["id"], r["kind"], r["text"], r["due_at"],
                         r["length"], r["spoken"])
                for r in self.db.execute(
                    "SELECT * FROM reminders WHERE done_at IS NULL"
                    " ORDER BY due_at, id")]

    def reminder_spoken(self, reminder_id: int) -> None:
        with self.db:
            self.db.execute("UPDATE reminders SET spoken = spoken + 1"
                            " WHERE id = ?", (reminder_id,))

    def finish_reminder(self, reminder_id: int) -> None:
        with self.db:
            self.db.execute(
                "UPDATE reminders SET done_at = datetime('now', 'localtime')"
                " WHERE id = ?", (reminder_id,))

    # --- summary and compaction --------------------------------------------

    def summary(self) -> str:
        row = self.db.execute(
            "SELECT text FROM summaries ORDER BY id DESC LIMIT 1").fetchone()
        return row["text"] if row else ""

    def save_distillation(self, through: int, summary: str,
                          new: list[tuple[str, str, str]]) -> None:
        """Everything one distillation learned, in one transaction, together
        with the pointer moves. A crash leaves either all of it or none."""
        with self.db:
            if summary:
                self.db.execute(
                    "INSERT INTO summaries(text, through_id) VALUES (?, ?)",
                    (summary, through))
            newest = self.db.execute(
                "SELECT coalesce(max(id), 0) FROM facts").fetchone()[0]
            for subject, predicate, value in new:
                if not _MANY.search(predicate):
                    # "lives in: Basel" replaces "lives in: Bern". Hidden, not
                    # deleted, since a small model made this call; pinned
                    # facts are not its to replace. Facts from this same run
                    # (id > newest) do not replace each other.
                    self.db.execute(
                        "UPDATE facts SET retired_at ="
                        " datetime('now','localtime') WHERE subject = ?"
                        " AND predicate = ? AND value <> ? AND pinned = 0"
                        " AND id <= ?", (subject, predicate, value, newest))
                self._add_fact(subject, predicate, value)
            self._set("distilled_through", through)
            self._set("prompt_from", max(self.prompt_from, through + 1))

    # --- backup -----------------------------------------------------------

    def backup(self, dest: Path) -> None:
        """A consistent copy, safe while in use. Written under a temporary
        name first, so a half-finished backup never looks like a good one."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".part")
        tmp.unlink(missing_ok=True)
        with closing(sqlite3.connect(tmp)) as out:
            self.db.backup(out)
        tmp.replace(dest)
