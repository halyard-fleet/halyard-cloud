-- What each role may do: this and nothing else. It is said anew each time the
-- database is set up, so it is written here for the tables as they are now,
-- and not in the numbered steps.
REVOKE ALL ON ALL TABLES IN SCHEMA public
    FROM halyard_cloud_receiver, halyard_cloud_follower, halyard_cloud_screen;

-- The receiver looks up a sender's digest, and adds a line to the log. It
-- cannot say when a line arrived, read the log, or change a row anywhere.
GRANT SELECT (identity, secret_sha256) ON senders TO halyard_cloud_receiver;
GRANT INSERT (sender, line) ON log TO halyard_cloud_receiver;

-- The follower reads the log and writes what is made from it. It cannot add to
-- the log, look at a digest, remove a record, or say what is left out.
GRANT SELECT (id, sender, line) ON log TO halyard_cloud_follower;
GRANT SELECT ON left_out TO halyard_cloud_follower;
GRANT SELECT, INSERT, UPDATE ON records TO halyard_cloud_follower;
GRANT INSERT ON unreadable TO halyard_cloud_follower;
GRANT SELECT, UPDATE (read_to) ON follower TO halyard_cloud_follower;

-- The screen reads the records, and of the rest what it takes to say who sends
-- and how much has arrived. It cannot read a line of the log or a digest, and
-- changes nothing.
GRANT SELECT ON records TO halyard_cloud_screen;
GRANT SELECT (identity, kind, name) ON senders TO halyard_cloud_screen;
GRANT SELECT (sender, arrived_at) ON log TO halyard_cloud_screen;
GRANT SELECT (sender) ON unreadable TO halyard_cloud_screen;
