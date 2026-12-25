-- Development only. The roles the receiver and the follower connect as, with
-- passwords that are no secret. What each may do is in the schema, not here.
CREATE ROLE halyard_cloud_receiver LOGIN PASSWORD 'halyard_cloud_receiver';
CREATE ROLE halyard_cloud_follower LOGIN PASSWORD 'halyard_cloud_follower';
