"""The table Cloud reads from: what a line becomes in it, how it is kept up to
date, and that building it again gives the same table."""

import json
import os
import random
import re
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from halyard_cloud import cli, records

T0 = datetime(2026, 3, 4, 10, 0, tzinfo=UTC)


def at(minutes):
    return (T0 + timedelta(minutes=minutes)).isoformat()


def line(id="1", **fields):
    return json.dumps({"id": id, **fields}).encode()


@pytest.fixture
def add(owner, put_sender):
    """Adds lines to the log, from a sender that is made when it is first named."""
    known = set()

    def add(*lines, sender="one"):
        if sender not in known:
            put_sender(sender, "a secret")
            known.add(sender)
        with owner.cursor() as cursor:
            cursor.executemany("INSERT INTO log (sender, line) VALUES (%s, %s)", [(sender, each) for each in lines])

    return add


@pytest.fixture
def follow(follower_role):
    """Takes account of what is in the log, once, as the follower's role."""
    return lambda: records.catch_up(follower_role)


@pytest.fixture
def unreadable(owner):
    """Which lines of the log were read and are no record."""
    return lambda: owner.execute("SELECT log_id, sender FROM unreadable ORDER BY log_id").fetchall()


@pytest.fixture
def states(table):
    """What `state` each record has in the table, by sender and id."""
    return lambda: {(row[0], row[1]): row[4].get("state") for row in table()}


# What a line becomes


def test_a_record_is_kept_whole_with_the_line_it_came_from(add, follow, table):
    deployed = {
        "id": "8f0c5d1e6a7b4c2d9e3f1a0b5c6d7e8f",
        "kind": "deployed",
        "time": "2026-03-04T10:15:02.412Z",
        "server": "acme-prod-1",
        "service": "shop/api",
        "version": {"image": "shop_api:2026.03.04", "revision": "3f2a9c1d7b6e4a50819c2d3e4f5a6b7c8d9e0f12"},
    }
    add(b"not a record", json.dumps(deployed).encode())

    follow()

    moment = datetime(2026, 3, 4, 10, 15, 2, 412000, tzinfo=UTC)
    assert table() == [("one", deployed["id"], "deployed", moment, deployed, 2)]


def test_a_kind_and_a_field_cloud_does_not_know_are_kept(add, follow, table):
    record = {"id": "1", "kind": "a-kind-from-later", "time": at(0), "new": {"deep": [1, {"er": None}]}}
    add(json.dumps(record).encode())

    follow()

    assert table() == [("one", "1", "a-kind-from-later", T0, record, 1)]


@pytest.mark.parametrize("fields", [{}, {"kind": None}, {"kind": 7}, {"kind": ["running"]}])
def test_a_record_with_no_kind_that_can_be_read_is_kept_without_one(add, follow, table, fields):
    add(line(**fields))

    follow()

    assert table() == [("one", "1", None, None, {"id": "1", **fields}, 1)]


NOT_RECORDS = {
    "not-json": b"this is not JSON",
    "cut-short": b'{"id":"1"',
    "not-text": b'{"id":"1","a":"\xff\xfe"}',
    "a-zero-byte": b'{"id":"1"\x00}',
    "an-escaped-zero": b'{"id":"1","a":"\\u0000"}',
    "half-a-character": b'{"id":"1","a":"\\ud800"}',
    "not-a-number": b'{"id":"1","a":NaN}',
    "a-number-with-no-end": b'{"id":"1","a":1e999999999}',
    "a-list": b'[{"id":"1"}]',
    "a-string": b'"id"',
    "null": b"null",
    "nested-without-end": b'{"id":"1","a":' + b"[" * 400_000 + b"]" * 400_000 + b"}",
    "no-id": b'{"kind":"running"}',
    "an-empty-id": b'{"id":""}',
    "an-id-that-is-a-number": b'{"id":1}',
    "an-id-that-is-null": b'{"id":null}',
    "an-id-of-129": line("a" * 129),
}


@pytest.mark.parametrize("bad", NOT_RECORDS.values(), ids=NOT_RECORDS.keys())
def test_a_line_that_is_no_record_is_noted_and_stops_nothing(add, follow, states, unreadable, log, bad):
    add(line("before", state="b"), bad, line("after", state="a"))

    follow()

    assert states() == {("one", "before"): "b", ("one", "after"): "a"}
    assert unreadable() == [(2, "one")]
    assert ("one", bad) in log()


