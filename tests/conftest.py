"""The tests run against a real PostgreSQL: the one compose.yaml brings up.

They make a database of their own on it, so nothing a developer keeps in the
development database is touched. The receiver is always run as the receiver's
role, the follower as the follower's and the commands as the owner, as they are
meant to be.
"""

import hashlib

import psycopg
import pytest
from fastapi.testclient import TestClient

from halyard_cloud import cli, database, receiver, records

# What compose.yaml gives it: the address, and the passwords for development.
SERVER = "127.0.0.1:54320"
OWNER = f"postgresql://halyard_cloud:halyard_cloud@{SERVER}/"
RECEIVER = f"postgresql://halyard_cloud_receiver:halyard_cloud_receiver@{SERVER}/"
FOLLOWER = f"postgresql://halyard_cloud_follower:halyard_cloud_follower@{SERVER}/"
DATABASE = "halyard_cloud_test"
PASSWORDS = {database.RECEIVER: "halyard_cloud_receiver", database.FOLLOWER: "halyard_cloud_follower"}


@pytest.fixture(scope="session")
def server():
    """The server, as the owner, who may make databases and roles there."""
    try:
        server = psycopg.connect(OWNER + "halyard_cloud", autocommit=True, connect_timeout=5)
    except psycopg.OperationalError:
        pytest.exit(f"PostgreSQL does not answer at {SERVER}. Start it with: docker compose up -d --wait db", 1)
    with server:
        yield server


@pytest.fixture(scope="session")
def own_database(server):
    """The tests' own database, made anew, and set up."""
    server.execute(f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE)")
    server.execute(f"CREATE DATABASE {DATABASE}")
    with psycopg.connect(OWNER + DATABASE) as conn:
        database.set_up(conn, PASSWORDS)
    yield
    server.execute(f"DROP DATABASE {DATABASE} WITH (FORCE)")


@pytest.fixture(autouse=True)
def owner(own_database, monkeypatch):
    """The owner's connection, on empty tables, with the programs pointed at them."""
    monkeypatch.setenv(cli.OWNER_URL, OWNER + DATABASE)
    monkeypatch.setenv(receiver.RECEIVER_URL, RECEIVER + DATABASE)
    monkeypatch.setenv(records.FOLLOWER_URL, FOLLOWER + DATABASE)
    for role, variable in cli.PASSWORDS.items():
        monkeypatch.setenv(variable, PASSWORDS[role])
    with psycopg.connect(OWNER + DATABASE, autocommit=True) as conn:
        conn.execute("TRUNCATE log, senders, records, unreadable, left_out RESTART IDENTITY")
        conn.execute("UPDATE follower SET read_to = 0")
        yield conn


@pytest.fixture
def receiver_role(owner):
    """A connection as the receiver's role, to try what that role may do."""
    with psycopg.connect(RECEIVER + DATABASE, autocommit=True) as conn:
        yield conn


@pytest.fixture
def follower_role(owner):
    """A connection as the follower's role, which is what the follower has."""
    with psycopg.connect(FOLLOWER + DATABASE, autocommit=True) as conn:
        yield conn


@pytest.fixture
def client(owner):
    """The receiver, started and stopped as a server starts and stops it."""
    with TestClient(receiver.app) as client:
        yield client


@pytest.fixture
def make_sender(owner, capsys):
    """Makes a sender with the command and gives back its identity and secret."""

    def make(kind="beacon", name="a web server"):
        capsys.readouterr()
        assert cli.main(["make-sender", kind, name]) == 0
        identity, _, secret = capsys.readouterr().out.strip().partition(".")
        return identity, secret

    return make


@pytest.fixture
def put_sender(owner):
    """Puts a sender in the table as it is, for a token the command would not make."""

    def put(identity, secret):
        owner.execute(
            "INSERT INTO senders (identity, secret_sha256, kind, name) VALUES (%s, %s, 'beacon', 'put by a test')",
            (identity, hashlib.sha256(secret.encode()).digest()),
        )

    return put


@pytest.fixture
def log(owner):
    """Reads the log: the sender and the line of each row, in the order they were added."""

    def read():
        return owner.execute("SELECT sender, line FROM log ORDER BY id").fetchall()

    return read


@pytest.fixture
def table(owner):
    """Reads the table Cloud reads from, whole, in an order of its own."""

    def read():
        return owner.execute(
            "SELECT sender, id, kind, time, record, log_id FROM records ORDER BY sender, id"
        ).fetchall()

    return read
