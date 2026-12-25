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
