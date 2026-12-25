"""Compose projects of the tests' own, which leave nothing behind.

They stand beside a developer's own install and never touch it: other names,
other ports, other volumes, and an image of their own.
"""

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).parent.parent
IMAGE = "halyard-cloud-test"


class Project:
    def __init__(self, name, passwords):
        self.name = name
        self.env = {
            **os.environ,
            "COMPOSE_PROJECT_NAME": name,
            "COMPOSE_FILE": f"{ROOT}/compose.yaml{os.pathsep}{ROOT}/tests/compose.yaml",
            **passwords,
        }

    def run(self, *command):
        done = subprocess.run(command, cwd=ROOT, env=self.env, capture_output=True, text=True, timeout=600)
        assert done.returncode == 0, done.stdout + done.stderr
        return done

    def compose(self, *arguments):
        return self.run("docker", "compose", *arguments).stdout.strip()

    def port(self, service, port):
        """Where a service's port is on this machine, as host:port."""
        return self.compose("port", service, str(port))

    def left(self):
        """What there is of this project in Docker."""
        own = ("--filter", f"label=com.docker.compose.project={self.name}", "--format")
        return [
            *self.run("docker", "ps", "-a", *own, "container {{.Names}}").stdout.splitlines(),
            *self.run("docker", "volume", "ls", *own, "volume {{.Name}}").stdout.splitlines(),
            *self.run("docker", "network", "ls", *own, "network {{.Name}}").stdout.splitlines(),
            *self.run("docker", "image", "ls", "--format", "image {{.Repository}}", IMAGE).stdout.splitlines(),
        ]

    def take_down(self):
        """Remove all there is of this project, and what its containers held."""
        # The profile too: a command that was cut short is a container as well.
        self.compose("--profile", "*", "down", "--volumes", "--remove-orphans", "--timeout", "1")
        if self.run("docker", "image", "ls", "-q", IMAGE).stdout:
            self.run("docker", "image", "rm", "--force", IMAGE)
