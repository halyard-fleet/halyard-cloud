# Halyard Cloud

Halyard Cloud is the third part of Halyard. Halyard Fleet records how a piece of work was built,
on the developer's machine. Halyard Beacon records what reached a server. Cloud receives what the
two send and, later, reads it together with the forge.

## Status

Early. What exists is the receiver, which knows its senders, takes their lines and keeps every line
in a log; and the follower, which reads the log and keeps the table Cloud reads from. Nothing reads
that table yet.

- **Senders.** A table of who may send, and a command that makes a sender and prints its token
  once.
- **The log.** One table that is only ever added to: who sent a line, when it arrived, and the
  line as it came.
- **The receiver.** One address, `POST /v1/records`. It adds to the log and does nothing else.
- **The table Cloud reads from.** One row for each sender and record id, with the latest state of
  that record. The follower keeps it up to date, and a command builds it again from the log.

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

## What makes a line a record

The receiver keeps any line. For a line to go further than the log, it keeps to this:

- **It is a JSON object with an `id`, a string of 1 to 128 characters.** A line that is not stays in
  the log and goes no further. The same is true of JSON that PostgreSQL's `jsonb` cannot hold, such
  as a text with a zero character in it.
- **A record is known by its sender and its `id` together.** Two senders may use the same id.
- **`time` says when**, as a date, a time and an offset from UTC: `2026-03-04T10:15:02.412Z`. This
  holds for every kind. A record without one, or with one that cannot be read, is kept with no time;
  when it arrived is not put in its place.
- **A record that changes comes again, whole, under the same id and with a later time.** Only a later
  time replaces what is there, and any time is later than none. Where the times are the same, or
  there is none, the first in the log stays. Times are compared to the microsecond.
- **A kind or a field Cloud does not know is kept.**

So a line that comes twice, or late with an older state, is in the log and changes nothing in the
table.

## Senders and tokens

A token is written `identity.secret`, and is cut at its first dot.

- The identity says which sender it is. Cloud makes it; it uses letters, digits, `-` and `_`, 64
  at most, and may be shown anywhere.
- The secret has no spaces and is 512 at most. Cloud makes it from 32 random bytes, prints it
  once, and keeps only its SHA-256 digest. Nothing Cloud holds can be used to send.

A sender also has a kind, `beacon` or `fleet`, and a name for people.

## What the database holds

The tables are written out in [schema.sql](src/halyard_cloud/schema.sql): `senders`, the `log`,
`records`, which is the table Cloud reads from, `left_out`, and `follower`, which holds how far the
log has been read. There are three roles:

- **The owner** makes the tables and the senders, and builds `records` again. The commands connect as
  the owner, all but `follow`.
- **The receiver's role**, `halyard_cloud_receiver`, may look up a sender's digest and add a line
  to the log. It cannot read the log, change or remove a row, say when a line arrived, or touch a
  sender. The receiver connects as this role, so PostgreSQL itself holds it to the one thing it
  does.
- **The follower's role**, `halyard_cloud_follower`, may read the log and write `records`. It cannot
  add to the log, look at a sender, remove a record or say what is left out.

The Compose file makes the receiver's and the follower's. On another PostgreSQL, 16 or later, make
the two before the tables, with passwords of your own:

```
CREATE ROLE halyard_cloud_receiver LOGIN PASSWORD '…';
CREATE ROLE halyard_cloud_follower LOGIN PASSWORD '…';
```

A database made before there was a follower needs the second role, and `make-tables` once more.

## Following the log

`halyard-cloud follow` runs until it is stopped, and looks at the log every second. Stopped at any
point, it goes on from there. It ends with an error where the database cannot be reached, and is to
be started again by whatever runs it.

Lines can become visible in another order than their ids, so before it reads up to a line the
follower waits for whoever is adding to the log at that moment to finish. Where that takes more than
5 seconds it says so on its standard error, and every minute after that: which process of the
database it waits for, as which role, and for how long so far.

## Building the table again

```
uv run halyard-cloud rebuild
```

This reads the log from its first line, as far as the follower has read it, and gives the same table.
Until it is done the table reads as it was, and the follower waits.

Lines that should never have arrived are left out of the table, and stay in the log:

```
uv run halyard-cloud rebuild --leave-out SENDER
uv run halyard-cloud rebuild --leave-out SENDER:FIRST-LAST
```

The first leaves out all of a sender's lines, the ones still to come too. The second leaves out the
sender's lines with those ids in `log`. What is left out is remembered, by the follower and by every
later building, and is listed each time. `--put-back`, in the same words, undoes it.

## Running it in development

It needs Docker and [uv](https://docs.astral.sh/uv/).

```
docker compose up -d --wait

export HALYARD_CLOUD_OWNER_DATABASE_URL=postgresql://halyard_cloud:halyard_cloud@127.0.0.1:54320/halyard_cloud
export HALYARD_CLOUD_RECEIVER_DATABASE_URL=postgresql://halyard_cloud_receiver:halyard_cloud_receiver@127.0.0.1:54320/halyard_cloud
export HALYARD_CLOUD_FOLLOWER_DATABASE_URL=postgresql://halyard_cloud_follower:halyard_cloud_follower@127.0.0.1:54320/halyard_cloud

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

The answer names the sender and says `"kept":2`. With `uv run halyard-cloud follow` running in a
third, the two are in the table a moment later:

```
docker compose exec db psql -U halyard_cloud -c 'SELECT sender, id, kind, time FROM records'
```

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

Anything that reads the table, the forge, the clone of each repository, any screen, Fleet's records,
history, running Cloud on a server, and the path between a server and Cloud.
