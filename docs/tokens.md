# Senders and their tokens

Each installation that sends to Cloud is a sender, and has a token of its own. Whoever has the token
sends as that sender, and can do nothing else with it.

## Making a sender

```
make sender kind=beacon name="a web server" file="$HOME/web-server.token"
```

- `kind` is what sends: `beacon` or `fleet`.
- `name` is for people. It is given to one sender only: where there is one of that name already, the
  command says which and makes none.
- `file` is where the token is written. The file must not be there yet, and only you can read it.

The token is not shown. That file is the only place it is in: Cloud keeps a digest of it, which
nobody can send with.

## Where it goes

Into the sender's installation, as a file. For Beacon, its installation document says where it is
put. Once it is there, the file it was written to is not needed any more.

## Seeing its lines arrive

```
make status
```

A sender that nothing has arrived from yet is named again below the table. If it stays there after it
should have sent, `docker compose logs receiver` tells two cases apart:

- **Lines with `401`.** The requests arrive and their token is refused. It is not the one this sender
  has now.
- **No lines.** The requests do not get as far as the receiver. Look at
  [what stands in front of it](#what-stands-in-front-of-the-receiver).

## Renewing it

```
make renew-token sender=beacon-0123456789 file="$HOME/web-server.token"
```

`sender` is the identity in the first column of `make status`. It stays the same, and so does all
that has arrived under it. The old token is refused from that moment, so nothing arrives from the
sender until the new one is in its place.

## Taking it back

Renew it, and delete the file it is written to. The old token is refused, and nobody has the new one.
The sender and what it sent stay. Should it send again one day, renew the token once more.

## Removing a sender

```
make remove-sender sender=beacon-0123456789
```

This is for one that was made and never used, and its token goes with it. A sender that has sent a
line is not removed, as what it sent stays: [take its token back](#taking-it-back).

## From one person to another

Where one person runs Cloud and another installs Beacon, how the token gets from the one to the other
is theirs to arrange. It should not go through a channel that keeps it. If it did, renew it.

## What stands in front of the receiver

Beacon sends to https only, and the receiver speaks plain HTTP. Between the two there has to be
something that ends the TLS and passes the request on as it came. Cloud does not bring it: the path
to the receiver is for whoever installs Cloud to choose.

Whatever stands there sees every token. It must not log the `Authorization` header.

## What a token is

It is written `identity.secret`, and is cut at its first dot.

- The identity says which sender it is. Cloud makes it; it uses letters, digits, `-` and `_`, 64 at
  most, and may be shown anywhere.
- The secret has no spaces and is 512 at most. Cloud makes it from 32 random bytes, hands it over
  once, and keeps only its SHA-256 digest.
