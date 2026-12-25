"""The table Cloud reads from: what keeps it up to date, and what builds it again.

The log holds every line that arrived. `records` holds one row for a sender
and a record's id: that record's latest state. `unreadable` holds which lines
are no record. The follower reads the log in
order and writes the two; building them again reads the same lines the same way
from the first, so both give the same.

What a line says is untrusted, and one that cannot be read stops nothing: it
stays in the log, is counted, and goes no further.

The follower connects as a role of its own, at the address in
HALYARD_CLOUD_FOLLOWER_DATABASE_URL.
"""

import sys
import time
from collections.abc import Iterable

import psycopg
from psycopg.types.range import Int8Range

FOLLOWER_URL = "HALYARD_CLOUD_FOLLOWER_DATABASE_URL"

# Lines read at a time. One may be 1 MiB, so this bounds what is held at once.
BATCH = 100

# In seconds: between two looks at the log, and between two looks at what is
# waited for; how long a wait goes on before it is said, and is said again.
LOOK_EVERY = 1.0
WAIT_STEP = 0.05
SAY_AFTER = 5.0
SAY_EVERY = 60.0

# All of a sender's lines, the ones still to come too.
ALL_LINES = Int8Range(None, None, "()")

_READ = """
SELECT id, sender, line FROM log
WHERE id > %s AND id <= %s
  AND NOT EXISTS (SELECT FROM left_out WHERE left_out.sender = log.sender AND left_out.lines @> log.id)
ORDER BY id
LIMIT %s
"""

# A record is a JSON object whose id is a string of 1 to 128 characters. Its
# time is its `time`, whatever its kind, where that is a date, a time and an
# offset from UTC; otherwise it has none, and when it arrived is not put in its
# place. Only a later time replaces what is there, and any time is later than
# none; so of the states with the same time, the first in the log stays.
_WRITE = r"""
WITH read AS MATERIALIZED (
    SELECT log_id, sender, CASE WHEN pg_input_is_valid(line, 'jsonb') THEN line::jsonb END AS record
    FROM unnest(%s::bigint[], %s::text[], %s::text[]) AS given (log_id, sender, line)
), known AS (
    SELECT
        log_id,
        sender,
        record,
        record ->> 'id' AS id,
        CASE WHEN jsonb_typeof(record -> 'kind') = 'string' THEN record ->> 'kind' END AS kind,
        CASE
            WHEN jsonb_typeof(record -> 'time') = 'string'
                AND record ->> 'time' ~ '^\d{4}-\d\d-\d\d[Tt]\d\d:\d\d:\d\d(\.\d+)?([Zz]|[+-]\d\d:\d\d)$'
                AND pg_input_is_valid(record ->> 'time', 'timestamptz')
            THEN (record ->> 'time')::timestamptz
        END AS time
    FROM read
    WHERE jsonb_typeof(record -> 'id') = 'string' AND char_length(record ->> 'id') BETWEEN 1 AND 128
), others AS (
    INSERT INTO unreadable (log_id, sender)
    SELECT log_id, sender FROM read WHERE log_id NOT IN (SELECT log_id FROM known)
)
INSERT INTO records (sender, id, kind, time, record, log_id)
SELECT DISTINCT ON (known.sender, known.id)
    known.sender, known.id, known.kind, known.time, known.record, known.log_id
FROM known
ORDER BY known.sender, known.id, known.time DESC NULLS LAST, known.log_id
ON CONFLICT (sender, id) DO UPDATE
SET kind = excluded.kind, time = excluded.time, record = excluded.record, log_id = excluded.log_id
WHERE excluded.time > records.time OR (excluded.time IS NOT NULL AND records.time IS NULL)
"""

# Whoever is adding to the log: PostgreSQL holds this lock for a transaction
# from before it gives its first line an id until it has ended.
_WRITERS = """
SELECT pg_locks.virtualtransaction, pg_locks.pid, pg_stat_activity.usename
FROM pg_locks LEFT JOIN pg_stat_activity USING (pid)
WHERE pg_locks.locktype = 'relation' AND pg_locks.relation = 'log'::regclass
  AND pg_locks.database = (SELECT oid FROM pg_database WHERE datname = current_database())
  AND pg_locks.mode = 'RowExclusiveLock' AND pg_locks.granted
"""


def follow(conn: psycopg.Connection) -> None:
    """Keep the table up to date, for as long as the program runs."""
    while True:
        catch_up(conn)
        time.sleep(LOOK_EVERY)


