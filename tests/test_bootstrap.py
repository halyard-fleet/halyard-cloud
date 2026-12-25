"""`make bootstrap-up`: one command, from whatever is there to a Cloud that runs.

An install of the tests' own is made for each state, in containers, and used as
one is used: a sender is made, sends, and is seen in the status. A branch that
changes the schema puts the schema as it was before into tests/earlier, and the
upgrade from it is shown here.
"""

import contextlib
import json
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time

import httpx2
import psycopg
import pytest
from project import ROOT, Project
from test_setup import EARLIER, fill

# Passwords as a person might choose them, and not the ones for development.
OWNER, RECEIVER, FOLLOWER, SCREEN = "o'w@n:e/r", 'r%40 $HOME "x"', "f#o\\l=l&o", "s c%r=e#e?n"

# Ports that no `make dev-api` or `make dev-screen` of a developer's own can have.
PORTS = ("port=0", "screen_port=0")


class Install(Project):
    def __init__(self):
        super().__init__(
            "halyard-cloud-test-install",
            {
                "HALYARD_CLOUD_OWNER_PASSWORD": OWNER,
                "HALYARD_CLOUD_RECEIVER_PASSWORD": RECEIVER,
                "HALYARD_CLOUD_FOLLOWER_PASSWORD": FOLLOWER,
                "HALYARD_CLOUD_SCREEN_PASSWORD": SCREEN,
            },
        )

    def make(self, target):
        done = self.run("make", target, *PORTS)
        return done.stdout + done.stderr

    def owner(self):
        host, port = self.port("db", 5432).split(":")
        return psycopg.connect(
            host=host,
            port=port,
            user="halyard_cloud",
            password=self.env["HALYARD_CLOUD_OWNER_PASSWORD"],
            dbname="halyard_cloud",
            autocommit=True,
        )

    def send(self, token, *lines):
        return httpx2.post(
            f"http://{self.port('receiver', 8765)}/v1/records",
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
        said, _, _ = self.run("make", "status").stdout.partition("\n\n")
        table = [line.split() for line in said.splitlines()]
        assert table[0][:4] == ["SENDER", "LINES", "RECORDS", "UNREADABLE"]
        return {row[0]: tuple(map(int, row[1:4])) for row in table[1:]}

    def containers(self):
        """Which containers run, and since when."""
        ids = self.compose("ps", "-q").split()
        return set(self.run("docker", "inspect", "-f", "{{.Id}} {{.State.StartedAt}}", *ids).stdout.splitlines())


@pytest.fixture
def install():
    install = Install()
    install.take_down()  # What a run that was cut short left.
    try:
        yield install
    finally:
        install.take_down()


def make_sender(install):
    token = install.compose("run", "--rm", "-T", "cloud", "make-sender", "beacon", "a web server")
    return token, token.partition(".")[0]


@pytest.mark.parametrize("before", sorted(file.name for file in EARLIER.iterdir()))
def test_an_install_from_before_is_brought_up_to_date(install, before):
    # Each role with the password it had, which is not the one it is to have.
    install.env["HALYARD_CLOUD_OWNER_PASSWORD"] = "an earlier one"
    install.compose("up", "-d", "--wait", "db")
    with install.owner() as conn:
        conn.execute("CREATE ROLE halyard_cloud_receiver LOGIN PASSWORD 'an earlier one'")
        if before != "1-receiver.sql":
            conn.execute("CREATE ROLE halyard_cloud_follower LOGIN PASSWORD 'an earlier one'")
        conn.execute((EARLIER / before).read_text())
        fill(conn)

    install.env["HALYARD_CLOUD_OWNER_PASSWORD"] = OWNER
    install.make("bootstrap-up")

    # What it held is there and has been read, and it takes more.
    token, identity = make_sender(install)
    assert install.send(token, b'{"id":"1"}') == {"sender": identity, "kept": 1}
    assert install.status() == {"one": (5, 2, 2), identity: (1, 1, 0)}
    # The screen, which is new to it, shows what was there.
    assert "exited" in httpx2.get(f"http://{install.port('screen', 8766)}/senders/one").text


def test_from_nothing_and_again_and_the_fast_one(install):
    said = install.make("bootstrap-up")
    assert "made the role halyard_cloud_receiver" in said
    assert install.status() == {}
    # It says where the screen is, and it is there.
    [url] = re.findall(r"^The screen is at (http://127.0.0.1:\d+)$", said, re.MULTILINE)
    assert "There is no sender yet." in httpx2.get(url).text
    assert httpx2.get(f"{url}/static/screen.css").status_code == 200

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
        assert "The database is up to date." not in install.make("bootstrap-up-fast")
        assert install.send(token, b'{"id":"%d"}' % count) == {"sender": identity, "kept": 1}
        assert install.status() == {identity: (count, count - 1, 1)}
    # What runs is left as it is.
    running = install.containers()
    install.make("bootstrap-up-fast")
    assert install.containers() == running

    logs = install.compose("logs")
    for secret in (OWNER, RECEIVER, FOLLOWER, SCREEN, token.partition(".")[2]):
        assert secret not in logs


class FromCheckout:
    """`make dev-api` or `make dev-screen`, run in a checkout as it is in a terminal."""

    def __init__(self, target, checkout, env, ports, path):
        self.output = checkout.parent / f"{target}.txt"
        self.url = f"http://127.0.0.1:{ports[target]}{path}"
        with self.output.open("w") as output:
            # In a process group of its own, as in a terminal, where Ctrl-C reaches all of it.
            self.process = subprocess.Popen(
                ["make", target, f"port={ports['dev-api']}", f"screen_port={ports['dev-screen']}"],
                cwd=checkout,
                env=env,
                stdout=output,
                stderr=output,
                start_new_session=True,
            )

    def answer(self):
        """What it answers to a plain request, or nothing where nothing answers."""
        try:
            return httpx2.get(self.url).text
        except httpx2.TransportError:
            return ""

    def wait_for(self, words):
        end = time.monotonic() + 60
        while words not in self.answer():
            assert time.monotonic() < end and self.process.poll() is None, self.output.read_text()
            time.sleep(0.1)

    def press_ctrl_c(self):
        os.killpg(self.process.pid, signal.SIGINT)
        self.process.wait(timeout=15)
        assert self.answer() == ""

    def end(self):
        if self.process.poll() is None:
            os.killpg(self.process.pid, signal.SIGKILL)
            self.process.wait()


def free_ports(count):
    with contextlib.ExitStack() as stack:
        taken = [stack.enter_context(socket.socket()) for _ in range(count)]
        for each in taken:
            each.bind(("127.0.0.1", 0))
        return [each.getsockname()[1] for each in taken]


def test_the_receiver_and_the_screen_from_a_checkout(tmp_path, install):
    install.make("bootstrap-up")
    token, identity = make_sender(install)
    containers = {service: install.compose("ps", "-q", service) for service in ("receiver", "screen")}
    install.compose("stop")

    # A checkout to change the code of, with the passwords in its .env and nowhere else.
    checkout = tmp_path / "checkout"
    shutil.copytree(ROOT, checkout, ignore=shutil.ignore_patterns(".*", "__pycache__", "tests"))
    shutil.copy(ROOT / ".python-version", checkout)
    (checkout / ".env").write_text(
        f'HALYARD_CLOUD_OWNER_PASSWORD="{OWNER}"\n'
        f"HALYARD_CLOUD_RECEIVER_PASSWORD='{RECEIVER}'\n"
        f"HALYARD_CLOUD_FOLLOWER_PASSWORD='{FOLLOWER}'\n"
        f"HALYARD_CLOUD_SCREEN_PASSWORD='{SCREEN}'\n"
    )
    env = {name: value for name, value in install.env.items() if not name.startswith("HALYARD_CLOUD_")}
    env["COMPOSE_FILE"] = f"{checkout}/compose.yaml{os.pathsep}{ROOT}/tests/compose.yaml"
    ports = dict(zip(("dev-api", "dev-screen"), free_ports(2)))

    def change(file, old, new):
        code = checkout / "src/halyard_cloud" / file
        assert old in code.read_text()
        code.write_text(code.read_text().replace(old, new))

    def running():
        return set(install.compose("ps", "--services").split())

    def make(target):
        """What a target says on each of its two outputs, given the ports that are in use."""
        given = (f"port={ports['dev-api']}", f"screen_port={ports['dev-screen']}")
        done = subprocess.run(["make", target, *given], cwd=ROOT, env=install.env, capture_output=True, text=True)
        return done.returncode, done.stdout, done.stderr.splitlines()

    def refused(target, by):
        """It says in one line, beside make's own, what runs and how to go on, and begins nothing."""
        before = install.containers()
        code, out, (line, makes_own) = make(target)
        assert code != 0 and out == "" and makes_own.startswith("make: ***")
        assert line == f"make {by} is running. End it with Ctrl-C, then run make {target} again."
        assert install.containers() == before

    everything = set(install.compose("config", "--services").split())
    started = []
    try:
        api = FromCheckout("dev-api", checkout, env, ports, "/v1/records")
        started.append(api)
        # It answers there, and to another method than this it would answer more.
        api.wait_for("Method Not Allowed")
        # It is there in the container's place, with all the rest, and what it takes gets into the table.
        assert running() == everything - {"receiver"}
        sent = httpx2.post(api.url, content=b'{"id":"1"}', headers={"Authorization": f"Bearer {token}"})
        assert sent.json() == {"sender": identity, "kept": 1}
        assert install.status() == {identity: (1, 1, 0)}
        for target in ("bootstrap-up", "bootstrap-up-fast", "dev-api"):
            refused(target, by="dev-api")

        # The screen beside it: neither brings back the container the other is there in place of.
        screen = FromCheckout("dev-screen", checkout, env, ports, "/")
        started.append(screen)
        screen.wait_for(identity)
        assert running() == everything - {"receiver", "screen"}
        refused("dev-screen", by="dev-screen")

        # It is the checkout's code, and a change of it is there without a new start.
        # Each starts again at a change of either file, and may not see one that is
        # made while it does, so both are made at once.
        post = '@app.post("/v1/records")'
        change("receiver.py", post, f'@app.get("/v1/records")\ndef changed():\n    return "changed"\n\n\n{post}')
        change("screen.py", "Every time is in UTC.", "changed too")
        api.wait_for("changed")
        screen.wait_for("changed too")

        api.press_ctrl_c()
        for target in ("bootstrap-up", "bootstrap-up-fast"):
            refused(target, by="dev-screen")
        screen.press_ctrl_c()
    finally:
        for each in started:
            each.end()

    # The ones in containers are brought back, and are the ones they were.
    install.make("bootstrap-up-fast")
    assert {service: install.compose("ps", "-q", service) for service in containers} == containers
    assert install.send(token, b'{"id":"2"}') == {"sender": identity, "kept": 1}

    for each in started:
        for secret in (OWNER, RECEIVER, FOLLOWER, SCREEN, token.partition(".")[2]):
            assert secret not in each.output.read_text()


def test_a_sender_is_made_and_its_token_renewed(tmp_path, install):
    def make(*arguments):
        done = subprocess.run(["make", *arguments], cwd=ROOT, env=install.env, capture_output=True, text=True)
        return done.returncode, done.stdout + done.stderr

    install.make("bootstrap-up")
    # A name and a path that a shell would take apart.
    name, file = 'the "web" server\'s; echo no', tmp_path / "a folder's" / "web server.token"
    sender = ("sender", "kind=beacon", f"name={name}", f"file={file}")

    # Where the token has nowhere to go, no sender is made.
    code, said = make(*sender)
    assert code != 0 and install.status() == {}, said
    file.parent.mkdir()
    file.write_text("something else")
    code, said = make(*sender)
    assert code != 0 and "is there already" in said and install.status() == {}
    assert file.read_text() == "something else"
    file.unlink()

    code, said = make(*sender)
    assert code == 0, said
    token = file.read_text().removesuffix("\n")
    identity, _, secret = token.partition(".")
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    assert f"Made the sender {identity}." in said and secret not in said
    # It says what comes next.
    assert str(file) in said and "docs/tokens.md" in said and "make status" in said
    assert f"  {identity}  {name}\n" in make("status")[1].partition("Nothing has arrived yet")[2]
    assert install.send(token, b'{"id":"1"}') == {"sender": identity, "kept": 1}
    assert "Nothing has arrived yet" not in make("status")[1]

    # The same once more makes no second one, and leaves no empty file.
    again = tmp_path / "again.token"
    code, said = make("sender", "kind=beacon", f"name={name}", f"file={again}")
    assert code != 0 and f"make renew-token sender={identity} file=PATH" in said
    assert not again.exists()

    code, said = make("renew-token", f"sender={identity}", f"file={again}")
    assert code == 0, said
    new = again.read_text().removesuffix("\n")
    assert stat.S_IMODE(again.stat().st_mode) == 0o600
    assert new.partition(".")[0] == identity and new.partition(".")[2] not in said
    assert install.send(token, b'{"id":"2"}') == {"error": "the token is refused"}
    assert install.send(new, b'{"id":"2"}') == {"sender": identity, "kept": 1}
    assert install.status() == {identity: (2, 2, 0)}

    # One that was never used can go, and this one cannot.
    unused = tmp_path / "unused.token"
    assert make("sender", "kind=fleet", "name=unused", f"file={unused}")[0] == 0
    code, said = make("remove-sender", f"sender={unused.read_text().partition('.')[0]}")
    assert code == 0, said
    code, said = make("remove-sender", f"sender={identity}")
    assert code != 0 and "has sent lines, so it is not removed" in said
    assert install.status() == {identity: (2, 2, 0)}


@pytest.mark.parametrize(
    "given",
    [
        ("sender", "kind=beacon", "name=a web server"),
        ("sender", "kind=beacon", "file=x"),
        ("sender", "name=a web server", "file=x"),
        ("renew-token", "file=x"),
        ("renew-token", "sender=x"),
        ("remove-sender",),
    ],
)
def test_a_command_that_misses_something_says_what_it_takes(tmp_path, given):
    shutil.copy(ROOT / "Makefile", tmp_path)
    env = {name: value for name, value in os.environ.items() if name not in ("kind", "name", "file", "sender")}
    done = subprocess.run(["make", *given], cwd=tmp_path, env=env, capture_output=True, text=True)

    assert done.returncode != 0
    assert f"Give all of these: make {given[0]} " in done.stderr
    assert [each.name for each in tmp_path.iterdir()] == ["Makefile"]


def test_docker_keeps_no_log_of_what_a_command_prints(install):
    # It may be a token.
    config = json.loads(install.compose("--profile", "*", "config", "--format", "json"))
    assert config["services"]["cloud"]["logging"] == {"driver": "none"}


def test_all_data_is_in_a_volume_with_a_name(install):
    install.make("bootstrap-up")

    services = {}
    for container in install.compose("ps", "-a", "-q").split():
        [about] = json.loads(install.run("docker", "inspect", container).stdout)
        volumes = {each["Destination"]: each["Name"] for each in about["Mounts"] if each["Type"] == "volume"}
        services[about["Config"]["Labels"]["com.docker.compose.service"]] = volumes
        # Every path the image keeps data in is one of them.
        assert set(about["Config"]["Volumes"] or {}) <= set(volumes)
    assert services == {
        "db": {"/var/lib/postgresql": "halyard-cloud-test-install_db"},
        "receiver": {},
        "follower": {},
        "screen": {},
    }


def test_nothing_is_left_behind_where_a_test_fails(tmp_path, install):
    (tmp_path / "test_red.py").write_text(
        "from test_bootstrap import install\n"
        "\n"
        "def test_red(install):\n"
        "    install.make('bootstrap-up')\n"
        "    print('there was:', install.left())\n"
        "    assert False, 'red on purpose'\n"
    )
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", str(tmp_path)],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": f"{ROOT}/tests"},
        capture_output=True,
        text=True,
    )

    assert done.returncode == 1 and "red on purpose" in done.stdout, done.stdout + done.stderr
    [there_was] = re.findall(r"^there was: (.*)$", done.stdout, re.MULTILINE)
    for what in ("container", "volume", "network", "image"):
        assert f"'{what} halyard-cloud-test" in there_was
    assert install.left() == []


