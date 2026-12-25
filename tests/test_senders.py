"""Senders: the table, and the commands that make one, renew its token and remove it."""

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


@pytest.mark.parametrize("kind, name", [("beacon", "a web server"), ("fleet", "  a web server ")])
def test_a_second_sender_of_one_name_is_not_made(owner, make_sender, capsys, kind, name):
    identity, _ = make_sender("beacon", "a web server")
    before = owner.execute("SELECT senders::text FROM senders").fetchall()

    assert cli.main(["make-sender", kind, name]) == 1

    printed = capsys.readouterr()
    assert printed.out == ""
    assert "there is a sender named 'a web server' already" in printed.err
    # It says how the one there is gets a new token, which is another request.
    assert f"make renew-token sender={identity} file=PATH" in printed.err
    assert owner.execute("SELECT senders::text FROM senders").fetchall() == before


def test_where_one_name_has_two_senders_already_both_are_named(owner, put_sender, capsys):
    # From before a name was given to one sender only.
    put_sender("one", "a secret")
    put_sender("two", "a secret")

    assert cli.main(["make-sender", "beacon", "put by a test"]) == 1

    said = capsys.readouterr().err
    assert "sender=one file=PATH" in said and "sender=two file=PATH" in said


def test_a_new_token_takes_the_place_of_the_old_one(owner, client, make_sender, log, capsys):
    identity, old = make_sender()
    other, others = make_sender()

    def send(identity, secret):
        headers = {"Authorization": f"Bearer {identity}.{secret}"}
        return client.post("/v1/records", content=b'{"id":"1"}', headers=headers).status_code

    rest = "SELECT identity, kind, name, made_at FROM senders ORDER BY identity"
    before = owner.execute(rest).fetchall()
    assert send(identity, old) == 200

    assert cli.main(["renew-token", identity]) == 0

    printed = capsys.readouterr()
    # The token is all there is on standard output, and is the same sender's.
    assert printed.out.endswith("\n") and printed.out.count("\n") == 1
    same, _, new = printed.out.strip().partition(".")
    assert same == identity and new != old
    assert identity in printed.err and new not in printed.err
    assert owner.execute(rest).fetchall() == before

    assert send(identity, old) == 401
    assert send(identity, new) == 200
    assert send(other, others) == 200
    assert log() == [(identity, b'{"id":"1"}'), (identity, b'{"id":"1"}'), (other, b'{"id":"1"}')]


def test_a_sender_that_has_sent_nothing_is_removed(owner, client, make_sender, capsys):
    identity, secret = make_sender()
    other, _ = make_sender()
    # That its lines are to be left out goes with it.
    assert cli.main(["rebuild", "--leave-out", identity, "--leave-out", other]) == 0
    capsys.readouterr()

    assert cli.main(["remove-sender", identity]) == 0

    assert f"Removed the sender {identity}." in capsys.readouterr().err
    assert owner.execute("SELECT identity FROM senders").fetchall() == [(other,)]
    assert owner.execute("SELECT sender FROM left_out").fetchall() == [(other,)]
    headers = {"Authorization": f"Bearer {identity}.{secret}"}
    assert client.post("/v1/records", content=b"", headers=headers).status_code == 401


def test_a_sender_that_has_sent_a_line_is_not_removed(owner, make_sender, log, capsys):
    identity, _ = make_sender()
    assert cli.main(["rebuild", "--leave-out", identity]) == 0
    owner.execute("INSERT INTO log (sender, line) VALUES (%s, 'no record')", (identity,))
    capsys.readouterr()

    assert cli.main(["remove-sender", identity]) == 1

    said = capsys.readouterr().err
    assert f"{identity} has sent lines, so it is not removed." in said and "docs/tokens.md" in said
    assert owner.execute("SELECT identity FROM senders").fetchall() == [(identity,)]
    assert owner.execute("SELECT sender FROM left_out").fetchall() == [(identity,)]
    assert log() == [(identity, b"no record")]


@pytest.mark.parametrize("command", ["renew-token", "remove-sender"])
def test_where_there_is_no_such_sender_what_was_given_is_not_repeated(owner, make_sender, capsys, command):
    identity, secret = make_sender()
    before = owner.execute("SELECT senders::text FROM senders").fetchall()

    # A whole token, where its identity was asked for.
    assert cli.main([command, f"{identity}.{secret}"]) == 1

    printed = capsys.readouterr()
    assert printed.out == ""
    assert "there is no such sender" in printed.err and secret not in printed.err
    assert owner.execute("SELECT senders::text FROM senders").fetchall() == before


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


def test_setting_the_database_up_again_changes_no_sender(owner, make_sender, capsys):
    identity, _ = make_sender()
    before = owner.execute("SELECT senders::text FROM senders").fetchall()
    assert cli.main(["setup"]) == 0
    assert cli.main(["setup"]) == 0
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
