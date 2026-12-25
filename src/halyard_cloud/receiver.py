"""The receiver: it takes a sender's lines and adds them to the log.

    POST /v1/records
    Authorization: Bearer <identity>.<secret>
    Content-Type: application/x-ndjson

It does that one thing. What arrives is untrusted: a line is kept as it came
and is not read here, so a line that cannot be read stops nothing. The token
goes into no log and no error; nothing below puts a header or a secret into a
message.

It connects as the receiver's role, at the address in
HALYARD_CLOUD_RECEIVER_DATABASE_URL. That role can look a sender up and add
to the log, and nothing else.
"""

import hmac
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from psycopg_pool import AsyncConnectionPool
from starlette.requests import ClientDisconnect

from halyard_cloud import tokens

RECEIVER_URL = "HALYARD_CLOUD_RECEIVER_DATABASE_URL"

# The most a request may hold: 1 MiB.
REQUEST_MOST = 1 << 20

# What an identity nobody has is compared with: no secret has this digest.
_NOBODY = bytes(32)


@asynccontextmanager
async def _database(app: FastAPI):
    url = os.environ.get(RECEIVER_URL)
    if not url:
        raise RuntimeError(f"{RECEIVER_URL} is not set")
    pool = AsyncConnectionPool(url, min_size=1, max_size=4, timeout=10, open=False)
    try:
        await pool.open(wait=True, timeout=10)
        yield {"pool": pool}
    finally:
        await pool.close()


# One address and nothing beside it: no pages of documentation, no redirect.
app = FastAPI(
    title="Halyard Cloud receiver",
    lifespan=_database,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    redirect_slashes=False,
)


@app.post("/v1/records")
async def records(request: Request) -> Response:
    pool: AsyncConnectionPool = request.state.pool

    # Who is sending comes first, before any of the body is read.
    given = request.headers.get("authorization")
    token = tokens.read(None if given is None else given.encode("latin-1"))
    if token is None or not await _known(pool, *token):
        # One answer for every refusal, so that it says nothing of why.
        return JSONResponse(
            {"error": "the token is refused"},
            status_code=401,
            headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
        )
    identity = token[0]

    try:
        body = await _read(request)
    except ClientDisconnect:
        return Response(status_code=400)
    if body is None:
        return JSONResponse({"error": "a request holds 1 MiB at most"}, status_code=413)

    # A line with nothing on it is not a line. Every other one is kept.
    lines = [line for line in body.split(b"\n") if line.strip()]
    if lines:
        # One transaction: the lines of a request are all kept, or none is.
        async with pool.connection() as conn, conn.cursor() as cursor:
            async with cursor.copy("COPY log (sender, line) FROM STDIN (FORMAT BINARY)") as copy:
                copy.set_types(["text", "bytea"])
                for line in lines:
                    await copy.write_row((identity, line))
    return JSONResponse({"sender": identity, "kept": len(lines)})


async def _known(pool: AsyncConnectionPool, identity: str, secret: bytes) -> bool:
    """Whether the secret is the one this identity was given."""
    async with pool.connection() as conn:
        cursor = await conn.execute("SELECT secret_sha256 FROM senders WHERE identity = %s", (identity,))
        row = await cursor.fetchone()
    # An identity nobody has is compared too, as a wrong secret would be.
    same = hmac.compare_digest(tokens.digest(secret), row[0] if row else _NOBODY)
    return same and row is not None


async def _read(request: Request) -> bytes | None:
    """The request's body, or None where it is more than a request may hold."""
    declared = request.headers.get("content-length", "")
    if declared.isascii() and declared.isdigit() and int(declared) > REQUEST_MOST:
        return None
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > REQUEST_MOST:
            return None
    return bytes(body)
