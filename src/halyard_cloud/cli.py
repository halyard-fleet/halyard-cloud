"""The operator's commands.

    halyard-cloud setup
    halyard-cloud make-sender {beacon,fleet} NAME
    halyard-cloud follow
    halyard-cloud rebuild [--leave-out LINES] [--put-back LINES]
    halyard-cloud status

`setup` brings the database up to date, whatever it finds there, and gives the
two roles the passwords in HALYARD_CLOUD_RECEIVER_PASSWORD and
HALYARD_CLOUD_FOLLOWER_PASSWORD. `make bootstrap-up` runs it, so what a new
version needs done to an install belongs there.

`follow` keeps the table Cloud reads from up to date, and connects as the
follower's role, at the address in HALYARD_CLOUD_FOLLOWER_DATABASE_URL. The
others connect as the database's owner, at the address in
HALYARD_CLOUD_OWNER_DATABASE_URL. The receiver never does.
"""

import argparse
import os
import re
import sys
from datetime import UTC

import psycopg
from psycopg.types.range import Int8Range

from halyard_cloud import database, records, tokens

OWNER_URL = "HALYARD_CLOUD_OWNER_DATABASE_URL"

# Where `setup` finds the password each role is to have.
PASSWORDS = {
    database.RECEIVER: "HALYARD_CLOUD_RECEIVER_PASSWORD",
    database.FOLLOWER: "HALYARD_CLOUD_FOLLOWER_PASSWORD",
}


def make_sender(conn: psycopg.Connection, kind: str, name: str) -> str:
    """Make a sender and return its token, which is kept nowhere."""
    identity, secret = tokens.make(kind)
    conn.execute(
        "INSERT INTO senders (identity, secret_sha256, kind, name) VALUES (%s, %s, %s, %s)",
        (identity, tokens.digest(secret.encode("ascii")), kind, name),
    )
    return f"{identity}.{secret}"


def status(conn: psycopg.Connection) -> str:
    """What each sender has sent, one line a sender."""
    rows = conn.execute(
        """
        SELECT identity, coalesce(lines, 0), coalesce(records, 0), coalesce(unreadable, 0), coalesce(no_time, 0),
            last, name
        FROM senders
        LEFT JOIN (SELECT sender, count(*) AS lines, max(arrived_at) AS last FROM log GROUP BY sender) AS a
            ON a.sender = identity
        LEFT JOIN (
            SELECT sender, count(*) AS records, count(*) FILTER (WHERE time IS NULL) AS no_time
            FROM records GROUP BY sender
        ) AS b ON b.sender = identity
        LEFT JOIN (SELECT sender, count(*) AS unreadable FROM unreadable GROUP BY sender) AS c ON c.sender = identity
        ORDER BY identity
        """
    ).fetchall()
    table = [("SENDER", "LINES", "RECORDS", "UNREADABLE", "NO TIME", "LAST ARRIVAL", "NAME")]
    for identity, lines, count, unreadable, no_time, last, name in rows:
        when = f"{last.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}" if last else "never"
        table.append((identity, str(lines), str(count), str(unreadable), str(no_time), when, name))
    widths = [max(len(row[column]) for row in table) for column in range(6)]
    return "\n".join(
        f"{a:<{widths[0]}}  {b:>{widths[1]}}  {c:>{widths[2]}}  {d:>{widths[3]}}  {e:>{widths[4]}}"
        f"  {f:<{widths[5]}}  {g}"
        for a, b, c, d, e, f, g in table
    )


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
    commands.add_parser(
        "setup",
        help="bring the database up to date: its roles, tables and rights",
        description=(
            "Bring the database up to date, whatever is there: roles, tables and rights. Where it is up to"
            f" date, change nothing. The two roles get the passwords in {' and '.join(PASSWORDS.values())}."
        ),
    )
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
    commands.add_parser(
        "status",
        help=(
            "for each sender: lines in the log, records, lines that are no record, records with no time,"
            " and the last arrival"
        ),
    )
    args = parser.parse_args(argv)

    name = ""
    if args.command == "make-sender":
        name = args.name.strip()
        if not name:
            parser.error("the name is empty")
    needed = [records.FOLLOWER_URL if args.command == "follow" else OWNER_URL]
    if args.command == "setup":
        needed += PASSWORDS.values()
    for variable in needed:
        if not os.environ.get(variable):
            parser.error(f"{variable} is not set")
    url = os.environ[needed[0]]

    token = None
    try:
        if args.command == "follow":
            with psycopg.connect(url, autocommit=True) as conn:
                records.say("following the log")
                records.follow(conn)
        # Leaving the block commits; a token is printed only after that.
        with psycopg.connect(url) as conn:
            if args.command == "setup":
                done = database.set_up(conn, {role: os.environ[variable] for role, variable in PASSWORDS.items()})
            elif args.command == "rebuild":
                read_to, count = records.rebuild(conn, args.leave_out, args.put_back)
                left_out = conn.execute("SELECT sender, lines FROM left_out ORDER BY sender, lines").fetchall()
            elif args.command == "status":
                table = status(conn)
            else:
                token = make_sender(conn, args.kind, name)
    except psycopg.Error as error:
        print(f"halyard-cloud: {error}", file=sys.stderr)
        if isinstance(error, psycopg.errors.UndefinedTable):
            print("Set the database up first: halyard-cloud setup", file=sys.stderr)
        return 1
    except LookupError as error:
        print(f"halyard-cloud: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130

    if args.command == "setup":
        for what in done:
            print(f"halyard-cloud: {what}", file=sys.stderr)
        print("The database is up to date.", file=sys.stderr)
    elif args.command == "status":
        print(table)
    elif args.command == "rebuild":
        print(f"Built the table again from the log, up to line {read_to}. Records: {count}.", file=sys.stderr)
        for sender, lines in left_out:
            print(f"Left out: {records.describe(sender, lines)}", file=sys.stderr)
    else:
        identity = token.partition(".")[0]
        print(f"Made the sender {identity}. Its token follows, and is not shown again:", file=sys.stderr)
        print(token)
    return 0
