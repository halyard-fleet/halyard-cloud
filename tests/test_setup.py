"""`halyard-cloud setup`, which `make bootstrap-up` runs: whatever state the
database is in, it is as this version needs it afterwards.

A branch that changes the schema shows here that a database made before it is
brought up to date. That the tables come out the same is shown for every step
by itself; what a step does to the rows that are there needs a test of its own.
test_bootstrap.py shows the same for the whole of an install.
"""

from pathlib import Path

import psycopg
import pytest
from conftest import FOLLOWER, OWNER, PASSWORDS, RECEIVER

from halyard_cloud import cli, database, records

NAME = "halyard_cloud_test_setup"
EARLIER = Path(__file__).parent / "earlier"


@pytest.fixture
def empty(server, monkeypatch):
    """An empty database, with the commands pointed at it, and the owner's connection to it."""
    server.execute(f"DROP DATABASE IF EXISTS {NAME} WITH (FORCE)")
    server.execute(f"CREATE DATABASE {NAME}")
    monkeypatch.setenv(cli.OWNER_URL, OWNER + NAME)
    for role, variable in cli.PASSWORDS.items():
        monkeypatch.setenv(variable, PASSWORDS[role])
    with psycopg.connect(OWNER + NAME, autocommit=True) as conn:
        yield conn
    server.execute(f"DROP DATABASE {NAME} WITH (FORCE)")


@pytest.fixture
def no_roles(server, empty, today):
    """A server without the two roles. Roles are the whole server's, so a
    developer's own are put aside under another name, and put back."""

    def put_back():
        for role in PASSWORDS:
            if exists(server, f"{role}_aside"):
                if exists(server, role):
                    empty.execute(f"DROP OWNED BY {role}")
                    server.execute(f"DROP ROLE {role}")
                server.execute(f"ALTER ROLE {role}_aside RENAME TO {role}")

    put_back()  # What a run that was cut short left aside.
    for role in PASSWORDS:
        server.execute(f"ALTER ROLE {role} RENAME TO {role}_aside")
    yield
    put_back()


def exists(conn, role):
    return conn.execute("SELECT count(*) FROM pg_roles WHERE rolname = %s", (role,)).fetchone() == (1,)


def shape(conn):
    """All that setting up makes in a database: columns, constraints, indexes and rights."""
    return {
        what: sorted(conn.execute(query).fetchall())
        for what, query in {
            "columns": """
                SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull, a.attidentity::text,
                       coalesce(pg_get_expr(d.adbin, d.adrelid), '')
                FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
                LEFT JOIN pg_attrdef d ON d.adrelid = c.oid AND d.adnum = a.attnum
                WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r'""",
            "constraints": """
                SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid) FROM pg_constraint
                WHERE connamespace = 'public'::regnamespace""",
            "indexes": "SELECT tablename, indexname, indexdef FROM pg_indexes WHERE schemaname = 'public'",
            "rights": """
                SELECT c.relname, '', r.rolname, x.privilege_type, x.is_grantable
                FROM pg_class c, aclexplode(c.relacl) x JOIN pg_roles r ON r.oid = x.grantee
                WHERE c.relnamespace = 'public'::regnamespace AND r.rolname LIKE 'halyard_cloud_%'
                UNION ALL
                SELECT c.relname, a.attname, r.rolname, x.privilege_type, x.is_grantable
                FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid, aclexplode(a.attacl) x
                JOIN pg_roles r ON r.oid = x.grantee
                WHERE c.relnamespace = 'public'::regnamespace AND r.rolname LIKE 'halyard_cloud_%'""",
        }.items()
    }


@pytest.fixture
def today(owner):
    """What a database that was empty looks like when it is set up."""
    return shape(owner)


def rows(conn):
    """Every row of every table."""
    names = conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1").fetchall()
    return {name: conn.execute(f"SELECT t::text FROM {name} t ORDER BY 1").fetchall() for (name,) in names}


def digests(conn):
    return conn.execute(
        "SELECT rolname, rolpassword FROM pg_authid WHERE rolname = ANY(%s) ORDER BY 1", (list(PASSWORDS),)
    ).fetchall()


