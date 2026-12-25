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

## Running it

It needs Docker and make, and [three passwords](#passwords).

```
make bootstrap-up
```

This builds Cloud's image, brings PostgreSQL up, sets the database up and starts the receiver and the
follower, all of it in containers. It does the same whatever it finds: nothing, an install of an
earlier version, or one that is up to date. Run it for a first install, after an upgrade, after a
change of a password, or to be sure; what is as it should be is left alone.

The receiver is then at `http://127.0.0.1:8765/v1/records`, open to this machine only, as the
database is. To start what is installed without setting anything up, as after `docker compose stop`:

```
make bootstrap-up-fast
```

The database is in the Docker volume `halyard-cloud_db`, whatever the folder of the checkout is
called, and neither command removes it.

`make dev-api` runs the receiver from this checkout until Ctrl-C; then `make bootstrap-up-fast`.

### The Python it is made from

The image is made from `python:3.14-slim`. To make it from another tag, such as one the machine has
already, name it in the environment or in a file named `.env` beside `compose.yaml`:

```
HALYARD_CLOUD_PYTHON_IMAGE=python:3.14-slim
```

### Passwords

The database has three, one for each role, and `make bootstrap-up` does nothing without them. Give
them in the environment or in a file named `.env` beside `compose.yaml`:

```
HALYARD_CLOUD_OWNER_PASSWORD='…'
HALYARD_CLOUD_RECEIVER_PASSWORD='…'
HALYARD_CLOUD_FOLLOWER_PASSWORD='…'
```

For development there are three that are in this repository and are no secret:

```
cp development.env .env
```

To change one, change it there and run `make bootstrap-up`.

### Senders, and what has arrived

The commands run in a container too. This makes a sender and prints its token, this once:

```
docker compose run --rm -T cloud make-sender beacon "a web server"
```

The token is all it prints on its standard output, so `TOKEN=$(…)` around it keeps it off the
screen. With it:

```
printf '%s\n' '{"id":"1","kind":"deployed"}' '{"id":"2","kind":"running"}' |
  curl -sS http://127.0.0.1:8765/v1/records \
    -H "Authorization: Bearer $TOKEN" \
    -H "Content-Type: application/x-ndjson" \
    --data-binary @-
```

The answer names the sender and says `"kept":2`. What each sender has sent:

```
make status
```

It prints a line for each: how many lines of its the log holds, how many records the table holds, how
many of its lines were read and are no record, how many of its records have no time, as they give
none or one that cannot be read, and when the last line arrived, in UTC. A line that the follower has
not read yet, or that is left out, is in the first count only. Which lines are no record is in the
table `unreadable`, by their ids in `log`.

### Where the token goes

The token is given to the sender's installation. For Beacon, its installation document says where it
is put. Where one person runs Cloud and another installs Beacon, how the token gets from the one to
the other is theirs to arrange. It should not go through a channel that keeps it.

### What stands in front of the receiver

Beacon sends to https only, and the receiver speaks plain HTTP. Between the two there has to be
something that ends the TLS and passes the request on as it came. Cloud does not bring it: the path
to the receiver is for whoever installs Cloud to choose.

Whatever stands there sees every token. It must not log the `Authorization` header.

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
  the log, is counted, and goes no further. The same is true of JSON that PostgreSQL's `jsonb` cannot
  hold, such as a text with a zero character in it.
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

- `senders`: who may send.
- `log`: every line that arrived.
- `records`: the table Cloud reads from, and beside it `unreadable`: which lines of the log are no
  record.
- `left_out`: lines that go no further than the log.
- `follower`: how far the log has been read.
- `steps`: which steps of the schema have been applied.

The tables are written out in [schema](src/halyard_cloud/schema), in numbered steps, and what each
role may do in [rights.sql](src/halyard_cloud/schema/rights.sql). There are three roles:

- **The owner** sets the database up, makes the senders, and builds `records` again. The commands
  connect as the owner, all but `follow`.
- **The receiver's role**, `halyard_cloud_receiver`, may look up a sender's digest and add a line
  to the log. It cannot read the log, change or remove a row, say when a line arrived, or touch a
  sender. The receiver connects as this role, so PostgreSQL itself holds it to the one thing it
  does.
- **The follower's role**, `halyard_cloud_follower`, may read the log and write `records` and
  `unreadable`. It cannot add to the log, look at a sender, remove a record or say what is left out.

`halyard-cloud setup`, which `make bootstrap-up` runs, makes the two roles and gives them their
passwords, applies the steps that are missing, says anew what each role may do and, after a step,
builds `records` again from the log. All of it happens or none does. It needs PostgreSQL 16 or later.

## Following the log

`halyard-cloud follow` runs until it is stopped, and looks at the log every second. Stopped at any
point, it goes on from there. It ends with an error where the database cannot be reached, and Docker
starts it again.

Lines can become visible in another order than their ids, so before it reads up to a line the
follower waits for whoever is adding to the log at that moment to finish. Where that takes more than
5 seconds it says so, and every minute after that: which process of the database it waits for, as
which role, and for how long so far. `docker compose logs follower` shows it.

## Building the table again

```
docker compose run --rm cloud rebuild
```

This reads the log from its first line, as far as the follower has read it, and gives the same table.
Until it is done the table reads as it was, and the follower waits.

Lines that should never have arrived are left out of the table, and stay in the log:

```
docker compose run --rm cloud rebuild --leave-out SENDER
docker compose run --rm cloud rebuild --leave-out SENDER:FIRST-LAST
```

The first leaves out all of a sender's lines, the ones still to come too. The second leaves out the
sender's lines with those ids in `log`. What is left out is remembered, by the follower and by every
later building, and is listed each time. `--put-back`, in the same words, undoes it.

## Tests

```
uv run pytest
```

They need Docker, make and [uv](https://docs.astral.sh/uv/). They run against a real PostgreSQL, and
make whole installs too, in Compose projects of their own that stand beside any other install and are
removed afterwards, whether the tests pass or not: containers, volumes and images.

## Not here yet

Anything that reads the table, the forge, the clone of each repository, any screen, Fleet's records,
history, and running Cloud on a server.
