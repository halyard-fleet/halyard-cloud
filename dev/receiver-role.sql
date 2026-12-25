-- Development only. The role the receiver connects as, with a password that
-- is no secret. What the role may do is in the schema, not here.
CREATE ROLE halyard_cloud_receiver LOGIN PASSWORD 'halyard_cloud_receiver';
