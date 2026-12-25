-- The lines of the log that were read and are no record. Like `records`, it is
-- made from the log and is built again with it.
CREATE TABLE unreadable (
    log_id bigint PRIMARY KEY,
    sender text NOT NULL REFERENCES senders (identity)
);
