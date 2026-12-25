"""The screen: what its two pages show, whatever a record says, and that its role
can do no more than read them."""

import json
import re
from html import unescape

import psycopg
import pytest
from fastapi.testclient import TestClient

from halyard_cloud import records, screen


@pytest.fixture
def add(owner, put_sender, follower_role):
    """Adds lines to the log, from a sender that is made when it is first named, and follows it."""
    known = set()

    def add(*lines, sender="one"):
        if sender not in known:
            put_sender(sender, "a secret")
            known.add(sender)
        for line in lines:
            line = json.dumps({"id": f"made-{add.count}", **line}) if isinstance(line, dict) else line
            add.count += 1
            owner.execute("INSERT INTO log (sender, line) VALUES (%s, %s)", (sender, line.encode()))
        records.catch_up(follower_role)

    add.count = 0
    return add


@pytest.fixture
def browser(owner):
    with TestClient(screen.app, base_url="http://127.0.0.1:8766") as browser:
        yield browser


@pytest.fixture
def page(browser):
    """Reads a page: its text around the tables, and the rows of each table as their cells' text."""

    def read(path):
        answer = browser.get(path)
        assert answer.status_code == 200, answer.text
        text = lambda html: " ".join(unescape(re.sub("<[^>]*>", " ", html)).split())
        body = answer.text[answer.text.index("<body>") :]
        tables = [
            [
                [text(cell) for cell in re.findall("<t[hd][^>]*>(.*?)</t[hd]>", row, re.S)]
                for row in re.findall("<tr>(.*?)</tr>", table, re.S)
            ]
            for table in re.findall("<table>(.*?)</table>", body, re.S)
        ]
        return text(re.sub("<table>.*?</table>", " ", body, flags=re.S)), tables

    return read


def version(image, revision=None):
    return {"image": image, "image_id": "sha256:0", **({"revision": revision} if revision else {})}


REPORT = {
    "kind": "running",
    "time": "2026-03-04T10:20:00.004Z",
    "server": "acme-prod-1",
    "environment": "prod",
    "services": [
        {
            "service": "shop/jobs",
            "version": version("shop_jobs:2026.03.01"),
            "state": "exited",
            "exit_code": 137,
        },
        {
            "service": "shop/api",
            "version": version("shop_api:2026.03.04", "3f2a9c1d7b6e4a50819c2d3e4f5a6b7c8d9e0f12"),
            "state": "running",
            "health": "healthy",
            "since": "2026-03-04T13:15:02.523636925+03:00",
        },
    ],
}


# The first page


def test_every_sender_is_there_with_what_the_status_says(add, put_sender, owner, page, browser):
    add({"time": "2026-03-04T10:00:00Z"}, {"time": "yesterday"}, "no record", sender="one")
    put_sender("silent", "a secret")
    owner.execute("INSERT INTO senders VALUES ('laptop', %s, 'fleet', 'a developer''s machine')", (bytes(32),))
    owner.execute("UPDATE log SET arrived_at = '2026-03-04T13:15:02.9+03:00'")

    _, [table] = page("/")

    assert table == [
        ["Name", "Sender", "Lines", "Records", "Unreadable", "No time", "Last arrival"],
        ["a developer's machine", "laptop", "0", "0", "0", "0", "nothing yet"],
        ["put by a test", "one", "3", "2", "1", "1", "2026-03-04 10:15:02"],
        ["put by a test", "silent", "0", "0", "0", "0", "nothing yet"],
    ]
    # What Fleet sends is not settled, so its senders have no page.
    assert re.findall('href="(/senders/[^"]*)"', browser.get("/").text) == ["/senders/one", "/senders/silent"]


def test_where_there_is_no_sender_it_says_how_to_make_one(page):
    said, tables = page("/")
    assert "There is no sender yet." in said and "docs/tokens.md" in said and tables == []


# The second page


def test_what_runs_is_the_latest_report_as_it_was_reported(add, page):
    older = {**REPORT, "time": "2026-03-04T10:15:00Z", "server": "an-older-name", "services": []}
    # The older one arrives last, and a deployment follows the latest.
    later = {"kind": "deployed", "time": "2026-03-04T10:21:00Z", "service": "shop/api", "version": version("shop_api:9")}
    add(REPORT, older, later)

    said, [runs, _] = page("/senders/one")

    assert "acme-prod-1 (prod), as Beacon reported it at 2026-03-04 10:20:00." in said
    assert "an-older-name" not in said
    assert runs == [
        ["Service", "Version", "State", "Last started"],
        ["shop/api", "shop_api:2026.03.04 3f2a9c1d7b6e", "running, healthy", "2026-03-04 10:15:02"],
        ["shop/jobs", "shop_jobs:2026.03.01", "exited (137)", ""],
    ]