def catch_up(conn: psycopg.Connection) -> None:
    """Take account of every line that is in the log now.

    The connection commits each statement by itself: every look at the
    database has to see what was committed just before it.
    """
    newest = conn.execute("SELECT max(id) FROM log WHERE id > (SELECT read_to FROM follower)").fetchone()[0]
    if newest is None:
        return
    # A line gets its id before its transaction ends, so one with a lower id
    # than the newest may still be on its way, and would be passed over for
    # good. Whoever has given out such an id is adding to the log right now.
    _wait_for_writers(conn, newest)

    wait = _Wait()
    while True:
        with conn.transaction():
            # Held while a batch is written, and all the while the table is
            # built again.
            row = conn.execute("SELECT read_to FROM follower FOR UPDATE SKIP LOCKED").fetchone()
            if row is not None:
                if row[0] >= newest:
                    break
                read_to = _write_batch(conn, row[0], newest)
                conn.execute("UPDATE follower SET read_to = %s", (read_to,))
        if row is None:
            wait.more("the table is being built again, or another follower is running")
        else:
            wait.over()
            wait = _Wait()
    wait.over()


def rebuild(
    conn: psycopg.Connection,
    leave_out: Iterable[tuple[str, Int8Range]] = (),
    put_back: Iterable[tuple[str, Int8Range]] = (),
) -> tuple[int, int]:
    """Build the table again from the log, as far as the follower has read it.

    What is to be left out is remembered: the follower and every later
    building leave it out too, until it is put back. It all happens in the
    caller's one transaction, so until that ends the table reads as it was.
    The answer is the last line taken account of, and how many records there are.
    """
    (read_to,) = conn.execute("SELECT read_to FROM follower FOR UPDATE").fetchone()
    for sender, lines in leave_out:
        conn.execute("INSERT INTO left_out (sender, lines) VALUES (%s, %s) ON CONFLICT DO NOTHING", (sender, lines))
    for sender, lines in put_back:
        gone = conn.execute("DELETE FROM left_out WHERE sender = %s AND lines = %s", (sender, lines))
        if gone.rowcount == 0:
            raise LookupError(f"{describe(sender, lines)}: not left out, so there is nothing to put back")

    conn.execute("DELETE FROM records")
    conn.execute("DELETE FROM unreadable")
    after = 0
    while after < read_to:
        after = _write_batch(conn, after, read_to)
    return read_to, conn.execute("SELECT count(*) FROM records").fetchone()[0]


def describe(sender: str, lines: Int8Range) -> str:
    """Lines that are left out, in words."""
    if lines.lower is None:
        return f"{sender}, all its lines"
    last = lines.upper if lines.upper_inc else lines.upper - 1
    return f"{sender}, lines {lines.lower} to {last}"


def _write_batch(conn: psycopg.Connection, after: int, to: int) -> int:
    """Write what the next lines after one line and up to another say.

    The answer is the line it got to.
    """
    rows = conn.execute(_READ, (after, to, BATCH)).fetchall()
    if rows:
        _write(conn, [(log_id, sender, _text(line)) for log_id, sender, line in rows])
    return rows[-1][0] if len(rows) == BATCH else to


def _text(line: bytes) -> str | None:
    """A line as text, or None where it is none that PostgreSQL would take."""
    try:
        text = line.decode("utf-8")
    except UnicodeDecodeError:
        return None
    # A zero byte is in no JSON either.
    return None if "\0" in text else text


def _write(conn: psycopg.Connection, lines: list[tuple[int, str, str | None]]) -> None:
    try:
        with conn.transaction():
            conn.execute(_WRITE, [list(column) for column in zip(*lines)])
    except psycopg.errors.StatementTooComplex:
        # A line nested deeper than PostgreSQL can follow. It is the one thing
        # that is an error there and not an answer that the line is no JSON, so
        # the line is looked for by halves, and taken as one with no text.
        if len(lines) == 1:
            [(log_id, sender, _)] = lines
            _write(conn, [(log_id, sender, None)])
        else:
            half = len(lines) // 2
            _write(conn, lines[:half])
            _write(conn, lines[half:])


def _wait_for_writers(conn: psycopg.Connection, newest: int) -> None:
    """Wait until everyone who is adding to the log now has ended."""
    waited_for = {row[0] for row in conn.execute(_WRITERS)}
    wait = _Wait()
    while waited_for:
        left = [row for row in conn.execute(_WRITERS) if row[0] in waited_for]
        if not left:
            break
        who = ", ".join(f"process {pid} ({role})" for _, pid, role in left)
        wait.more(f"{who} has not finished adding to the log; no line up to {newest} is read before it has")
    wait.over()


class _Wait:
    """A wait, a step at a time, that says so where it goes on for long."""

    def __init__(self) -> None:
        self.began = time.monotonic()
        self.say_at = SAY_AFTER

    def more(self, why: str) -> None:
        waited = time.monotonic() - self.began
        if waited >= self.say_at:
            say(f"waiting, {waited:.0f} s so far: {why}")
            self.say_at = waited + SAY_EVERY
        time.sleep(WAIT_STEP)

    def over(self) -> None:
        if self.say_at != SAY_AFTER:
            say(f"going on, after {time.monotonic() - self.began:.0f} s")


def say(what: str) -> None:
    print(f"halyard-cloud: {what}", file=sys.stderr, flush=True)