def test_an_empty_database_on_a_server_without_the_roles(empty, no_roles, today, capsys):
    assert cli.main(["setup"]) == 0

    printed = capsys.readouterr()
    assert printed.out == ""
    assert printed.err.splitlines() == [
        "halyard-cloud: made the role halyard_cloud_receiver",
        "halyard-cloud: made the role halyard_cloud_follower",
        *(f"halyard-cloud: applied {name}" for _, name in database.steps()),
        "The database is up to date.",
    ]
    assert shape(empty) == today
    assert today["rights"] and today["columns"]

    # Each role gets in with its password, and does its work.
    empty.execute("INSERT INTO senders (identity, secret_sha256, kind, name) VALUES ('one', %s, 'beacon', 'x')", (bytes(32),))
    with psycopg.connect(RECEIVER + NAME, autocommit=True) as conn:
        conn.execute("INSERT INTO log (sender, line) VALUES ('one', %s)", (b'{"id":"1"}',))
    with psycopg.connect(FOLLOWER + NAME, autocommit=True) as conn:
        records.catch_up(conn)
    assert empty.execute("SELECT id FROM records").fetchall() == [("1",)]


def fill(conn):
    """A sender, and lines in the log: a record in two states, another one, and two that are no record."""
    conn.execute("INSERT INTO senders (identity, secret_sha256, kind, name) VALUES ('one', %s, 'beacon', 'x')", (bytes(32),))
    for line in (
        b'{"id":"1","kind":"running","time":"2026-03-04T10:00:00Z"}',
        b"no record",
        b'{"id":"1","kind":"exited","time":"2026-03-04T11:00:00Z"}',
        b'{"id":"2"}',
        b"\xff",
    ):
        conn.execute("INSERT INTO log (sender, line) VALUES ('one', %s)", (line,))


def test_a_second_time_changes_nothing(empty, capsys):
    assert cli.main(["setup"]) == 0
    fill(empty)
    with psycopg.connect(FOLLOWER + NAME, autocommit=True) as conn:
        records.catch_up(conn)
    before = shape(empty), rows(empty), digests(empty)
    capsys.readouterr()

    assert cli.main(["setup"]) == 0

    assert capsys.readouterr().err == "The database is up to date.\n"
    assert (shape(empty), rows(empty), digests(empty)) == before


def test_a_database_from_when_there_was_a_receiver_only(empty, no_roles, today, server):
    server.execute("CREATE ROLE halyard_cloud_receiver LOGIN PASSWORD 'halyard_cloud_receiver'")
    empty.execute((EARLIER / "1-receiver.sql").read_text())
    fill(empty)
    before = rows(empty)

    assert cli.main(["setup"]) == 0

    assert shape(empty) == today
    after = rows(empty)
    assert (after["senders"], after["log"]) == (before["senders"], before["log"])
    # The follower did not exist, and has it all before it.
    with psycopg.connect(FOLLOWER + NAME, autocommit=True) as conn:
        records.catch_up(conn)
    assert empty.execute("SELECT id, kind, log_id FROM records ORDER BY id").fetchall() == [("1", "exited", 3), ("2", None, 4)]
    assert empty.execute("SELECT log_id FROM unreadable ORDER BY 1").fetchall() == [(2,), (5,)]


def test_a_database_from_when_lines_that_are_no_record_were_not_noted(empty, today, capsys):
    empty.execute((EARLIER / "2-records.sql").read_text())
    fill(empty)
    # As the follower of that time left it, having read four of the five lines.
    empty.execute(
        """INSERT INTO records (sender, id, kind, time, record, log_id) VALUES
           ('one', '1', 'exited', '2026-03-04T11:00:00Z', '{"id":"1","kind":"exited","time":"2026-03-04T11:00:00Z"}', 3),
           ('one', '2', NULL, NULL, '{"id":"2"}', 4)"""
    )
    empty.execute("UPDATE follower SET read_to = 4")
    before = rows(empty)

    assert cli.main(["setup"]) == 0

    assert "halyard-cloud: built the table again from the log, up to line 4\n" in capsys.readouterr().err
    assert shape(empty) == today
    after = rows(empty)
    assert {name: after[name] for name in before} == before
    # What had been read before the upgrade is noted now, and the rest is still to be read.
    assert empty.execute("SELECT log_id FROM unreadable").fetchall() == [(2,)]


@pytest.mark.parametrize("last", range(len(database.steps()) + 1))
def test_from_every_step_the_tables_come_out_the_same(empty, today, monkeypatch, last):
    every = database.steps()
    with monkeypatch.context() as then:
        then.setattr(database, "steps", lambda: every[:last])
        # The rights are for the tables as they are now, and the table is
        # built by the program as it is now: neither belongs to that time.
        then.setattr(database, "_RIGHTS", "SELECT")
        then.setattr(records, "rebuild", lambda conn: (0, 0))
        with psycopg.connect(OWNER + NAME) as conn:
            database.set_up(conn, PASSWORDS)
    assert empty.execute("SELECT count(*) FROM steps").fetchone() == (last,)

    assert cli.main(["setup"]) == 0

    assert shape(empty) == today


