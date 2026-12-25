.PHONY: bootstrap-up bootstrap-up-fast dev-api status

# Docker would note the time of each build in the image, which makes it another
# image every time, and the receiver would be replaced where nothing changed.
export BUILDX_NO_DEFAULT_ATTESTATIONS := 1

# The one command: whatever is there, all of Cloud is up afterwards and as this
# checkout has it. It needs Docker and make, and may be run at any time.
#
# What setting up takes is in `halyard-cloud setup`, which runs before the
# programs start. A change that needs a new step of setting up adds it there, or
# here as a line of its own, and never as something to be run by hand.
#
# The follower is stopped first, so that none of an earlier version writes to
# the tables of a later one. The receiver goes on taking lines. No line here
# removes data.
#
# PostgreSQL's image takes the owner's password when the database is first made
# and never again, so the third line sets the one that is given now.
bootstrap-up:
	docker compose build cloud
	docker compose up -d --wait db
	printf '%s\n' '\getenv password POSTGRES_PASSWORD' "ALTER ROLE halyard_cloud PASSWORD :'password';" | \
		docker compose exec -T db psql -q -U halyard_cloud -v ON_ERROR_STOP=1
	docker compose stop follower
	docker compose run --rm -T cloud setup
	docker compose up -d --wait

# Start what is installed, as it is: nothing is built, set up or replaced.
bootstrap-up-fast:
	docker compose up -d --wait --no-build --no-recreate

# The receiver from the code of this checkout, started again when the code
# changes, until Ctrl-C. It takes the place of the one in a container, which
# `make bootstrap-up-fast` brings back; the rest of what is installed is started
# where it is stopped, and is the same.
#
# Compose reads the passwords, as it does for the rest, and the receiver is
# given its own only.
port = 8765
dev-api:
	docker compose up -d --wait --no-build --no-recreate db follower
	docker compose stop receiver
	HALYARD_CLOUD_RECEIVER_DATABASE_URL="postgresql://halyard_cloud_receiver@$$(docker compose port db 5432)/halyard_cloud" \
	PGPASSWORD="$$(docker compose config --environment | sed -n 's/^HALYARD_CLOUD_RECEIVER_PASSWORD=//p')" \
		uv run --locked uvicorn halyard_cloud.receiver:app --port $(port) --reload --reload-dir src

# What each sender has sent.
status:
	@docker compose run --rm -T cloud status
