-- Halyard Cloud's tables. `halyard-cloud make-tables` applies this file as the
-- database's owner. Applying it again changes nothing.

-- Who may send. Cloud holds a digest of each sender's secret, never the
-- secret, so nothing in this table can be used to send.
CREATE TABLE IF NOT EXISTS senders (
    identity      text PRIMARY KEY CHECK (identity ~ '^[A-Za-z0-9_-]{1,64}$'),
    secret_sha256 bytea NOT NULL CHECK (octet_length(secret_sha256) = 32),
    kind          text NOT NULL CHECK (kind IN ('beacon', 'fleet')),
    name          text NOT NULL,
    made_at       timestamptz NOT NULL DEFAULT now()
);

-- Everything that arrived, as it came: one row a line, in the order the lines
-- came. It is only ever added to. A line is bytes, because a line that cannot
-- be read is kept too.
CREATE TABLE IF NOT EXISTS log (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    sender     text NOT NULL REFERENCES senders (identity),
    arrived_at timestamptz NOT NULL DEFAULT now(),
    line       bytea NOT NULL
);

-- The receiver connects as a role of its own, which may do two things: look
-- up a sender's digest, and add a line to the log. It cannot say when a line
-- arrived, read the log, or change a row anywhere.
GRANT SELECT (identity, secret_sha256) ON senders TO halyard_cloud_receiver;
GRANT INSERT (sender, line) ON log TO halyard_cloud_receiver;

-- The table Cloud reads from: the latest state of each record, one row for a
-- sender and a record's id. It holds nothing the log does not, and can be
-- built again from it at any time; see records.py for how a line becomes a row.
CREATE TABLE IF NOT EXISTS records (
    sender text NOT NULL REFERENCES senders (identity),
    id     text NOT NULL,
    -- As the record gives them, and empty where it gives none that can be read.
    kind   text,
    time   timestamptz,
    -- The whole record, with whatever Cloud does not know in it.
    record jsonb NOT NULL,
    -- The line of the log this state came from.
    log_id bigint NOT NULL,
    PRIMARY KEY (sender, id)
);

-- Lines that go no further than the log: all of a sender's, those still to
-- come among them, or those whose ids in the log are in a range.
CREATE TABLE IF NOT EXISTS left_out (
    sender text NOT NULL REFERENCES senders (identity),
    lines  int8range NOT NULL,
    PRIMARY KEY (sender, lines)
);

-- One row: the last line of the log that `records` takes account of.
CREATE TABLE IF NOT EXISTS follower (
    one     boolean PRIMARY KEY DEFAULT true CHECK (one),
    read_to bigint NOT NULL DEFAULT 0
);
INSERT INTO follower DEFAULT VALUES ON CONFLICT DO NOTHING;

-- What follows the log connects as a role of its own too. It reads the log and
-- writes `records`. It cannot add to the log, look at a digest, remove a
-- record, or say what is left out.
GRANT SELECT (id, sender, line) ON log TO halyard_cloud_follower;
GRANT SELECT ON left_out TO halyard_cloud_follower;
GRANT SELECT, INSERT, UPDATE ON records TO halyard_cloud_follower;
GRANT SELECT, UPDATE (read_to) ON follower TO halyard_cloud_follower;
