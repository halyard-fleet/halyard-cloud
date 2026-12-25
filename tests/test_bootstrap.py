"""`make bootstrap-up`: one command, from whatever is there to a Cloud that runs.

An install of the tests' own is made for each state, in containers, and used as
one is used: a sender is made, sends, and is seen in the status. A branch that
changes the schema puts the schema as it was before into tests/earlier, and the
upgrade from it is shown here.
"""

import os
import subprocess
import time
from pathlib import Path

import httpx2
import psycopg
import pytest
from test_setup import EARLIER, fill

ROOT = Path(__file__).parent.parent
# Passwords as a person might choose them, and not the ones for development.
OWNER, RECEIVER, FOLLOWER = "o'w@n:e/r", 'r%40 $HOME "x"', "f#o\\l=l&o"


class Install:
    def __init__(self):
        self.env = {
            **os.environ,
            "COMPOSE_PROJECT_NAME": "halyard-cloud-test",
            "COMPOSE_FILE": f"{ROOT}/compose.yaml{os.pathsep}{ROOT}/tests/compose.yaml",
            "HALYARD_CLOUD_OWNER_PASSWORD": OWNER,
            "HALYARD_CLOUD_RECEIVER_PASSWORD": RECEIVER,
            "HALYARD_CLOUD_FOLLOWER_PASSWORD": FOLLOWER,
        }

    def run(self, *command):
        done = subprocess.run(command, cwd=ROOT, env=self.env, capture_output=True, text=True, timeout=300)
        assert done.returncode == 0, done.stdout + done.stderr
        return done

    def compose(self, *arguments):
        return self.run("docker", "compose", *arguments).stdout.strip()

    def make(self, target):
        done = self.run("make", target)
        return done.stdout + done.stderr

    def owner(self):
        address = self.compose("port", "db", "5432")
        host, port = address.split(":")
        return psycopg.connect(
            host=host, port=port, user="halyard_cloud", password=OWNER, dbname="halyard_cloud", autocommit=True
        )

    def send(self, token, *lines):
        return httpx2.post(
            f"http://{self.compose('port', 'receiver', '8765')}/v1/records",
            content=b"\n".join(lines),
            headers={"Authorization": f"Bearer {token}"},
        ).json()

    def status(self):
        """The status, once the follower has read what there is: each sender's three counts."""
        with self.owner() as conn:
            end = time.monotonic() + 15
            while conn.execute("SELECT max(id) > (SELECT read_to FROM follower) FROM log").fetchone()[0]:
                assert time.monotonic() < end, "the follower does not read the log"
                time.sleep(0.1)
        table = [line.split() for line in self.run("make", "status").stdout.splitlines()]
        assert table[0][:4] == ["SENDER", "LINES", "RECORDS", "UNREADABLE"]
        return {row[0]: tuple(map(int, row[1:4])) for row in table[1:]}

    def containers(self):
        """Which containers run, and since when."""
        ids = self.compose("ps", "-q").split()
        return set(self.run("docker", "inspect", "-f", "{{.Id}} {{.State.StartedAt}}", *ids).stdout.splitlines())


@pytest.fixture
def install():
    install = Install()
    install.compose("down", "-v", "-t", "1")
    yield install
    install.compose("down", "-v", "-t", "1")


def make_sender(install):
    token = install.compose("run", "--rm", "-T", "cloud", "make-sender", "beacon", "a web server")
    return token, token.partition(".")[0]


@pytest.mark.parametrize("before", sorted(file.name for file in EARLIER.iterdir()))
def test_an_install_from_before_is_brought_up_to_date(install, before):
    install.compose("up", "-d", "--wait", "db")
    with install.owner() as conn:
        # Each role with the password it had, which is not the one it is to have.
        conn.execute("CREATE ROLE halyard_cloud_receiver LOGIN PASSWORD 'an earlier one'")
        if before != "1-receiver.sql":
            conn.execute("CREATE ROLE halyard_cloud_follower LOGIN PASSWORD 'an earlier one'")
        conn.execute((EARLIER / before).read_text())
        fill(conn)

    install.make("bootstrap-up")

    # What it held is there and has been read, and it takes more.
    token, identity = make_sender(install)
    assert install.send(token, b'{"id":"1"}') == {"sender": identity, "kept": 1}
    assert install.status() == {"one": (5, 2, 2), identity: (1, 1, 0)}


def test_from_nothing_and_again_and_the_fast_one(install):
    said = install.make("bootstrap-up")
    assert "made the role halyard_cloud_receiver" in said
    assert install.status() == {}

    # It takes what a sender sends, and nothing else had to be run first.
    token, identity = make_sender(install)
    assert install.send(token, b'{"id":"1"}', b"no record", b'{"id":"2"}') == {"sender": identity, "kept": 3}
    assert install.status() == {identity: (3, 2, 1)}

    # A second time it finds nothing to do, and the receiver is not even started again.
    receiver = install.compose("ps", "-q", "receiver")
    running = install.containers()
    said = install.make("bootstrap-up")
    assert "The database is up to date." in said
    assert "halyard-cloud: " not in said
    assert {each for each in running if receiver in each} <= install.containers()
    assert install.status() == {identity: (3, 2, 1)}

    # The fast one starts it where it is stopped or gone, and sets nothing up.
    for count, take_down in enumerate(("stop", "down"), start=4):
        install.compose(take_down)
        assert "The database is up to date." not in install.make("boot-up-fast")
        assert install.send(token, b'{"id":"%d"}' % count) == {"sender": identity, "kept": 1}
        assert install.status() == {identity: (count, count - 1, 1)}
    # What runs is left as it is.
    running = install.containers()
    install.make("boot-up-fast")
    assert install.containers() == running

    logs = install.compose("logs")
    for secret in (OWNER, RECEIVER, FOLLOWER, token.partition(".")[2]):
        assert secret not in logs
