"""The log is only ever added to, and the receiver can do nothing else.

PostgreSQL holds this, not the receiver's own care: the role it connects as
may look a sender's digest up and add a line to the log.
"""

import psycopg
import pytest


def test_the_receiver_connects_as_its_own_role(client, owner, make_sender):
    identity, secret = make_sender()
    # For this test only, the database notes who added each line.
    owner.execute("ALTER TABLE log ADD COLUMN added_by text DEFAULT current_user")
    try:
        answer = client.post(
            "/v1/records", content=b'{"id":"1"}\n', headers={"Authorization": f"Bearer {identity}.{secret}"}
        )
        assert answer.json() == {"sender": identity, "kept": 1}
        assert owner.execute("SELECT added_by FROM log").fetchall() == [("halyard_cloud_receiver",)]
    finally:
        owner.execute("ALTER TABLE log DROP COLUMN added_by")


def test_the_role_may_do_the_two_things_the_receiver_does(receiver_role, make_sender, log):
    identity, _ = make_sender()

    assert receiver_role.execute("SELECT identity, octet_length(secret_sha256) FROM senders").fetchall() == [
        (identity, 32)
    ]
    receiver_role.execute("INSERT INTO log (sender, line) VALUES (%s, %s)", (identity, b"a line"))
    assert log() == [(identity, b"a line")]


NOT_ALLOWED = {
    "read-the-log": "SELECT line FROM log",
    "count-the-log": "SELECT count(*) FROM log",
    "change-a-line": "UPDATE log SET line = ''",
    "remove-a-line": "DELETE FROM log",
    "empty-the-log": "TRUNCATE log",
    "say-when-a-line-arrived": "INSERT INTO log (sender, line, arrived_at) VALUES ('known', '', '2001-01-01')",
    "say-where-a-line-stands": "INSERT INTO log (id, sender, line) OVERRIDING SYSTEM VALUE VALUES (1, 'known', '')",
    "copy-a-line-in-with-a-time": "COPY log (sender, line, arrived_at) FROM STDIN",
    "copy-the-log-out": "COPY log TO STDOUT",
    "read-a-senders-name": "SELECT name FROM senders",
    "read-a-sender-whole": "SELECT * FROM senders",
    "make-a-sender": "INSERT INTO senders (identity, secret_sha256, kind, name) VALUES ('x', '', 'beacon', 'x')",
    "change-a-digest": "UPDATE senders SET secret_sha256 = ''",
    "remove-a-sender": "DELETE FROM senders",
    "make-a-table": "CREATE TABLE other (line bytea)",
    "drop-the-log": "DROP TABLE log",
    "change-the-log": "ALTER TABLE log ADD COLUMN other text",
    "give-itself-more": "GRANT ALL ON log TO halyard_cloud_receiver",
}


@pytest.mark.parametrize("statement", NOT_ALLOWED.values(), ids=NOT_ALLOWED.keys())
def test_the_role_may_do_nothing_else(receiver_role, put_sender, log, owner, statement):
    put_sender("known", "a secret")
    owner.execute("INSERT INTO log (sender, line) VALUES ('known', 'a line that is there')")

    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        receiver_role.execute(statement)

    assert log() == [("known", b"a line that is there")]
    assert owner.execute("SELECT count(*) FROM senders").fetchone() == (1,)


def test_a_line_is_from_a_sender_cloud_knows(owner, receiver_role):
    for connection in (owner, receiver_role):
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            connection.execute("INSERT INTO log (sender, line) VALUES ('nobody', 'a line')")


def test_a_sender_with_lines_in_the_log_cannot_be_removed(owner, put_sender):
    put_sender("known", "a secret")
    owner.execute("INSERT INTO log (sender, line) VALUES ('known', 'a line')")

    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        owner.execute("DELETE FROM senders WHERE identity = 'known'")
