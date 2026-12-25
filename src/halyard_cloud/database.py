"""Bringing the database to what this version of Cloud needs, from whatever it is.

It has three parts, and all of it happens in the caller's one transaction:

- The roles of the programs. One that is missing is made, and one that does not get in with
  the password it is given gets that password.
- The tables, in numbered steps: the files in schema/ whose names start with a
  number. A step is applied once, in order, and never changed after it is on a
  development branch; a change to a table is a new step. Databases made before
  the steps were numbered have what 1 and 2 make, so those two alone also have
  to do no harm where it is there.
- What each role may do, in schema/rights.sql, which is said anew each time.
"""

import re
from importlib import resources

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from halyard_cloud import records

RECEIVER = "halyard_cloud_receiver"
FOLLOWER = "halyard_cloud_follower"
SCREEN = "halyard_cloud_screen"

_SCHEMA = resources.files("halyard_cloud").joinpath("schema")
_RIGHTS = _SCHEMA.joinpath("rights.sql").read_text()


def steps() -> list[tuple[int, str]]:
    """The numbered steps, in order: each one's number and its file's name."""
    names = [file.name for file in _SCHEMA.iterdir()]
    return sorted((int(name.split("-")[0]), name) for name in names if re.fullmatch(r"\d+-.*\.sql", name))


def set_up(conn: psycopg.Connection, passwords: dict[str, str]) -> list[str]:
    """Bring the database up to date, and say what was done: nothing, where it was already."""
    done = [what for role, password in passwords.items() if (what := _role(conn, role, password))]

    conn.execute(
        "CREATE TABLE IF NOT EXISTS steps"
        " (step integer PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
    )
    applied = {step for (step,) in conn.execute("SELECT step FROM steps")}
    missing = [(step, name) for step, name in steps() if step not in applied]
    for step, name in missing:
        conn.execute(_SCHEMA.joinpath(name).read_text())
        conn.execute("INSERT INTO steps (step) VALUES (%s)", (step,))
        done.append(f"applied {name}")

    conn.execute(_RIGHTS)

    if missing:
        # What is made from the log may have a new shape, or be new: it is made
        # again from the lines that were already read.
        read_to, _ = records.rebuild(conn)
        if read_to:
            done.append(f"built the table again from the log, up to line {read_to}")
    return done


def _role(conn: psycopg.Connection, role: str, password: str) -> str | None:
    there = conn.execute("SELECT FROM pg_roles WHERE rolname = %s", (role,)).fetchone() is not None
    if there and _gets_in(conn, role, password):
        return None
    # Only a digest of the password is sent, so it is in no log of the server's.
    digest = conn.pgconn.encrypt_password(password.encode(), role.encode(), b"scram-sha-256").decode()
    conn.execute(
        sql.SQL("{} ROLE {} LOGIN PASSWORD {}").format(
            sql.SQL("ALTER" if there else "CREATE"), sql.Identifier(role), sql.Literal(digest)
        )
    )
    return f"set the password of the role {role}" if there else f"made the role {role}"


def _gets_in(conn: psycopg.Connection, role: str, password: str) -> bool:
    """Whether the role gets in with this password, where one is asked for."""
    try:
        with psycopg.connect(make_conninfo(conn.info.dsn, user=role, password=password)) as other:
            return other.pgconn.used_password
    except psycopg.OperationalError:
        return False
