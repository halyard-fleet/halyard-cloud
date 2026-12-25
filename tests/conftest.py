"""The tests run against a real PostgreSQL, in a Compose project of their own.

It is brought up from compose.yaml when the first test needs it, on a port that
is free, and removed after the last. The receiver is always run as the
receiver's role, the follower as the follower's and the commands as the owner,
as they are meant to be.
"""

import hashlib
import itertools
import subprocess

import psycopg
import pytest
from fastapi.testclient import TestClient
from project import Project

from halyard_cloud import cli, database, receiver, records, screen

# On this server a role's password is its name.
OWNER = "halyard_cloud"
PASSWORDS = {role: role for role in cli.PASSWORDS}
DATABASE = "halyard_cloud_test"

SERVER = Project(
    "halyard-cloud-test",
    {"HALYARD_CLOUD_OWNER_PASSWORD": OWNER, **{cli.PASSWORDS[role]: PASSWORDS[role] for role in PASSWORDS}},
)


@pytest.fixture(scope="session")
def address():
    """Gives the address of a database on the tests' own server, for a role."""
    if subprocess.run(["docker", "info"], capture_output=True).returncode != 0:
        pytest.exit("The tests need Docker, and it does not answer.", 1)
    SERVER.take_down()  # What a run that was cut short left.
    try:
        SERVER.compose("up", "--detach", "--wait", "db")
        at = SERVER.port("db", 5432)
        yield lambda role, name=DATABASE: f"postgresql://{role}:{role}@{at}/{name}"
    finally:
        SERVER.take_down()


@pytest.fixture(scope="session")
def server(address):
    """The server, as the owner, who may make databases and roles there."""
    with psycopg.connect(address(OWNER, "halyard_cloud"), autocommit=True) as server:
        yield server


@pytest.fixture(scope="session")
def own_database(server, address):
    """The database most tests use, set up."""
    server.execute(f"CREATE DATABASE {DATABASE}")
    with psycopg.connect(address(OWNER)) as conn:
        database.set_up(conn, PASSWORDS)


@pytest.fixture(autouse=True)
def owner(own_database, address, monkeypatch):
    """The owner's connection, on empty tables, with the programs pointed at them."""
    monkeypatch.setenv(cli.OWNER_URL, address(OWNER))
    monkeypatch.setenv(receiver.RECEIVER_URL, address(database.RECEIVER))
    monkeypatch.setenv(records.FOLLOWER_URL, address(database.FOLLOWER))
    monkeypatch.setenv(screen.SCREEN_URL, address(database.SCREEN))
    for role, variable in cli.PASSWORDS.items():
        monkeypatch.setenv(variable, PASSWORDS[role])
    with psycopg.connect(address(OWNER), autocommit=True) as conn:
        conn.execute("TRUNCATE log, senders, records, unreadable, left_out RESTART IDENTITY")
        conn.execute("UPDATE follower SET read_to = 0")
        yield conn


@pytest.fixture
def receiver_role(owner, address):
    """A connection as the receiver's role, to try what that role may do."""
    with psycopg.connect(address(database.RECEIVER), autocommit=True) as conn:
        yield conn


@pytest.fixture
def follower_role(owner, address):
    """A connection as the follower's role, which is what the follower has."""
    with psycopg.connect(address(database.FOLLOWER), autocommit=True) as conn:
        yield conn


@pytest.fixture
def client(owner):
    """The receiver, started and stopped as a server starts and stops it."""
    with TestClient(receiver.app) as client:
        yield client


@pytest.fixture
def make_sender(owner, capsys):
    """Makes a sender with the command and gives back its identity and secret."""

    numbers = itertools.count(1)

    def make(kind="beacon", name=None):
        capsys.readouterr()
        assert cli.main(["make-sender", kind, name or f"web server {next(numbers)}"]) == 0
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
