"""POST /v1/records: what is kept, what is answered, and what is refused."""

import logging
import traceback

import psycopg
import pytest
from fastapi.testclient import TestClient

from halyard_cloud import receiver
from halyard_cloud.receiver import REQUEST_MOST

REFUSED = 'Bearer error="invalid_token"'


def post(client, token, body=b""):
    return client.post(
        "/v1/records",
        content=body,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/x-ndjson"},
    )


# What is kept


def test_every_line_goes_into_the_log_in_the_order_it_came(client, make_sender, log, owner):
    identity, secret = make_sender()
    lines = [b'{"id":"1","kind":"deployed"}', b'{"id":"2","kind":"running"}', b'{"id":"3","kind":"exited"}']

    answer = post(client, f"{identity}.{secret}", b"\n".join(lines) + b"\n")

    assert answer.status_code == 200
    assert answer.headers["content-type"] == "application/json"
    assert answer.json() == {"sender": identity, "kept": 3}
    assert log() == [(identity, line) for line in lines]
    # They arrived together, a moment ago by the database's own clock.
    assert owner.execute(
        "SELECT count(DISTINCT arrived_at), bool_and(arrived_at BETWEEN now() - interval '1 minute' AND now()) FROM log"
    ).fetchone() == (1, True)


def test_a_line_is_kept_as_it_came(client, make_sender, log):
    identity, secret = make_sender()
    lines = [
        b'  { "b" : 1,   "a" : 1.50,"a":2 }  ',  # its spaces, its order, a key twice
        b'{"text":"\\u00e9 and \xc3\xa9"}',  # escapes are not rewritten
        b'{"id":"line ends as on another system"}\r',
    ]

    answer = post(client, f"{identity}.{secret}", b"\n".join(lines) + b"\n")

    assert answer.json() == {"sender": identity, "kept": 3}
    assert log() == [(identity, line) for line in lines]


def test_a_line_cloud_cannot_read_is_kept_and_does_not_stop_the_rest(client, make_sender, log):
    identity, secret = make_sender()
    lines = [
        b'{"id":"before"}',
        b"this is not JSON",
        b'{"id":"cut short',
        b"\xff\xfe not text in any encoding \x00\x01",
        b"[1, 2, 3]",
        b'"a string, not an object"',
        b'{"id":"after"}',
    ]

    answer = post(client, f"{identity}.{secret}", b"\n".join(lines) + b"\n")

    assert answer.status_code == 200
    assert answer.json() == {"sender": identity, "kept": 7}
    assert log() == [(identity, line) for line in lines]


def test_a_field_or_a_kind_cloud_does_not_know_is_kept(client, make_sender, log):
    identity, secret = make_sender()
    line = b'{"v":99,"id":"1","kind":"a-kind-from-later","new_field":{"deep":[1,{"er":null}]}}'

    answer = post(client, f"{identity}.{secret}", line + b"\n")

    assert answer.json() == {"sender": identity, "kept": 1}
    assert log() == [(identity, line)]


def test_the_last_line_needs_no_line_end(client, make_sender, log):
    identity, secret = make_sender()

    answer = post(client, f"{identity}.{secret}", b'{"id":"1"}\n{"id":"2"}')

    assert answer.json() == {"sender": identity, "kept": 2}
    assert log() == [(identity, b'{"id":"1"}'), (identity, b'{"id":"2"}')]


def test_a_line_with_nothing_on_it_is_not_a_line(client, make_sender, log):
    identity, secret = make_sender()

    answer = post(client, f"{identity}.{secret}", b'\n\n{"id":"1"}\n   \n\r\n\t\n{"id":"2"}\n\n')

    assert answer.json() == {"sender": identity, "kept": 2}
    assert log() == [(identity, b'{"id":"1"}'), (identity, b'{"id":"2"}')]