def test_many_lines_that_are_no_record_do_not_hide_the_ones_that_are(add, follow, states, unreadable):
    lines = []
    for n in range(20):
        lines += [line(str(n), state=n), *NOT_RECORDS.values()]
    add(*lines)

    follow()

    assert states() == {("one", str(n)): n for n in range(20)}
    each = 1 + len(NOT_RECORDS)
    assert unreadable() == [(n, "one") for n in range(1, 20 * each + 1) if n % each != 1]


@pytest.mark.parametrize("id", ["a", "a" * 128, "\u00e9" * 128, "\U0001f6a2" * 128, " ", "'; --"])
def test_an_id_of_1_to_128_characters_is_taken(add, follow, table, id):
    add(line(id))

    follow()

    assert [row[1] for row in table()] == [id]


# Which state is the latest


@pytest.mark.parametrize("together", [True, False], ids=["read-together", "read-apart"])
@pytest.mark.parametrize(
    ("times", "stays"),
    [
        ([at(1), at(2)], 1),
        ([at(2), at(1)], 0),
        ([at(2), at(3), at(1)], 1),
        ([at(1), at(1)], 0),
        ([at(1), at(1), at(1)], 0),
        ([None, None], 0),
        ([None, at(1)], 1),
        ([at(1), None], 0),
        ([None, at(2), None, at(1), at(2)], 1),
        # The same moment, written for two places; and later, though it reads earlier.
        (["2026-03-04T10:00:00Z", "2026-03-04T13:00:00+03:00"], 0),
        (["2026-03-04T12:00:00+03:00", "2026-03-04T10:00:00Z"], 1),
    ],
)
def test_only_a_later_time_replaces_what_is_there(add, follow, table, log, times, stays, together):
    for n, moment in enumerate(times):
        add(line(state=n, **({} if moment is None else {"time": moment})))
        if not together:
            follow()
    follow()

    [(_, _, _, _, record, log_id)] = table()
    assert (record["state"], log_id) == (stays, stays + 1)
    assert len(log()) == len(times)


def test_the_new_state_replaces_the_old_one_whole(add, follow, table):
    add(line(kind="old", time=at(1), only_in_the_old=1), line(kind="new", time=at(2), only_in_the_new=2))

    follow()

    assert table() == [
        ("one", "1", "new", T0 + timedelta(minutes=2), {"id": "1", "kind": "new", "time": at(2), "only_in_the_new": 2}, 2)
    ]


def test_the_same_id_from_two_senders_is_two_records(add, follow, states):
    add(line(state="a", time=at(1)), sender="one")
    add(line(state="b", time=at(2)), sender="two")

    follow()

    assert states() == {("one", "1"): "a", ("two", "1"): "b"}


def test_a_sender_back_after_a_week_changes_nothing_that_is_later(add, follow, states):
    add(*(line(str(n), state="now", time=at(7 * 24 * 60)) for n in range(3)))
    follow()

    add(*(line(str(n), state="a week ago", time=at(n)) for n in range(5)))
    follow()

    assert states() == {("one", str(n)): "now" if n < 3 else "a week ago" for n in range(5)}


NO_TIME = {
    "no-offset": "2026-03-04T10:00:00",
    "a-date": "2026-03-04",
    "a-day-that-is-not": "2026-02-30T10:00:00Z",
    "words": "yesterday",
    "a-word-postgresql-knows": "now",
    "the-end-of-time": "infinity",
    "nothing": "",
    "a-number": 1772618400,
    "null": None,
    "a-list": ["2026-03-04T10:00:00Z"],
}


@pytest.mark.parametrize("given", NO_TIME.values(), ids=NO_TIME.keys())
def test_a_time_that_cannot_be_read_is_none_and_the_arrival_is_not_put_in_its_place(add, follow, table, given):
    add(line(time=given))

    follow()

    assert table() == [("one", "1", None, None, {"id": "1", "time": given}, 1)]


# Following the log


