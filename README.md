# Halyard Cloud

Halyard Cloud is the third part of Halyard. Halyard Fleet records how a piece of work was built,
on the developer's machine. Halyard Beacon records what reached a server. Cloud receives what the
two send and, later, reads it together with the forge.

## Status

Early. What exists is the receiver: it knows its senders, takes their lines, and keeps every line
in a log. Nothing reads the log yet.

- **Senders.** A table of who may send, and a command that makes a sender and prints its token
  once.
- **The log.** One table that is only ever added to: who sent a line, when it arrived, and the
  line as it came.
- **The receiver.** One address, `POST /v1/records`. It adds to the log and does nothing else.

## The request and the answer

```
POST /v1/records
Authorization: Bearer <identity>.<secret>
Content-Type: application/x-ndjson

{"id":"…","kind":"deployed", …}
{"id":"…","kind":"running", …}
```

One JSON object a line, 1 MiB a request at most.

| Cloud answers | It means |
|---|---|
| `200` with `{"sender": "<identity>", "kept": <lines>}` | every line of the request is in the log, under that sender |
| `401` with `WWW-Authenticate: Bearer error="invalid_token"` | the token is refused, and nothing was kept |
| `413` | the request held more than 1 MiB, and nothing was kept |
| anything else | nothing was kept |

- **Every line goes into the log as it came.** The receiver does not read a line, so one that is
  not JSON, or not text at all, is kept and counted like any other and does not stop the rest. A
  field or a kind Cloud does not know is kept.
- **A line with nothing on it is not a line.** It is not kept and not counted.
- **A request with no lines is a check.** It answers `"kept": 0` and writes nothing.
- **The lines of a request are kept together or not at all.**
- **A line that comes twice is in the log twice.**
- **Every refusal of a token is answered the same way**, whether the token is missing, badly
  written or wrong.
- **An answer fits in 4 KiB.**

The receiver goes by the token alone. It does not look at `Content-Type`.

## Senders and tokens

A token is written `identity.secret`, and is cut at its first dot.

- The identity says which sender it is. Cloud makes it; it uses letters, digits, `-` and `_`, 64
  at most, and may be shown anywhere.
- The secret has no spaces and is 512 at most. Cloud makes it from 32 random bytes, prints it
  once, and keeps only its SHA-256 digest. Nothing Cloud holds can be used to send.

A sender also has a kind, `beacon` or `fleet`, and a name for people.

## What the database holds

Two tables, written out in [schema.sql](src/halyard_cloud/schema.sql), and two roles:

- **The owner** makes the tables and the senders. The commands connect as the owner.
- **The receiver's role**, `halyard_cloud_receiver`, may look up a sender's digest and add a line
  to the log. It cannot read the log, change or remove a row, say when a line arrived, or touch a
  sender. The receiver connects as this role, so PostgreSQL itself holds it to the one thing it
  does.

The Compose file makes both roles. On another PostgreSQL, make the receiver's role before the
tables, with a password of your own:

```
CREATE ROLE halyard_cloud_receiver LOGIN PASSWORD '…';
```

## Running it in development

It needs Docker and [uv](https://docs.astral.sh/uv/).

```
docker compose up -d --wait

export HALYARD_CLOUD_OWNER_DATABASE_URL=postgresql://halyard_cloud:halyard_cloud@127.0.0.1:54320/halyard_cloud
export HALYARD_CLOUD_RECEIVER_DATABASE_URL=postgresql://halyard_cloud_receiver:halyard_cloud_receiver@127.0.0.1:54320/halyard_cloud

uv run halyard-cloud make-tables
TOKEN=$(uv run halyard-cloud make-sender beacon "a web server")
uv run uvicorn halyard_cloud.receiver:app --port 8765
```

`make-sender` prints the token and nothing else on its standard output, so the line above keeps
it in a variable and off the screen. From another shell that has the token:

```
printf '%s\n' '{"id":"1","kind":"deployed"}' '{"id":"2","kind":"running"}' |
  curl -sS http://127.0.0.1:8765/v1/records \
    -H "Authorization: Bearer $TOKEN" \
    -H "Content-Type: application/x-ndjson" \
    --data-binary @-
```

The answer names the sender and says `"kept":2`.

The passwords in the Compose file are no secret, and its database listens on this machine only.
It is for development and for the tests, not for a server.

## Tests

They run against the PostgreSQL the Compose file brings up, in a database of their own that they
make and remove.

```
docker compose up -d --wait
uv run pytest
```

## Not here yet

The table that is read from, the forge, the clone of each repository, any screen, Fleet's records,
history, running Cloud on a server, and the path between a server and Cloud.