def test_a_line_that_comes_twice_is_in_the_log_twice(client, make_sender, log):
    identity, secret = make_sender()
    line = b'{"id":"1","kind":"deployed"}'

    assert post(client, f"{identity}.{secret}", line + b"\n" + line + b"\n").json()["kept"] == 2
    assert post(client, f"{identity}.{secret}", line + b"\n").json()["kept"] == 1

    assert log() == [(identity, line)] * 3


def test_each_line_is_kept_under_the_sender_whose_token_carried_it(client, make_sender, log):
    server, server_secret = make_sender("beacon", "a web server")
    laptop, laptop_secret = make_sender("fleet", "a developer's machine")

    first = post(client, f"{server}.{server_secret}", b'{"id":"1"}\n')
    second = post(client, f"{laptop}.{laptop_secret}", b'{"id":"1"}\n{"id":"2"}\n')

    assert first.json() == {"sender": server, "kept": 1}
    assert second.json() == {"sender": laptop, "kept": 2}
    assert log() == [(server, b'{"id":"1"}'), (laptop, b'{"id":"1"}'), (laptop, b'{"id":"2"}')]


# A check


@pytest.mark.parametrize("body", [b"", b"\n", b"\n\n  \r\n"], ids=["empty", "one-line-end", "only-space"])
def test_a_request_with_no_lines_is_a_check(client, make_sender, log, body):
    identity, secret = make_sender()

    answer = post(client, f"{identity}.{secret}", body)

    assert answer.status_code == 200
    assert answer.json() == {"sender": identity, "kept": 0}
    assert log() == []


def test_a_check_with_a_refused_token_is_refused(client, make_sender):
    identity, secret = make_sender()

    answer = post(client, f"{identity}.not-{secret}")

    assert answer.status_code == 401
    assert answer.headers["www-authenticate"] == REFUSED


# How much


def test_a_request_of_one_mebibyte_is_kept(client, make_sender, log):
    identity, secret = make_sender()
    line = b'{"pad":"' + b"x" * (REQUEST_MOST - 11) + b'"}'
    body = line + b"\n"
    assert len(body) == REQUEST_MOST

    answer = post(client, f"{identity}.{secret}", body)

    assert answer.json() == {"sender": identity, "kept": 1}
    assert log() == [(identity, line)]


def test_a_request_of_more_is_refused_whole(client, make_sender, log):
    identity, secret = make_sender()
    body = b'{"id":"1"}\n' + b"x" * (REQUEST_MOST - 10)
    assert len(body) == REQUEST_MOST + 1

    answer = post(client, f"{identity}.{secret}", body)

    assert answer.status_code == 413
    assert log() == []


def test_a_request_that_does_not_say_its_length_is_measured_too(client, make_sender, log):
    identity, secret = make_sender()

    def pieces():
        yield b'{"id":"1"}\n'
        for _ in range(17):
            yield b"x" * (1 << 16)

    answer = client.post("/v1/records", content=pieces(), headers={"Authorization": f"Bearer {identity}.{secret}"})

    assert "content-length" not in answer.request.headers
    assert answer.status_code == 413
    assert log() == []


def test_many_short_lines_are_all_kept(client, make_sender, owner):
    identity, secret = make_sender()
    body = b"".join(b'{"id":"%d"}\n' % n for n in range(20_000))

    answer = post(client, f"{identity}.{secret}", body)

    assert answer.json() == {"sender": identity, "kept": 20_000}
    assert owner.execute(
        "SELECT count(*), min(line), max(id) - min(id) + 1 FROM log WHERE sender = %s", (identity,)
    ).fetchone() == (20_000, b'{"id":"0"}', 20_000)