def test_a_time_to_the_nanosecond_is_read(add, follow, table):
    # As Beacon writes it. PostgreSQL keeps it to the nearest microsecond.
    add(line(time="2026-03-04T10:15:02.523636925Z"))

    follow()

    assert [row[3] for row in table()] == [datetime(2026, 3, 4, 10, 15, 2, 523637, tzinfo=UTC)]


def test_what_was_read_is_not_read_again(add, follow, owner, table):
    add(line("1"), line("2"))
    follow()
    assert owner.execute("SELECT read_to FROM follower").fetchone() == (2,)
    owner.execute("DELETE FROM records")

    follow()
    assert table() == []

    add(line("3"))
    follow()
    assert [row[1] for row in table()] == ["3"]


def test_more_lines_than_are_read_at_a_time(add, follow, table):
    count = 3 * records.BATCH + 1
    add(*(line(str(n)) for n in range(count)))

    follow()

    assert len(table()) == count


def test_a_line_that_was_given_its_id_first_and_arrives_last_is_not_passed_over(
    add, follow, receiver_role, states, monkeypatch, capsys
):
    monkeypatch.setattr(records, "SAY_AFTER", 0.2)
    monkeypatch.setattr(records, "SAY_EVERY", 0.2)
    add(line("before", state=0))
    follow()

    following = threading.Thread(target=follow)
    with receiver_role.transaction():
        receiver_role.execute("INSERT INTO log (sender, line) VALUES ('one', %s)", (line("slow", state=1),))
        add(line("quick", state=2))
        following.start()
        following.join(1)
        # It waits, and what it waits for can be seen.
        assert following.is_alive()
        assert states() == {("one", "before"): 0}
    following.join(10)

    assert not following.is_alive()
    assert states() == {("one", "before"): 0, ("one", "slow"): 1, ("one", "quick"): 2}
    said = capsys.readouterr().err
    waits = re.findall(r"waiting, \d+ s so far: process (\d+) \((\w+)\) has not finished adding to the log", said)
    assert len(waits) >= 2
    assert set(waits) == {(str(receiver_role.info.backend_pid), "halyard_cloud_receiver")}
    assert "going on, after" in said


def test_a_request_that_was_given_up_leaves_a_gap_and_stops_nothing(add, follow, receiver_role, states):
    add(line("1", state=1))
    with receiver_role.transaction(force_rollback=True):
        receiver_role.execute("INSERT INTO log (sender, line) VALUES ('one', 'given up')")
    add(line("2", state=2))

    follow()

    assert states() == {("one", "1"): 1, ("one", "2"): 2}


def test_no_line_is_lost_where_many_are_added_at_once(add, follow, states):
    add(sender="one")
    writers, requests = 4, 60

    def write(writer):
        chance = random.Random(writer)
        with psycopg.connect(os.environ["HALYARD_CLOUD_RECEIVER_DATABASE_URL"]) as conn:
            for n in range(requests):
                for part in "ab":
                    conn.execute(
                        "INSERT INTO log (sender, line) VALUES ('one', %s)", (line(f"{writer}-{n}-{part}", state=n),)
                    )
                    time.sleep(chance.random() / 500)
                conn.commit()

    threads = [threading.Thread(target=write, args=(n,)) for n in range(writers)]
    for thread in threads:
        thread.start()
    while any(thread.is_alive() for thread in threads):
        follow()
    follow()

    assert len(states()) == writers * requests * 2


def test_the_follower_waits_while_the_table_is_built_again_and_says_so(
    add, follow, owner, states, monkeypatch, capsys
):
    monkeypatch.setattr(records, "SAY_AFTER", 0.2)
    add(line("1", state=1))
    following = threading.Thread(target=follow)

    with owner.transaction():
        records.rebuild(owner)
        following.start()
        following.join(1)
        assert following.is_alive()
    following.join(10)

    assert not following.is_alive()
    assert states() == {("one", "1"): 1}
    assert "waiting, 0 s so far: the table is being built again" in capsys.readouterr().err


