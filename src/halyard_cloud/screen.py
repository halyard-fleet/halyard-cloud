"""The screen: two pages that show what Cloud keeps.

    GET /                    who sends, and when something last arrived from each
    GET /senders/IDENTITY    what runs on a Beacon's server, and what happened there

It connects as a role of its own, at the address in
HALYARD_CLOUD_SCREEN_DATABASE_URL. That role reads, and changes nothing.

What a record says is untrusted. Its fields are taken out of it as text, of
whatever kind they are, and `tag` puts every text into a page as text.

There is no login: it is for the machine it runs on. So it answers to that
machine's own names only. Any other name may be a website's that was given the
address 127.0.0.1, to have a browser on this machine read the pages for it.
"""

import os
from collections.abc import Container
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from html import escape

import psycopg
from fastapi import FastAPI
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import HTMLResponse

from halyard_cloud import senders

SCREEN_URL = "HALYARD_CLOUD_SCREEN_DATABASE_URL"

# The most of what happened that a page shows.
EVENTS_MOST = 200

# Beacon's last report of what runs on its server, as it was reported: what
# happened since is not worked into it. Each service is a list of its fields.
_REPORT = """
SELECT
    record ->> 'server',
    record ->> 'environment',
    to_char(time AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS'),
    ARRAY(
        SELECT ARRAY[
            each ->> 'service', each #>> '{version,image}', each #>> '{version,revision}',
            each ->> 'state', each ->> 'health', each ->> 'exit_code', each ->> 'since'
        ]
        FROM jsonb_array_elements(
            CASE WHEN jsonb_typeof(record -> 'services') = 'array' THEN record -> 'services' ELSE '[]' END
        ) AS each
        ORDER BY each ->> 'service'
    )
FROM records
WHERE sender = %s AND kind = 'running'
ORDER BY time DESC NULLS LAST, log_id DESC
LIMIT 1
"""

# Everything else, of kinds Cloud does not know too. The reports are left out:
# they come every few minutes, and the rest would be lost among them.
_EVENTS = """
SELECT
    to_char(time AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS'),
    kind,
    record ->> 'service',
    record #>> '{before,image}', record #>> '{before,revision}',
    record #>> '{version,image}', record #>> '{version,revision}',
    record ->> 'exit_code',
    record ->> 'from',
    record ->> 'inferred'
FROM records
WHERE sender = %s AND kind IS DISTINCT FROM 'running'
ORDER BY time DESC NULLS LAST, log_id DESC
LIMIT %s
"""


def _database() -> psycopg.Connection:
    url = os.environ.get(SCREEN_URL)
    if not url:
        raise RuntimeError(f"{SCREEN_URL} is not set")
    return psycopg.connect(url)


@asynccontextmanager
async def _started(app: FastAPI):
    # Where the database cannot be reached it does not start, and that is seen.
    _database().close()
    yield