def test_every_answer_fits_in_four_kibibytes(client, put_sender):
    identity, secret = "I" * 64, "s" * 512
    put_sender(identity, secret)

    answers = [
        post(client, f"{identity}.{secret}", b'{"id":"1"}\n' * 50_000),
        post(client, f"{identity}.{secret}"),
        post(client, f"{identity}.wrong"),
        post(client, f"{identity}.{secret}", b"x" * (REQUEST_MOST + 1)),
        client.get("/v1/records"),
        client.get("/"),
    ]

    assert [answer.status_code for answer in answers] == [200, 200, 401, 413, 405, 404]
    assert answers[0].json() == {"sender": identity, "kept": 50_000}
    for answer in answers:
        assert len(answer.content) <= 4096


# Who is refused


REFUSALS = {
    "a-wrong-secret": "Bearer {identity}.{secret}x",
    "a-secret-cut-short": "Bearer {identity}.{short}",
    "an-identity-nobody-has": "Bearer nobody.{secret}",
    "another-senders-identity": "Bearer {other}.{secret}",
    "no-dot": "Bearer {identity}",
    "no-secret": "Bearer {identity}.",
    "no-identity": "Bearer .{secret}",
    "the-secret-alone": "Bearer {secret}",
    "no-token": "Bearer",
    "nothing": "",
    "another-scheme": "Basic {identity}.{secret}",
    "no-scheme": "{identity}.{secret}",
    "a-space-in-the-secret": "Bearer {identity}.{secret} more",
    "an-identity-of-65": "Bearer " + "a" * 65 + ".{secret}",
    "an-identity-with-a-slash": "Bearer be/acon.{secret}",
    "an-identity-that-is-not-ascii": "Bearer b\u00e9acon.{secret}",
}


@pytest.mark.parametrize("header", REFUSALS.values(), ids=REFUSALS.keys())
def test_a_refused_token_is_answered_401_and_nothing_is_kept(client, make_sender, log, header):
    identity, secret = make_sender()
    other, _ = make_sender()
    header = header.format(identity=identity, secret=secret, short=secret[:-1], other=other)

    answer = client.post("/v1/records", content=b'{"id":"1"}\n', headers={"Authorization": header.encode()})

    assert answer.status_code == 401
    assert answer.headers["www-authenticate"] == REFUSED
    assert secret not in answer.text
    assert log() == []


def test_a_request_with_no_authorization_is_refused_the_same_way(client, make_sender, log):
    make_sender()

    answer = client.post("/v1/records", content=b'{"id":"1"}\n')

    assert answer.status_code == 401
    assert answer.headers["www-authenticate"] == REFUSED
    assert log() == []


def test_a_secret_longer_than_512_is_refused_even_where_its_digest_is_known(client, put_sender, log):
    put_sender("long", "s" * 513)

    answer = post(client, "long." + "s" * 513, b'{"id":"1"}\n')

    assert answer.status_code == 401
    assert answer.headers["www-authenticate"] == REFUSED
    assert log() == []


@pytest.mark.parametrize("secret", ["a secret", "a\tsecret"], ids=["space", "tab"])
def test_a_secret_with_a_space_is_refused_even_where_its_digest_is_known(client, put_sender, log, secret):
    put_sender("spaced", secret)

    answer = post(client, f"spaced.{secret}", b'{"id":"1"}\n')

    assert answer.status_code == 401
    assert answer.headers["www-authenticate"] == REFUSED
    assert log() == []


def test_the_longest_identity_and_secret_are_taken(client, put_sender, log):
    identity, secret = "Aa0_-" + "z" * 59, "s" * 512
    put_sender(identity, secret)

    answer = post(client, f"{identity}.{secret}", b'{"id":"1"}\n')

    assert answer.json() == {"sender": identity, "kept": 1}
    assert log() == [(identity, b'{"id":"1"}')]


def test_a_token_is_cut_at_its_first_dot(client, put_sender, log):
    put_sender("dotted", "a.secret.with.dots")

    answer = post(client, "dotted.a.secret.with.dots", b'{"id":"1"}\n')

    assert answer.json() == {"sender": "dotted", "kept": 1}
    assert post(client, "dotted.a.secret", b'{"id":"2"}\n').status_code == 401
    assert log() == [("dotted", b'{"id":"1"}')]


