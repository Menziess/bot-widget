"""The conversation of one bot on disk: messages, a rolling summary and the facts that must survive it.

One sqlite file per bot. A restart opens the same file, so the conversation is still there; the
usage lines sit next to it, one JSON object per turn, because a log is easier to read with tail
and jq than a table is to query.
"""

import json
import os
import re
import sqlite3
import threading
import time
from functools import wraps

from harness.agent import context

SCHEMA = """
create table if not exists messages (
    id integer primary key autoincrement,
    role text not null,
    text text not null,
    ts real not null,
    calls text not null default '',
    call_id text not null default ''
);
create table if not exists tool_results (
    id integer primary key autoincrement,
    name text not null,
    shown text not null,
    full text not null,
    path text not null,
    ts real not null,
    consumed integer not null default 1
);
create table if not exists meta (key text primary key, value text not null);
"""


MAX_STORED_RESULT = 2_000_000  # characters of one tool answer kept in the session
TOOL_RESULTS_MAX_ROWS = 200  # rows kept in tool_results; the oldest go past this
TOOL_RESULTS_MAX_SHOWN = 1_000_000  # total characters of shown text kept in tool_results
TOOL_RESULTS_KEEP = 8  # newest rows prune never deletes: what the next request reads

# ModelError / HTTP refusals must never become conversation turns: a later build would
# send them back to the model, and a Qwen template stays broken after the first 500.
_ERROR_HEAD = re.compile(r"^HTTP [45]\d\d:\s")
_TEMPLATE_FAULT = "System message must be at the beginning"


def agent_dir(bot: str = "bot", env=None) -> str:
    """Where this bot's session.sqlite lives. HARNESS_AGENT_DIR wins; otherwise the shared default."""
    env = os.environ if env is None else env
    override = (env.get("HARNESS_AGENT_DIR") or "").strip()
    if override:
        return os.path.expanduser(override)
    return os.path.expanduser(f"~/.local/share/botwidget/harness/agent/{bot}")


def is_persisted_error(text: str) -> bool:
    """True for a model refusal that was written down as if it were a bot reply."""
    text = (text or "").strip()
    return bool(_ERROR_HEAD.match(text)) or _TEMPLATE_FAULT in text


def _locked(method):
    """One connection is shared by the loop and the tool thread; a statement and its fetch must not interleave."""
    @wraps(method)
    def run(self, *args, **kwargs):
        with self.lock:
            return method(self, *args, **kwargs)
    return run