@pytest.fixture
def elsewhere(tmp_path):
    """A checkout in a folder of another name, with its settings in .env and none in the environment."""
    folder = tmp_path / "another-name"
    folder.mkdir()
    shutil.copy(ROOT / "compose.yaml", folder)
    env = {name: value for name, value in os.environ.items() if not name.startswith(("HALYARD_CLOUD_", "COMPOSE_"))}
    (folder / ".env").write_text(
        (ROOT / "development.env").read_text() + "HALYARD_CLOUD_PYTHON_IMAGE=registry.example.com/python:pinned\n"
    )

    def compose(*arguments):
        return subprocess.run(["docker", "compose", *arguments], cwd=folder, env=env, capture_output=True, text=True)

    return compose


def test_a_checkout_in_another_folder_is_the_same_install(elsewhere):
    done = elsewhere("--profile", "*", "config", "--format", "json")
    assert done.returncode == 0, done.stderr
    config = json.loads(done.stdout)

    assert config["name"] == "halyard-cloud"
    assert config["volumes"] == {"db": {"name": "halyard-cloud_db"}}
    # And the Python it is made from is the one its .env names.
    assert config["services"]["cloud"]["build"]["args"] == {
        "HALYARD_CLOUD_PYTHON_IMAGE": "registry.example.com/python:pinned"
    }


