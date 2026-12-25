"""The operator's commands.

    halyard-cloud make-tables
    halyard-cloud make-sender {beacon,fleet} NAME

Both connect as the database's owner, at the address in
HALYARD_CLOUD_OWNER_DATABASE_URL. The receiver never does.
"""

import argparse
import os
import sys
from importlib import resources

import psycopg

from halyard_cloud import tokens

OWNER_URL = "HALYARD_CLOUD_OWNER_DATABASE_URL"


def make_tables(conn: psycopg.Connection) -> None:
    """Make Cloud's tables, and say what the receiver's role may do."""
    schema = resources.files("halyard_cloud").joinpath("schema.sql").read_text()
    conn.execute(schema)


def make_sender(conn: psycopg.Connection, kind: str, name: str) -> str:
    """Make a sender and return its token, which is kept nowhere."""
    identity, secret = tokens.make(kind)
    conn.execute(
        "INSERT INTO senders (identity, secret_sha256, kind, name) VALUES (%s, %s, %s, %s)",
        (identity, tokens.digest(secret.encode("ascii")), kind, name),
    )
    return f"{identity}.{secret}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="halyard-cloud",
        description=f"Halyard Cloud's commands. They connect as the database's owner, at {OWNER_URL}.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("make-tables", help="make Cloud's tables; where they are there already, change nothing")
    sender = commands.add_parser("make-sender", help="make a sender and print its token, this once")
    sender.add_argument("kind", choices=tokens.KINDS, help="what sends with it")
    sender.add_argument("name", help='a name for people, such as "the web server"')
    args = parser.parse_args(argv)

    name = ""
    if args.command == "make-sender":
        name = args.name.strip()
        if not name:
            parser.error("the name is empty")
    url = os.environ.get(OWNER_URL)
    if not url:
        parser.error(f"{OWNER_URL} is not set")

    token = None
    try:
        # Leaving the block commits; a token is printed only after that.
        with psycopg.connect(url) as conn:
            if args.command == "make-tables":
                make_tables(conn)
            else:
                token = make_sender(conn, args.kind, name)
    except psycopg.Error as error:
        print(f"halyard-cloud: {error}", file=sys.stderr)
        if isinstance(error, psycopg.errors.UndefinedObject):
            print("Make the receiver's role before the tables; the README says how.", file=sys.stderr)
        if isinstance(error, psycopg.errors.UndefinedTable):
            print("Make the tables first: halyard-cloud make-tables", file=sys.stderr)
        return 1

    if token is None:
        print("The tables are there.", file=sys.stderr)
    else:
        identity = token.partition(".")[0]
        print(f"Made the sender {identity}. Its token follows, and is not shown again:", file=sys.stderr)
        print(token)
    return 0