def test_what_happened_is_in_order_of_time_and_holds_no_report(add, page):
    jobs = {"service": "shop/jobs", "version": version("shop_jobs:1")}
    add(
        REPORT,
        {"kind": "exited", "time": "2026-03-04T09:58:00Z", **jobs, "exit_code": 0},
        {
            "kind": "deployed",
            "time": "2026-03-04T10:15:02.412Z",
            "service": "shop/api",
            "before": version("shop_api:1", "a1b2c3d4e5f60718293a"),
            "version": version("shop_api:2", "3f2a9c1d7b6e4a50819c"),
        },
        {"kind": "unhealthy", "time": "2026-03-04T10:30:00Z", **jobs, "inferred": True},
        {"kind": "gap", "time": "2026-03-04T08:00:00Z", "from": "2026-03-04T07:30:00Z"},
        # A kind Cloud does not know, one that says no kind, and one with no time.
        {"kind": "something-new", "time": "2026-03-04T07:00:00Z", "of": "a later Beacon"},
        {"time": "2026-03-04T06:00:00Z"},
        {"kind": "healthy", **jobs},
    )

    _, [_, happened] = page("/senders/one")

    assert happened == [
        ["Time", "What", "Service", "More"],
        ["2026-03-04 10:30:00", "unhealthy", "shop/jobs", "shop_jobs:1 worked out afterwards"],
        ["2026-03-04 10:15:02", "deployed", "shop/api", "shop_api:1 a1b2c3d4e5f6 → shop_api:2 3f2a9c1d7b6e"],
        ["2026-03-04 09:58:00", "exited", "shop/jobs", "shop_jobs:1 exit code 0"],
        ["2026-03-04 08:00:00", "gap", "", "from 2026-03-04 07:30:00 until then"],
        ["2026-03-04 07:00:00", "something-new", "", ""],
        ["2026-03-04 06:00:00", "not said", "", ""],
        ["not known", "healthy", "shop/jobs", "shop_jobs:1"],
    ]


def test_it_shows_the_latest_and_says_so_where_there_are_more(add, page, monkeypatch):
    monkeypatch.setattr(screen, "EVENTS_MOST", 2)
    add({"kind": "exited", "time": "2026-03-04T10:00:00Z"})
    assert "These are the latest" not in page("/senders/one")[0]
    add(*({"kind": "exited", "time": f"2026-03-04T10:0{minute}:00Z"} for minute in (3, 1, 2)))

    said, [happened] = page("/senders/one")

    assert "These are the latest 2." in said
    assert [row[0] for row in happened[1:]] == ["2026-03-04 10:03:00", "2026-03-04 10:02:00"]


def test_a_sender_that_has_sent_nothing_has_a_page_that_says_so(put_sender, page):
    put_sender("silent", "a secret")
    said, tables = page("/senders/silent")
    assert "Beacon has not reported yet" in said and "Nothing yet." in said and tables == []


def test_each_page_holds_its_own_sender_only(add, page):
    add({**REPORT, "server": "the-first"}, {"kind": "exited", "service": "first/api"}, sender="one")
    add({**REPORT, "server": "the-second"}, {"kind": "exited", "service": "second/api"}, sender="two")

    for sender, its, other in (("one", "first", "second"), ("two", "second", "first")):
        said, tables = page(f"/senders/{sender}")
        assert f"the-{its}" in said and f"the-{other}" not in said
        assert f"{its}/api" in str(tables) and f"{other}/api" not in str(tables)


def test_what_a_page_is_drawn_with_comes_from_here(put_sender, browser):
    put_sender("one", "a secret")
    for path in ("/", "/senders/one", "/senders/nobody"):
        html = browser.get(path).text
        assert "://" not in html and "<script" not in html
        drawn_with = set(re.findall('(?:href|src)="(/static/[^"]*)"', html))
        assert drawn_with == {"/static/halyard.svg", "/static/screen.css"}
    for file, kind in {"/static/halyard.svg": "image/svg+xml", "/static/screen.css": "text/css"}.items():
        answer = browser.get(file)
        assert answer.status_code == 200 and answer.headers["Content-Type"].startswith(kind)


@pytest.mark.parametrize(
    "service, look",
    [
        ({"state": "running"}, "good"),
        ({"state": "running", "health": "healthy"}, "good"),
        ({"state": "running", "health": "unhealthy"}, "bad"),
        ({"state": "running", "health": "starting"}, "new"),
        ({"state": "exited", "exit_code": 137, "health": "healthy"}, "bad"),
        # It ended as it should.
        ({"state": "exited", "exit_code": 0}, "quiet"),
        ({"state": "of-a-later-beacon"}, "quiet"),
    ],
)
def test_what_is_not_well_looks_it(add, browser, service, look):
    add({"kind": "running", "services": [service]})
    assert re.findall('class="dot ([^"]*)"', browser.get("/senders/one").text) == [look]


@pytest.mark.parametrize(
    "path",
    [
        "/senders/nobody",
        "/senders/laptop",
        "/senders/one%00",
        "/senders/",
        "/docs",
        "/openapi.json",
        "/static/",
        "/static/%2e%2e/screen.py",
    ],
)
def test_there_is_no_other_page(owner, browser, put_sender, path):
    put_sender("one", "a secret")
    owner.execute("INSERT INTO senders VALUES ('laptop', %s, 'fleet', 'x')", (bytes(32),))
    assert browser.get(path).status_code == 404


