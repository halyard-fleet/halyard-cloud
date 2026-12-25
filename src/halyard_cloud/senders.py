"""What each sender has sent, for the status command and for the screen."""

from datetime import datetime
from typing import NamedTuple

import psycopg


class Sent(NamedTuple):
    identity: str
    kind: str
    name: str
    # In the log.
    lines: int
    # What came of them: records, and lines that are no record.
    records: int
    unreadable: int
    # Records whose time is not given, or cannot be read.
    no_time: int
    # When the last line arrived, or None where nothing has.
    last: datetime | None


_SENT = """
SELECT identity, kind, name, coalesce(lines, 0), coalesce(records, 0), coalesce(unreadable, 0),
    coalesce(no_time, 0), last
FROM senders
LEFT JOIN (SELECT sender, count(*) AS lines, max(arrived_at) AS last FROM log GROUP BY sender) AS a
    ON a.sender = identity
LEFT JOIN (
    SELECT sender, count(*) AS records, count(*) FILTER (WHERE time IS NULL) AS no_time
    FROM records GROUP BY sender
) AS b ON b.sender = identity
LEFT JOIN (SELECT sender, count(*) AS unreadable FROM unreadable GROUP BY sender) AS c ON c.sender = identity
ORDER BY identity
"""


def sent(conn: psycopg.Connection) -> list[Sent]:
    """What each sender has sent, in the order of their identities."""
    return [Sent(*row) for row in conn.execute(_SENT)]