app = FastAPI(
    title="Halyard Cloud",
    lifespan=_started,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    redirect_slashes=False,
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


@app.get("/")
def all_senders() -> HTMLResponse:
    with _database() as conn:
        rows = senders.sent(conn)
    if not rows:
        return _page("Senders", tag("p", "There is no sender yet. How to make one is in docs/tokens.md."))
    table = _table(
        ["Name", "Sender", "Lines", "Records", "Unreadable", "No time", "Last arrival"],
        [
            [
                # Only what Beacon sends has a page: what Fleet sends is not settled.
                tag("a", row.name, href=f"/senders/{row.identity}") if row.kind == "beacon" else row.name,
                row.identity,
                *row[3:7],
                f"{row.last.astimezone(UTC):%Y-%m-%d %H:%M:%S}" if row.last else tag("em", "nothing yet"),
            ]
            for row in rows
        ],
        numbers=range(2, 6),
    )
    return _page("Senders", table)


@app.get("/senders/{identity}")
def one_sender(identity: str) -> HTMLResponse:
    with _database() as conn:
        names = dict(conn.execute("SELECT identity, name FROM senders WHERE kind = 'beacon'").fetchall())
        if identity not in names:
            return _page("There is no such page", back=True, status=404)
        report = conn.execute(_REPORT, (identity,)).fetchone()
        events = conn.execute(_EVENTS, (identity, EVENTS_MOST)).fetchall()

    if report is None:
        runs = [tag("p", "Beacon has not reported yet what runs there.")]
    else:
        server, environment, at, services = report
        runs = [
            tag("p", f"{server or 'A server with no name'} ({environment or 'no environment'}), as Beacon reported it"
                f" at {at or 'a time that is not known'}. What happened after that is in the list below only."),
            _table(
                ["Service", "Version", "State", "Last started"],
                [
                    [service, _version(image, revision), _state(state, health, exit_code), _time(started)]
                    for service, image, revision, state, health, exit_code, started in services
                ],
            ),
        ]
    happened = _table(
        ["Time", "What", "Service", "More"],
        [[at or "not known", kind or "not said", service, _more(*rest)] for at, kind, service, *rest in events],
    )
    return _page(
        names[identity],
        tag("h2", "What runs"),
        *runs,
        tag("h2", "What happened"),
        happened if events else tag("p", "Nothing yet."),
        tag("p", f"These are the latest {EVENTS_MOST}.") if len(events) == EVENTS_MOST else "",
        back=True,
    )


def _version(image: str | None, revision: str | None) -> str:
    return " ".join(part for part in (image, revision and revision[:12]) if part)


def _state(state: str | None, health: str | None, exit_code: str | None) -> str:
    return ", ".join(part for part in (state, health, exit_code and f"exit code {exit_code}") if part)


def _more(
    old_image: str | None,
    old_revision: str | None,
    image: str | None,
    revision: str | None,
    exit_code: str | None,
    start: str | None,
    inferred: str | None,
) -> str:
    """What else a record says, by the fields it has and whatever its kind."""
    old, new = _version(old_image, old_revision), _version(image, revision)
    return ", ".join(
        part
        for part in (
            f"{old} → {new}" if old else new,
            exit_code and f"exit code {exit_code}",
            start and f"from {_time(start)} until then",
            inferred == "true" and "worked out afterwards",
        )
        if part
    )


def _time(given: str | None) -> str | None:
    """A time from inside a record as the rest are written, or as it is where it is none."""
    try:
        return f"{datetime.fromisoformat(given).astimezone(UTC):%Y-%m-%d %H:%M:%S}" if given else None
    except (ValueError, OverflowError):
        return given


class Html(str):
    """A piece of a page, which goes into another as it is."""


def tag(name: str, *inside: object, **attributes: str) -> Html:
    """An element of a page. What is inside it is text, unless it is a piece of a page itself."""
    given = "".join(f' {key.lower()}="{escape(value)}"' for key, value in attributes.items())
    text = "".join(each if isinstance(each, Html) else escape("" if each is None else str(each)) for each in inside)
    return Html(f"<{name}{given}>{text}</{name}>")


def _table(heads: list[str], rows: list[list[object]], numbers: Container[int] = ()) -> Html:
    """A table. `numbers` are the columns that hold numbers, counted from 0."""

    def row(name: str, cells: list[object]) -> Html:
        kinds = ({"Class": "number"} if column in numbers else {} for column in range(len(cells)))
        return tag("tr", *(tag(name, cell, **kind) for cell, kind in zip(cells, kinds)))

    return tag("table", tag("thead", row("th", heads)), tag("tbody", *(row("td", cells) for cells in rows)))


_HEAD = Html(
    """<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><style>
:root { color-scheme: light dark; }
body { font: 15px/1.5 system-ui, sans-serif; margin: 2rem auto; max-width: 75rem; padding: 0 1rem; }
h2 { font-size: 1.1rem; margin-top: 2rem; }
table { border-collapse: collapse; width: 100%; font-variant-numeric: tabular-nums; }
th, td { border-bottom: 1px solid #8884; padding: .4rem 1.5rem .4rem 0; text-align: left; vertical-align: top; }
td { min-width: 6rem; overflow-wrap: anywhere; }
.number { min-width: 0; text-align: right; }
footer { color: #888; margin-top: 2rem; }
</style>"""
)


def _page(title: str, *inside: object, back: bool = False, status: int = 200) -> HTMLResponse:
    page = tag(
        "html",
        tag("head", _HEAD, tag("title", f"{title} · Halyard Cloud")),
        tag(
            "body",
            tag("nav", tag("a", "All senders", href="/")) if back else "",
            tag("h1", title),
            *inside,
            tag("footer", "Every time is in UTC."),
        ),
        lang="en",
    )
    return HTMLResponse("<!doctype html>" + page, status_code=status)