def test_the_scheme_is_read_in_any_case(client, make_sender):
    identity, secret = make_sender()

    answer = client.post("/v1/records", headers={"Authorization": f"bearer {identity}.{secret}"})

    assert answer.json() == {"sender": identity, "kept": 0}


# All or none, and the token in no words


def test_a_request_that_fails_keeps_none_of_its_lines(client, make_sender, log, owner):
    identity, secret = make_sender()
    body = b'{"id":"1"}\n{"id":"2"}\nthe database refuses this line\n{"id":"3"}\n'
    owner.execute(
        "CREATE FUNCTION refuse_line() RETURNS trigger LANGUAGE plpgsql AS"
        " $$ BEGIN RAISE EXCEPTION 'refused, for a test'; END $$"
    )
    owner.execute(
        "CREATE TRIGGER refuse_marked_line BEFORE INSERT ON log FOR EACH ROW"
        " WHEN (NEW.line = 'the database refuses this line'::bytea) EXECUTE FUNCTION refuse_line()"
    )
    try:
        # What a server would write down about the failure does not hold the secret.
        with pytest.raises(psycopg.Error) as failure:
            post(client, f"{identity}.{secret}", body)
        assert secret not in "".join(traceback.format_exception(failure.value))
        assert log() == []

        # What the sender is told is "anything else": not 200, so the lines come again.
        with TestClient(receiver.app, raise_server_exceptions=False) as quiet:
            answer = post(quiet, f"{identity}.{secret}", body)
        assert answer.status_code == 500
        assert secret not in answer.text
        assert len(answer.content) <= 4096
        assert log() == []
    finally:
        owner.execute("DROP TRIGGER refuse_marked_line ON log")
        owner.execute("DROP FUNCTION refuse_line()")

    # With the refusal gone the same lines are kept, all of them.
    assert post(client, f"{identity}.{secret}", body).json() == {"sender": identity, "kept": 4}


def test_the_token_is_in_no_log_and_no_answer(client, make_sender, caplog):
    caplog.set_level(logging.DEBUG)
    identity, secret = make_sender()

    answers = [
        post(client, f"{identity}.{secret}", b'{"id":"1"}\n'),
        post(client, f"{identity}.{secret}"),
        post(client, f"{identity}.{secret}x", b'{"id":"1"}\n'),
        post(client, f"nobody.{secret}", b'{"id":"1"}\n'),
        post(client, f"{identity}.{secret}", b"x" * (REQUEST_MOST + 1)),
    ]

    assert [answer.status_code for answer in answers] == [200, 200, 401, 401, 413]
    for answer in answers:
        assert secret not in answer.text
        assert secret not in str(answer.headers)
    assert secret not in caplog.text


# One address


@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE", "PATCH"])
def test_the_address_takes_post_and_nothing_else(client, make_sender, log, method):
    identity, secret = make_sender()

    answer = client.request(
        method, "/v1/records", content=b'{"id":"1"}\n', headers={"Authorization": f"Bearer {identity}.{secret}"}
    )

    assert answer.status_code == 405
    assert log() == []


@pytest.mark.parametrize("path", ["/", "/v1", "/v1/records/", "/v2/records", "/docs", "/redoc", "/openapi.json"])
def test_there_is_no_other_address(client, make_sender, log, path):
    identity, secret = make_sender()

    answer = client.post(
        path, content=b'{"id":"1"}\n', headers={"Authorization": f"Bearer {identity}.{secret}"}, follow_redirects=False
    )

    assert answer.status_code == 404
    assert log() == []


def test_the_receiver_does_not_start_without_an_address(monkeypatch):
    monkeypatch.delenv(receiver.RECEIVER_URL)
    with pytest.raises(RuntimeError, match=receiver.RECEIVER_URL):
        with TestClient(receiver.app):
            pass
