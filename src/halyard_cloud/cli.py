"""The operator's commands.

    halyard-cloud make-tables
    halyard-cloud make-sender {beacon,fleet} NAME
    halyard-cloud follow
    halyard-cloud rebuild [--leave-out LINES] [--put-back LINES]

`follow` keeps the table Cloud reads from up to date, and connects as the
follower's role, at the address in HALYARD_CLOUD_FOLLOWER_DATABASE_URL. The
others connect as the database's owner, at the address in
HALYARD_CLOUD_OWNER_DATABASE_URL. The receiver never does.
"""

import argparse
import os
import re
import sys
from importlib import resources

import psycopg
from psycopg.types.range import Int8Range

from halyard_cloud import records, tokens

OWNER_URL = "HALYARD_CLOUD_OWNER_DATABASE_URL"


def make_tables(conn: psycopg.Connection) -> None:
    """Make Cloud's tables, and say what each role may do."""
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


def read_lines(given: str) -> tuple[str, Int8Range]:
    """Read which lines are meant: SENDER, or SENDER:FIRST-LAST by their ids in the log."""
    sender, colon, lines = given.partition(":")
    if not colon:
        return sender, records.ALL_LINES
    ends = re.fullmatch(r"([0-9]{1,18})-([0-9]{1,18})", lines)
    if not ends or int(ends[1]) > int(ends[2]):
        raise argparse.ArgumentTypeError(f"{given!r} is not SENDER or SENDER:FIRST-LAST")
    return sender, Int8Range(int(ends[1]), int(ends[2]), "[]")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="halyard-cloud",
        description=(
            f"Halyard Cloud's commands. They connect as the database's owner, at {OWNER_URL};"
            f" follow connects as the follower's role, at {records.FOLLOWER_URL}."
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("make-tables", help="make Cloud's tables; where they are there already, change nothing")
    sender = commands.add_parser("make-sender", help="make a sender and print its token, this once")
    sender.add_argument("kind", choices=tokens.KINDS, help="what sends with it")
    sender.add_argument("name", help='a name for people, such as "the web server"')
    commands.add_parser("follow", help="keep the table Cloud reads from up to date, until stopped")
    again = commands.add_parser(
        "rebuild",
        help="build the table Cloud reads from again, from the log",
        description=(
            "Build the table Cloud reads from again, from the log. LINES is SENDER, for all of a sender's"
            " lines, those still to come too, or SENDER:FIRST-LAST, for those with these ids in the log."
        ),
    )
    again.add_argument(
        "--leave-out", metavar="LINES", type=read_lines, action="append", default=[],
        help="leave these lines out, now and from now on; may be given more than once",
    )
    again.add_argument(
        "--put-back", metavar="LINES", type=read_lines, action="append", default=[],
        help="no longer leave out what was left out in the same words; may be given more than once",
    )
    args = parser.parse_args(argv)

    name = ""
    if args.command == "make-sender":
        name = args.name.strip()
        if not name:
            parser.error("the name is empty")
    variable = records.FOLLOWER_URL if args.command == "follow" else OWNER_URL
    url = os.environ.get(variable)
    if not url:
        parser.error(f"{variable} is not set")

    token = None
    try:
        if args.command == "follow":
            with psycopg.connect(url, autocommit=True) as conn:
                records.say("following the log")
                records.follow(conn)
        # Leaving the block commits; a token is printed only after that.
        with psycopg.connect(url) as conn:
            if args.command == "make-tables":
                make_tables(conn)
            elif args.command == "rebuild":
                read_to, count = records.rebuild(conn, args.leave_out, args.put_back)
                left_out = conn.execute("SELECT sender, lines FROM left_out ORDER BY sender, lines").fetchall()
            else:
                token = make_sender(conn, args.kind, name)
    except psycopg.Error as error:
        print(f"halyard-cloud: {error}", file=sys.stderr)
        if isinstance(error, psycopg.errors.UndefinedObject):
            print("Make the two roles before the tables; the README says how.", file=sys.stderr)
        if isinstance(error, psycopg.errors.UndefinedTable):
            print("Make the tables first: halyard-cloud make-tables", file=sys.stderr)
        return 1
    except LookupError as error:
        print(f"halyard-cloud: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130

    if args.command == "make-tables":
        print("The tables are there.", file=sys.stderr)
    elif args.command == "rebuild":
        print(f"Built the table again from the log, up to line {read_to}. Records: {count}.", file=sys.stderr)
        for sender, lines in left_out:
            print(f"Left out: {records.describe(sender, lines)}", file=sys.stderr)
    else:
        identity = token.partition(".")[0]
        print(f"Made the sender {identity}. Its token follows, and is not shown again:", file=sys.stderr)
        print(token)
    return 0
