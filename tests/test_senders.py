"""Senders: the table, and the command that makes one."""

import hashlib
import re

import psycopg
import pytest

from halyard_cloud import cli

IDENTITY = re.compile(r"[A-Za-z0-9_-]{1,64}")


@pytest.mark.parametrize("kind", ["beacon", "fleet"])
def test_the_command_makes_a_sender_and_prints_its_token(owner, capsys, kind):
    assert cli.main(["make-sender", kind, "a web server"]) == 0
    printed = capsys.readouterr()

    # The token is all there is on standard output: one line, identity.secret.
    assert printed.out.endswith("\n") and printed.out.count("\n") == 1
    identity, dot, secret = printed.out.strip().partition(".")
    assert dot == "."
    assert IDENTITY.fullmatch(identity)
    assert 0 < len(secret) <= 512 and not re.search(r"\s", secret)

    row = owner.execute(
        "SELECT identity, secret_sha256, kind, name, made_at > now() - interval '1 minute' FROM senders"
    ).fetchall()
    assert row == [(identity, hashlib.sha256(secret.encode()).digest(), kind, "a web server", True)]


def test_the_secret_is_printed_once_and_kept_nowhere(owner, capsys):
    assert cli.main(["make-sender", "beacon", "a web server"]) == 0
    printed = capsys.readouterr()
    identity, _, secret = printed.out.strip().partition(".")

    # Beside the token itself, people are told the identity and not the secret.
    assert identity in printed.err
    assert secret not in printed.err

    # The row holds the secret in no form: not as text, and not as bytes.
    (row,) = owner.execute("SELECT senders::text FROM senders").fetchone()
    assert secret not in row
    assert secret.encode().hex() not in row


def test_each_sender_is_given_its_own_identity_and_secret(make_sender):
    made = [make_sender() for _ in range(5)]
    assert len({identity for identity, _ in made}) == 5
    assert len({secret for _, secret in made}) == 5


def test_the_command_refuses_a_kind_it_does_not_know(owner, capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.main(["make-sender", "forge", "a forge"])
    assert stopped.value.code == 2
    assert owner.execute("SELECT count(*) FROM senders").fetchone() == (0,)


def test_the_command_refuses_an_empty_name(owner, capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.main(["make-sender", "fleet", "   "])
    assert stopped.value.code == 2
    assert capsys.readouterr().out == ""
    assert owner.execute("SELECT count(*) FROM senders").fetchone() == (0,)


def test_the_commands_say_so_when_they_have_no_address(monkeypatch, capsys):
    monkeypatch.delenv(cli.OWNER_URL)
    with pytest.raises(SystemExit) as stopped:
        cli.main(["make-sender", "beacon", "a web server"])
    assert stopped.value.code == 2
    printed = capsys.readouterr()
    assert printed.out == ""
    assert cli.OWNER_URL in printed.err


def test_making_the_tables_again_changes_nothing(owner, make_sender, capsys):
    identity, _ = make_sender()
    before = owner.execute("SELECT senders::text FROM senders").fetchall()
    assert cli.main(["make-tables"]) == 0
    assert cli.main(["make-tables"]) == 0
    assert owner.execute("SELECT senders::text FROM senders").fetchall() == before
    assert identity in before[0][0]


@pytest.mark.parametrize(
    "identity",
    ["", "a" * 65, "with space", "with.dot", "with/slash", "naïve", "line\nend", "ends-in-a-line-end\n"],
    ids=["empty", "65-long", "space", "dot", "slash", "not-ascii", "line-end-inside", "line-end-last"],
)
def test_the_table_refuses_an_identity_that_is_not_written_as_one(owner, identity):
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            "INSERT INTO senders (identity, secret_sha256, kind, name) VALUES (%s, %s, 'beacon', 'x')",
            (identity, bytes(32)),
        )


def test_the_table_takes_the_longest_identity(owner):
    owner.execute(
        "INSERT INTO senders (identity, secret_sha256, kind, name) VALUES (%s, %s, 'fleet', 'x')",
        ("Aa0_-" + "z" * 59, bytes(32)),
    )


def test_the_table_refuses_a_kind_it_does_not_know(owner):
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            "INSERT INTO senders (identity, secret_sha256, kind, name) VALUES ('a', %s, 'forge', 'x')",
            (bytes(32),),
        )


def test_the_table_refuses_what_is_not_a_digest(owner):
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            "INSERT INTO senders (identity, secret_sha256, kind, name) VALUES ('a', %s, 'beacon', 'x')",
            (b"a secret, as it is",),
        )


def test_two_senders_cannot_have_one_identity(owner):
    insert = "INSERT INTO senders (identity, secret_sha256, kind, name) VALUES ('a', %s, 'beacon', 'x')"
    owner.execute(insert, (bytes(32),))
    with pytest.raises(psycopg.errors.UniqueViolation):
        owner.execute(insert, (bytes(32),))