class SessionStore:
    """One bot's file. Writes are small and immediate, so a crash loses at most the last line."""

    def __init__(self, folder: str):
        self.folder = folder
        self.lock = threading.RLock()
        os.makedirs(folder, exist_ok=True)
        self.path = os.path.join(folder, "session.sqlite")
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.executescript(SCHEMA)
        self._migrate()
        self.db.commit()
        self.sanitize()

    def _migrate(self) -> None:
        """A session written before tool calls were stored gains the two columns."""
        cols = {row[1] for row in self.db.execute("pragma table_info(messages)")}
        if "calls" not in cols:
            self.db.execute("alter table messages add column calls text not null default ''")
        if "call_id" not in cols:
            self.db.execute("alter table messages add column call_id text not null default ''")
        result_cols = {row[1] for row in self.db.execute("pragma table_info(tool_results)")}
        if "consumed" not in result_cols:
            self.db.execute("alter table tool_results add column consumed integer not null default 1")

    @_locked
    def add(self, role: str, text: str, calls: str = "", call_id: str = "") -> None:
        if role == "system" or is_persisted_error(text):
            return  # system belongs in meta; a 500 must not become the next turn's history
        self.db.execute("insert into messages (role, text, ts, calls, call_id) values (?, ?, ?, ?, ?)",
                        (role, text, time.time(), calls or "", call_id or ""))
        self.db.commit()

    @_locked
    def add_tool_result(self, name: str, shown: str, full: str, path: str = "", consumed: bool = True) -> None:
        """One tool's answer kept in the session: *shown* is what the next turn replays; *full* is what
        the store keeps for it — a stub with the spill path when the whole answer spilled to *path*.

        A new result starts consumed (still full): only a later step that
        completes without referencing it marks it unconsumed, and the next
        build then stubs it first."""
        self.db.execute("insert into tool_results (name, shown, full, path, ts, consumed) "
                        "values (?, ?, ?, ?, ?, ?)",
                        (name, shown, full[:MAX_STORED_RESULT], path, time.time(), int(bool(consumed))))
        self.db.commit()
        self._prune_tool_results()

    @_locked
    def _prune_tool_results(self) -> None:
        """Bound the table: past the row or shown-text cap, delete the oldest rows, but never
        the newest TOOL_RESULTS_KEEP, and remove a deleted row's spill file when no surviving
        row still points at it. Disk hygiene only; the read side is untouched."""
        rows = self.db.execute("select id, length(shown), path from tool_results order by id asc").fetchall()
        total = sum(size or 0 for _id, size, _path in rows)
        if len(rows) <= TOOL_RESULTS_MAX_ROWS and total <= TOOL_RESULTS_MAX_SHOWN:
            return
        deletable = rows[:-TOOL_RESULTS_KEEP] if len(rows) > TOOL_RESULTS_KEEP else []
        if not deletable:
            return
        needed = max(0, len(rows) - TOOL_RESULTS_MAX_ROWS)
        # Count how many oldest rows the shown-text cap alone requires.
        count = 0
        remaining = total
        for _id, size, _path in deletable:
            if remaining <= TOOL_RESULTS_MAX_SHOWN:
                break
            remaining -= size or 0
            count += 1
        needed = min(len(deletable), max(needed, count))
        victims = deletable[:needed]
        self.db.executemany("delete from tool_results where id = ?", [(row_id,) for row_id, _s, _p in victims])
        self.db.commit()
        for path in {p for _id, _s, p in victims if p}:
            if self.db.execute("select 1 from tool_results where path = ? limit 1", (path,)).fetchone():
                continue  # a surviving row still reads this spill file
            try:
                if os.path.isfile(path):
                    os.remove(path)
            except OSError:
                pass

    @_locked
    def mark_unconsumed(self, ids) -> None:
        """Mark tool results by id as not used by the step that followed them.

        The next build stubs unconsumed results before the RESULT_KEEP room
        is calculated, so an unused result stops eating the keep pool."""
        for row_id in ids:
            try:
                row_id = int(row_id)
            except (TypeError, ValueError):
                continue
            self.db.execute("update tool_results set consumed = 0 where id = ?", (row_id,))
        self.db.commit()

    @_locked
    def tool_results(self, limit: int | None = 8) -> list[dict]:
        """The newest tool results, oldest first. `full` is the complete answer; `limit` None takes
        every stored result. Each row carries its `id` and its `consumed` flag."""
        sql = "select id, name, shown, full, path, consumed from tool_results order by id desc"
        rows = self.db.execute(sql).fetchall() if limit is None else \
            self.db.execute(sql + " limit ?", (limit,)).fetchall()
        return [{"id": row_id, "name": n, "shown": sh, "full": fl, "path": pa, "consumed": bool(consumed)}
                for row_id, n, sh, fl, pa, consumed in rows[::-1]]

    @_locked
    def stub_old_results(self, keep: int, threshold: int | None = None, stub_older: bool = True) -> int:
        """Rewrite the *shown* of tool results older than the newest *keep* with the
        token-aware stub from `context._short_result`, so a later build sees the tool
        name, return type, original length and first sentence instead of a raw cut.
        Returns how many were rewritten. The complete answer stays in *full*, and
        the spill path stays as it is. A row already stubbed is left alone.

        Unconsumed results are stubbed first, whatever their age: a step that
        completed without referencing them has already had its chance, so they
        do not eat the *keep* room. Then the older-than-keep pass runs. With a
        *threshold*, that pass runs only when the consumed results' total
        characters exceed it: below it every result stays verbatim, and the
        flip stubs all older results in one pass instead of one per new result."""
        rows = self.db.execute(
            "select id, name, shown, path, consumed from tool_results order by id desc").fetchall()
        stubbed = 0
        for row_id, name, shown, path, consumed in rows:
            if consumed:
                continue
            if len(shown) <= context.RESULT_STUB:
                continue
            stub = context._short_result({"name": name, "shown": shown, "path": path})
            if stub != shown:
                self.db.execute("update tool_results set shown = ? where id = ?",
                                (stub, row_id))
                stubbed += 1
        if not stub_older:
            if stubbed:
                self.db.commit()
            return stubbed  # the cache is still warm: the older-than-keep pass stays verbatim
        rows = self.db.execute(
            "select id, name, shown, path from tool_results order by id desc limit -1 offset ?",
            (keep,)).fetchall()
        if threshold is not None:
            total = self.db.execute(
                "select sum(length(shown)) from tool_results where consumed").fetchone()[0] or 0
            if total <= threshold:
                if stubbed:
                    self.db.commit()
                return stubbed
        for row_id, name, shown, path in rows:
            if len(shown) <= context.RESULT_STUB:
                continue
            stub = context._short_result({"name": name, "shown": shown, "path": path})
            if stub != shown:
                self.db.execute("update tool_results set shown = ? where id = ?",
                                (stub, row_id))
                stubbed += 1
        if stubbed:
            self.db.commit()
        return stubbed

    @_locked
    def messages(self, limit: int | None = None) -> list[dict]:
        """The newest `limit` messages in order, straight from sqlite; every turn asks twice."""
        if limit:
            rows = self.db.execute("select role, text, calls, call_id from messages order by id desc limit ?",
                                   (limit,)).fetchall()[::-1]
        else:
            rows = self.db.execute("select role, text, calls, call_id from messages order by id").fetchall()
        return [{"role": role, "text": text, "calls": calls or "", "call_id": call_id or ""}
                for role, text, calls, call_id in rows]

    @_locked
    def oldest_message_ts(self, limit: int | None = None) -> float | None:
        """Timestamp of the oldest of the newest *limit* messages, or of the oldest overall when
        *limit* is None. None when there are no messages."""
        if limit:
            rows = self.db.execute("select ts from messages order by id desc limit ?",
                                   (limit,)).fetchall()
        else:
            rows = self.db.execute("select ts from messages order by id").fetchall()
        return rows[-1][0] if rows else None

    @_locked
    def last_activity(self) -> float | None:
        """Newest `ts` over messages and tool results, or None when both are empty."""
        stamps = [self.db.execute("select max(ts) from messages").fetchone()[0],
                  self.db.execute("select max(ts) from tool_results").fetchone()[0]]
        return max((stamp for stamp in stamps if stamp is not None), default=None)

    @_locked
    def drop_tool_results_before(self, cutoff: float) -> int:
        """Delete tool results older than *cutoff* (a message timestamp). The spill files stay
        on disk, so a dropped row's full output is still readable by path."""
        cursor = self.db.execute("delete from tool_results where ts < ?", (cutoff,))
        self.db.commit()
        return cursor.rowcount

    @_locked
    def reset(self) -> None:
        """Start over: a skill's session is made new for every run."""
        context.reset_tool_names(self)
        for table in ("messages", "tool_results", "meta"):
            self.db.execute(f"delete from {table}")
        self.db.commit()

    @_locked
    def sanitize(self) -> None:
        """On open: drop mid-history system rows and persisted HTTP errors, so a broken chat
        works after a pull with no manual steps."""
        rows = self.db.execute("select id, role, text from messages").fetchall()
        drop = [row_id for row_id, role, text in rows if role == "system" or is_persisted_error(text)]
        if not drop:
            return
        self.db.executemany("delete from messages where id = ?", [(row_id,) for row_id in drop])
        self.db.commit()

    @_locked
    def count(self) -> int:
        return self.db.execute("select count(*) from messages").fetchone()[0]

    @_locked
    def get(self, key: str, default: str = "") -> str:
        row = self.db.execute("select value from meta where key = ?", (key,)).fetchone()
        return row[0] if row else default

    @_locked
    def set(self, key: str, value: str) -> None:
        self.db.execute("insert into meta (key, value) values (?, ?) "
                        "on conflict(key) do update set value = excluded.value", (key, value))
        self.db.commit()

    @property
    def summary(self) -> str:
        return self.get("summary")

    def set_summary(self, text: str) -> None:
        self.set("summary", text)

    @property
    def pending_summary(self) -> str:
        """A summary whose model call finished but which no request has used yet."""
        return self.get("pending_summary")

    def set_pending_summary(self, text: str, upto: int | None = None) -> None:
        text = (text or "").strip()
        if not text:
            return
        self.set("pending_summary", text)
        if upto is not None:
            self.set("pending_summary_upto", str(upto))

    def _append_summary_text(self, text: str) -> None:
        text = (text or "").strip()
        if not text:
            return
        self.set("summary", "\n".join(filter(None, (self.summary, text))))

    def fold_pending_summary(self) -> bool:
        """Append a pending summary to the stored one and clear it. Idempotent."""
        pending = self.pending_summary
        if not pending:
            return False
        self._append_summary_text(pending)
        try:
            upto = int(self.get("pending_summary_upto") or 0)
        except ValueError:
            upto = 0
        if upto:
            try:
                current = int(self.get("summary_upto") or 0)
            except ValueError:
                current = 0
            self.set("summary_upto", str(max(current, upto)))
        self.set("pending_summary", "")
        self.set("pending_summary_upto", "")
        return True

    def append_summary(self, text: str) -> bool:
        """Append *text* to the one summary, folding any pending summary first."""
        if not (text or "").strip():
            return False
        self.fold_pending_summary()
        self._append_summary_text(text)
        return True

    def usage(self, line: dict) -> None:
        """One turn's numbers, in the same folder, for the measurement in phase 5."""
        with open(os.path.join(self.folder, "usage.jsonl"), "a") as fh:
            fh.write(json.dumps(line) + "\n")

    @_locked
    def close(self) -> None:
        self.db.close()