def test_the_program_follows_what_the_receiver_keeps(client, make_sender, table):
    identity, secret = make_sender()
    program = subprocess.Popen(
        [sys.executable, "-c", "import sys; from halyard_cloud.cli import main; sys.exit(main())", "follow"],
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert program.stderr.readline() == "halyard-cloud: following the log\n"
        body = line("1", kind="running", time=at(0)) + b"\n" + line("2", kind="exited", time=at(1)) + b"\n"
        answer = client.post("/v1/records", content=body, headers={"Authorization": f"Bearer {identity}.{secret}"})
        assert answer.json() == {"sender": identity, "kept": 2}

        end = time.monotonic() + 10
        while len(table()) < 2 and time.monotonic() < end:
            time.sleep(0.05)
        assert [row[:3] for row in table()] == [(identity, "1", "running"), (identity, "2", "exited")]
        assert program.poll() is None
    finally:
        program.terminate()
        program.communicate(timeout=10)


# Building it again


def test_building_it_again_gives_the_same_table(add, follow, owner, table, unreadable):
    chance = random.Random(20260304)
    expected, no_records = {}, []
    log_id = 0
    for _ in range(12):
        for sender in ("one", "two", "three"):
            lines = []
            for _ in range(chance.randrange(60)):
                log_id += 1
                if chance.random() < 0.1:
                    lines.append(chance.choice(list(NOT_RECORDS.values())))
                    no_records.append((log_id, sender))
                    continue
                id, minutes = str(chance.randrange(80)), chance.choice([None, *range(12)])
                record = {"id": id, "kind": chance.choice(["running", "from-later"]), "state": log_id}
                if minutes is not None:
                    record["time"] = at(minutes)
                lines.append(json.dumps(record).encode())
                # The latest time stays, and of those with the same time the first.
                rank = (-1 if minutes is None else minutes, -log_id)
                if (sender, id) not in expected or rank > expected[sender, id][0]:
                    expected[sender, id] = (rank, record)
            add(*lines, sender=sender)
        follow()

    followed = table()
    assert {(row[0], row[1]): row[4] for row in followed} == {key: record for key, (_, record) in expected.items()}
    assert len(followed) > 200
    assert unreadable() == no_records

    # Built again over what is there, over what somebody spoiled, and over nothing.
    for spoil in ("SELECT", "UPDATE records SET kind = 'spoiled', time = 'infinity'", "TRUNCATE records, unreadable"):
        owner.execute(spoil)
        assert cli.main(["rebuild"]) == 0
        assert table() == followed
        assert unreadable() == no_records


def test_it_is_built_as_far_as_the_follower_has_read(add, follow, states, capsys):
    add(line("1", state=1))
    follow()
    add(line("2", state=2))

    assert cli.main(["rebuild"]) == 0
    assert states() == {("one", "1"): 1}
    assert capsys.readouterr().err == "Built the table again from the log, up to line 1. Records: 1.\n"

    follow()
    assert states() == {("one", "1"): 1, ("one", "2"): 2}


def test_a_sender_that_is_left_out_stays_out_until_it_is_put_back(add, follow, states, log, capsys):
    add(line("1", state="a"), sender="one")
    add(line("1", state="b"), sender="two")
    follow()

    assert cli.main(["rebuild", "--leave-out", "two"]) == 0
    assert states() == {("one", "1"): "a"}
    assert "Left out: two, all its lines\n" in capsys.readouterr().err

    # The next building remembers it, and so does the follower.
    add(line("2", state="c"), sender="two")
    follow()
    assert cli.main(["rebuild"]) == 0
    assert states() == {("one", "1"): "a"}
    assert "Left out: two, all its lines\n" in capsys.readouterr().err
    assert len(log()) == 3

    assert cli.main(["rebuild", "--put-back", "two"]) == 0
    assert states() == {("one", "1"): "a", ("two", "1"): "b", ("two", "2"): "c"}
    assert "Left out" not in capsys.readouterr().err


def test_some_of_a_senders_lines_are_left_out_and_the_state_before_them_is_back(add, follow, states, capsys):
    add(line("1", state="right", time=at(1)), sender="one")
    add(line("1", state="other", time=at(1)), sender="two")
    add(line("1", state="wrong", time=at(2)), line("2", state="wrong"), line("3", state="right"), sender="one")
    follow()

    assert cli.main(["rebuild", "--leave-out", "one:2-4"]) == 0

    # Line 2 is another sender's, and stays.
    assert states() == {("one", "1"): "right", ("two", "1"): "other", ("one", "3"): "right"}
    assert "Left out: one, lines 2 to 4\n" in capsys.readouterr().err


@pytest.mark.parametrize("arguments", [["--put-back", "one"], ["--put-back", "one:1-1"], ["--leave-out", "nobody"]])
def test_a_building_that_fails_changes_nothing(add, follow, owner, table, capsys, arguments):
    add(line("1"), line("2"))
    follow()
    before = table()

    assert cli.main(["rebuild", "--leave-out", "one:2-2", *arguments]) == 1

    assert capsys.readouterr().err.startswith("halyard-cloud: ")
    assert table() == before
    assert owner.execute("SELECT count(*) FROM left_out").fetchone() == (0,)


@pytest.mark.parametrize("lines", ["one:", "one:3", "one:3-2", "one:a-b", "one:-1-2", "one:1-2-3"])
def test_lines_that_are_badly_written_are_refused(lines):
    with pytest.raises(SystemExit) as end:
        cli.main(["rebuild", "--leave-out", lines])
    assert end.value.code == 2


# What the status command says


def test_the_status_of_each_sender(add, put_sender, follow, owner, capsys):
    add(line("1", time=at(1)), line("1", time=at(2)), line("2"), b"no record", b"nor this", sender="one")
    add(line("1", time="yesterday"), b"left out, and so not read", sender="another-sender")
    put_sender("silent", "a secret")
    owner.execute("INSERT INTO left_out (sender, lines) VALUES ('another-sender', '[7,7]')")
    owner.execute("UPDATE log SET arrived_at = '2026-03-04T13:15:02.9+03:00'::timestamptz - (id % 5) * interval '1 day'")
    owner.execute("UPDATE senders SET name = 'a web server' WHERE identity = 'one'")
    follow()
    # Not read yet: it is in the count of lines and in no other.
    add(b"no record, and arrived since", sender="another-sender")
    owner.execute("UPDATE log SET arrived_at = '2026-03-05T00:00:00Z' WHERE id = 8")
    capsys.readouterr()

    assert cli.main(["status"]) == 0

    assert capsys.readouterr().out == (
        "SENDER          LINES  RECORDS  UNREADABLE  NO TIME  LAST ARRIVAL          NAME\n"
        "another-sender      3        1           0        1  2026-03-05T00:00:00Z  put by a test\n"
        "one                 5        2           2        1  2026-03-04T10:15:02Z  a web server\n"
        "silent              0        0           0        0  never                 put by a test\n"
        "\n"
        "Nothing has arrived yet from these. What to look at is in docs/tokens.md:\n"
        "  silent  put by a test\n"
    )


def test_the_status_names_no_sender_again_where_all_have_sent(add, follow, capsys):
    add(b"no record")
    follow()
    capsys.readouterr()

    assert cli.main(["status"]) == 0

    assert [line.split()[0] for line in capsys.readouterr().out.splitlines()] == ["SENDER", "one"]


# What the follower may do


NOT_ALLOWED = {
    "add-to-the-log": "INSERT INTO log (sender, line) VALUES ('one', '')",
    "change-a-line": "UPDATE log SET line = ''",
    "remove-a-line": "DELETE FROM log",
    "read-a-digest": "SELECT secret_sha256 FROM senders",
    "read-the-senders": "SELECT identity FROM senders",
    "remove-a-record": "DELETE FROM records",
    "forget-a-line-that-is-no-record": "DELETE FROM unreadable",
    "empty-the-table": "TRUNCATE records",
    "leave-a-line-out": "INSERT INTO left_out (sender, lines) VALUES ('one', '(,)')",
    "put-a-line-back": "DELETE FROM left_out",
    "forget-how-far-it-read": "DELETE FROM follower",
    "make-a-table": "CREATE TABLE other (line bytea)",
}


@pytest.mark.parametrize("statement", NOT_ALLOWED.values(), ids=NOT_ALLOWED.keys())
def test_the_followers_role_may_do_nothing_else(add, follower_role, statement):
    add(line("1"))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        follower_role.execute(statement)


@pytest.mark.parametrize("name", ["records", "unreadable", "left_out", "follower", "steps"])
def test_the_receivers_role_cannot_reach_what_is_made_from_the_log(receiver_role, name):
    for statement in (f"SELECT * FROM {name}", f"INSERT INTO {name} DEFAULT VALUES", f"DELETE FROM {name}"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            receiver_role.execute(statement)
