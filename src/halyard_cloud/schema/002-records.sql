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