def test_the_steps_are_numbered_from_one_with_none_left_out():
    assert [step for step, _ in database.steps()] == list(range(1, len(database.steps()) + 1))


def test_rights_that_were_lost_are_back_and_others_are_gone(empty, today):
    assert cli.main(["setup"]) == 0
    empty.execute("REVOKE ALL ON log, records FROM halyard_cloud_receiver, halyard_cloud_follower")
    empty.execute("GRANT SELECT, DELETE ON log TO halyard_cloud_receiver")
    empty.execute("GRANT SELECT (name) ON senders TO halyard_cloud_follower")
    assert shape(empty) != today

    assert cli.main(["setup"]) == 0

    assert shape(empty) == today


def test_a_password_that_is_given_anew_is_set(empty, no_roles, monkeypatch, capsys):
    assert cli.main(["setup"]) == 0
    before = dict(digests(empty))
    capsys.readouterr()
    monkeypatch.setenv(cli.PASSWORDS[database.RECEIVER], "n@w 'pass%")

    assert cli.main(["setup"]) == 0

    printed = capsys.readouterr()
    assert printed.err == (
        "halyard-cloud: set the password of the role halyard_cloud_receiver\nThe database is up to date.\n"
    )
    after = dict(digests(empty))
    assert after[database.FOLLOWER] == before[database.FOLLOWER]
    with psycopg.connect(RECEIVER + NAME, password="n@w 'pass%"):
        pass
    with pytest.raises(psycopg.OperationalError):
        psycopg.connect(RECEIVER + NAME)


def test_a_setup_that_fails_changes_nothing(empty, monkeypatch, capsys):
    empty.execute((EARLIER / "2-records.sql").read_text())
    fill(empty)
    before = shape(empty), rows(empty)
    # Something else is in the way of a step.
    empty.execute("CREATE VIEW unreadable AS SELECT 1 AS log_id")

    assert cli.main(["setup"]) == 1

    assert "halyard-cloud: " in capsys.readouterr().err
    empty.execute("DROP VIEW unreadable")
    assert (shape(empty), rows(empty)) == before


def test_an_owner_who_may_not_make_roles_needs_them_made_and_no_more(empty, server, today, capsys, monkeypatch):
    server.execute("CREATE ROLE halyard_cloud_test_owner LOGIN PASSWORD 'halyard_cloud_test_owner'")
    try:
        server.execute(f"ALTER DATABASE {NAME} OWNER TO halyard_cloud_test_owner")
        address = OWNER.replace("halyard_cloud:halyard_cloud@", "halyard_cloud_test_owner:halyard_cloud_test_owner@")
        monkeypatch.setenv(cli.OWNER_URL, address + NAME)

        assert cli.main(["setup"]) == 0
        capsys.readouterr()

        # A password it may not set is not repeated in what it says.
        monkeypatch.setenv(cli.PASSWORDS[database.RECEIVER], "another-one")
        assert cli.main(["setup"]) == 1
        printed = capsys.readouterr()
        assert "permission denied" in printed.err
        assert "another-one" not in printed.err and "SCRAM" not in printed.err
    finally:
        empty.execute("REASSIGN OWNED BY halyard_cloud_test_owner TO halyard_cloud")
        empty.execute("DROP OWNED BY halyard_cloud_test_owner")
        server.execute("DROP ROLE halyard_cloud_test_owner")
    assert [row[:2] for row in shape(empty)["columns"]] == [row[:2] for row in today["columns"]]


@pytest.mark.parametrize("variable", [cli.OWNER_URL, *cli.PASSWORDS.values()])
@pytest.mark.parametrize("given", [None, ""], ids=["not-set", "empty"])
def test_a_setting_that_is_missing_is_named(empty, monkeypatch, capsys, variable, given):
    if given is None:
        monkeypatch.delenv(variable)
    else:
        monkeypatch.setenv(variable, given)

    with pytest.raises(SystemExit) as stopped:
        cli.main(["setup"])

    assert stopped.value.code == 2
    assert f"{variable} is not set" in capsys.readouterr().err
    assert rows(empty) == {}