# What a record says is untrusted

MARKUP = "<script>alert(1)</script>\"'><b>&amp;"


def test_what_a_record_says_is_text_wherever_it_is_shown(owner, add, browser, page):
    odd = {"image": MARKUP, "revision": "<b>&"}
    service = {"version": odd, **dict.fromkeys(("service", "state", "health", "exit_code", "since"), MARKUP)}
    add(
        {"kind": "running", "server": MARKUP, "environment": MARKUP, "services": [service]},
        {"kind": MARKUP, "service": MARKUP, "before": odd, "version": odd, "exit_code": MARKUP, "from": MARKUP},
    )
    owner.execute("UPDATE senders SET name = %s", (MARKUP,))

    for path in ("/", "/senders/one"):
        html = browser.get(path).text
        assert "<script" not in html and "<b>" not in html
    said, [runs, happened] = page("/senders/one")
    assert MARKUP in said
    assert runs[1][0] == happened[1][1] == happened[1][2] == MARKUP


BIG = "9" * 5000

ODD = {
    "services-is-text": '{"id":"1","kind":"running","services":"none"}',
    "services-is-an-object": '{"id":"1","kind":"running","services":{"a":1}}',
    "services-hold-anything": '{"id":"1","kind":"running","services":[1,null,"x",[],{"service":{"a":[1]},"version":"x"}]}',
    "a-server-that-is-a-list": '{"id":"1","kind":"running","server":[1],"environment":{"a":1}}',
    "a-number-of-5000-digits": f'{{"id":"1","kind":"running","server":{BIG},"services":[{{"exit_code":{BIG}}}]}}',
    "an-event-with-such-a-number": f'{{"id":"1","kind":"exited","exit_code":{BIG},"service":{BIG}}}',
    "an-event-of-other-things": '{"id":"1","kind":["x"],"service":{"a":1},"version":[1],"before":"x","from":5,"inferred":"no"}',
    "past-the-last-year": '{"id":"1","kind":"exited","time":"9999-12-31T23:59:59-12:00","from":"9999-12-31T23:59:59-12:00"}',
    "before-the-first-year": '{"id":"1","kind":"exited","time":"0001-01-01T00:00:00+12:00","from":"0001-01-01T00:00:00+12:00"}',
    "a-time-with-no-offset": '{"id":"1","kind":"running","services":[{"since":"2026-03-04T10:00:00"}]}',
}


@pytest.mark.parametrize("line", ODD.values(), ids=ODD)
def test_a_record_that_is_not_as_expected_takes_no_page_away(add, page, line):
    add(line, {"kind": "deployed", "time": "2026-03-04T10:00:00Z", "service": "shop/api"})
    _, [table] = page("/")
    assert table[1][:3] == ["put by a test", "one", "2"]
    _, tables = page("/senders/one")
    assert ["2026-03-04 10:00:00", "deployed", "shop/api", ""] in tables[-1]


# Who may see it, and what its role may do


@pytest.mark.parametrize(
    "host, code",
    [
        ("127.0.0.1:8766", 200),
        ("localhost:8766", 200),
        ("localhost", 200),
        ("example.com", 400),
        ("example.com:8766", 400),
        ("127.0.0.1.example.com", 400),
    ],
)
def test_it_answers_to_this_machines_own_names_only(browser, host, code):
    assert browser.get("/", headers={"Host": host}).status_code == code


def test_it_does_not_start_without_the_database(owner, monkeypatch):
    monkeypatch.delenv(screen.SCREEN_URL)
    with pytest.raises(RuntimeError, match=screen.SCREEN_URL), TestClient(screen.app):
        pass


NOT_ALLOWED = {
    "read-a-line": "SELECT line FROM log",
    "read-the-log-whole": "SELECT * FROM log",
    "read-a-digest": "SELECT secret_sha256 FROM senders",
    "read-what-is-left-out": "SELECT * FROM left_out",
    "read-how-far-the-follower-is": "SELECT * FROM follower",
    "make-a-sender": "INSERT INTO senders VALUES ('x', '', 'beacon', 'x')",
    "rename-a-sender": "UPDATE senders SET name = 'x'",
    "add-to-the-log": "INSERT INTO log (sender, line) VALUES ('one', '')",
    "change-a-record": "UPDATE records SET kind = 'x'",
    "remove-a-record": "DELETE FROM records",
    "note-an-unreadable-line": "INSERT INTO unreadable VALUES (1, 'one')",
    "make-a-table": "CREATE TABLE mine (x int)",
}


@pytest.mark.parametrize("statement", NOT_ALLOWED.values(), ids=NOT_ALLOWED)
def test_its_role_reads_what_the_pages_show_and_does_nothing_else(owner, address, statement):
    with psycopg.connect(address("halyard_cloud_screen"), autocommit=True) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(statement)