@pytest.mark.parametrize("missing", ["OWNER", "RECEIVER", "FOLLOWER", "SCREEN"])
@pytest.mark.parametrize("target", ["bootstrap-up", "bootstrap-up-fast", "dev-api", "dev-screen"])
def test_nothing_is_done_without_the_passwords(tmp_path, install, target, missing):
    # A checkout with no .env, where a developer's own has one.
    for name in ("compose.yaml", "Makefile"):
        shutil.copy(ROOT / name, tmp_path)
    variable = f"HALYARD_CLOUD_{missing}_PASSWORD"
    env = {**install.env, "COMPOSE_FILE": f"{tmp_path}/compose.yaml{os.pathsep}{ROOT}/tests/compose.yaml"}
    del env[variable]

    done = subprocess.run(["make", target, *PORTS], cwd=tmp_path, env=env, capture_output=True, text=True)

    assert done.returncode != 0
    # It ends with the line to add, whole, as development.env has it.
    said, _, line = done.stderr.partition(" is missing a value: add this line to .env, with a password of your own")
    assert said.endswith(f"required variable {variable}")
    line = line.splitlines()[0].partition(" unless it is for development: ")[2]
    assert line.startswith(f"{variable}=") and line in (ROOT / "development.env").read_text().splitlines()
    assert install.left() == []


def test_the_tests_run_on_the_python_the_image_is_made_from():
    [image] = re.findall(r"^ARG HALYARD_CLOUD_PYTHON_IMAGE=python:([\d.]+)-slim$", (ROOT / "Dockerfile").read_text(), re.M)
    pinned = (ROOT / ".python-version").read_text().splitlines()[-1]
    assert image == pinned == f"{sys.version_info.major}.{sys.version_info.minor}"
