.PHONY: bootstrap-up bootstrap-up-fast status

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
bootstrap-up:
	docker compose build cloud
	docker compose up -d --wait db
	docker compose stop follower
	docker compose run --rm -T cloud setup
	docker compose up -d --wait

# Start what is installed, as it is: nothing is built, set up or replaced.
bootstrap-up-fast:
	docker compose up -d --wait --no-build --no-recreate

# What each sender has sent.
status:
	@docker compose run --rm -T cloud status
