.PHONY: bootstrap-up bootstrap-up-fast dev-api dev-screen remove-sender renew-token sender status

# Docker would note the time of each build in the image, which makes it another
# image every time, and the receiver would be replaced where nothing changed.
export BUILDX_NO_DEFAULT_ATTESTATIONS := 1

# One program has a port at a time. Where one that `make dev-api` or
# `make dev-screen` runs has it, whatever would start another says so, and
# begins nothing. The brackets keep this from finding itself.
port = 8765
screen_port = 8766
api = halyard_cloud.receiver:app --port $(port) --reload
screen = halyard_cloud.screen:app --port $(screen_port) --reload
runs = pgrep -f '[u]vicorn $($(1))' >/dev/null
is_running = make dev-$(1) is running. End it with Ctrl-C, then run make $@ again.
not_beside = @if $(call runs,$(1)); then echo "$(is_running)" >&2; exit 1; fi

screen_is_at = @echo "The screen is at http://$$(docker compose port screen 8766)"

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
# and never again, so the line after it sets the one that is given now.
bootstrap-up:
	$(call not_beside,api)
	$(call not_beside,screen)
	docker compose build cloud
	docker compose up -d --wait db
	printf '%s\n' '\getenv password POSTGRES_PASSWORD' "ALTER ROLE halyard_cloud PASSWORD :'password';" | \
		docker compose exec -T db psql -q -U halyard_cloud -v ON_ERROR_STOP=1
	docker compose stop follower
	docker compose run --rm -T cloud setup
	docker compose up -d --wait
	$(screen_is_at)

# Start what is installed, as it is: nothing is built, set up or replaced.
bootstrap-up-fast:
	$(call not_beside,api)
	$(call not_beside,screen)
	docker compose up -d --wait --no-build --no-recreate
	$(screen_is_at)

# The receiver, or the screen, from the code of this checkout, started again when
# the code changes, until Ctrl-C. It takes the place of the one in a container,
# which `make bootstrap-up-fast` brings back; the rest of what is installed is
# started where it is stopped, and is the same. The two can run side by side.
#
# Compose reads the passwords, as it does for the rest, and each is given its
# own only.
unless_runs = $$($(call runs,$(1)) || echo $(2))
dev-api:
	$(call not_beside,api)
	docker compose up -d --wait --no-build --no-recreate db follower $(call unless_runs,screen,screen)
	docker compose stop receiver
	HALYARD_CLOUD_RECEIVER_DATABASE_URL="postgresql://halyard_cloud_receiver@$$(docker compose port db 5432)/halyard_cloud" \
	PGPASSWORD="$$(docker compose config --environment | sed -n 's/^HALYARD_CLOUD_RECEIVER_PASSWORD=//p')" \
		uv run --locked uvicorn $(api) --reload-dir src
dev-screen:
	$(call not_beside,screen)
	docker compose up -d --wait --no-build --no-recreate db follower $(call unless_runs,api,receiver)
	docker compose stop screen
	HALYARD_CLOUD_SCREEN_DATABASE_URL="postgresql://halyard_cloud_screen@$$(docker compose port db 5432)/halyard_cloud" \
	PGPASSWORD="$$(docker compose config --environment | sed -n 's/^HALYARD_CLOUD_SCREEN_PASSWORD=//p')" \
		uv run --locked uvicorn $(screen) --reload-dir src

# What a command takes is given as variables, and it does nothing without them.
all_given = @for each in $(given); do [ -n "$$each" ] || { echo 'Give all of these: $(usage)' >&2; exit 2; }; done

# Make a sender, or give one a new token in place of the one it has. The token
# goes into the file and is not shown. The file is made first, for its owner
# alone, so that no token is made that has nowhere to go.
sender: usage = make sender kind=beacon name="a web server" file=PATH
sender: given = "$$kind" "$$name" "$$file"
sender: command = make-sender "$$kind" "$$name"
renew-token: usage = make renew-token sender=IDENTITY file=PATH
renew-token: given = "$$sender" "$$file"
renew-token: command = renew-token "$$sender"
sender renew-token:
	$(all_given)
	@[ ! -e "$$file" ] || { echo "$$file is there already, and is not written over. Give another file." >&2; exit 1; }
	@(umask 077; : > "$$file")
	@docker compose run --rm -T cloud $(command) > "$$file" || { rm "$$file"; exit 1; }
	@echo "Its token is in $$file, which only you can read. It is kept nowhere else."
	@echo
	@echo "Next:"
	@echo "  1. Put that file where the sender's installation reads it: docs/tokens.md"
	@echo "  2. See that its lines arrive: make status"

# Remove a sender that has sent nothing. One that has sent a line stays.
remove-sender: usage = make remove-sender sender=IDENTITY
remove-sender: given = "$$sender"
remove-sender:
	$(all_given)
	@docker compose run --rm -T cloud remove-sender "$$sender"

# What each sender has sent, and which have sent nothing yet.
status:
	@docker compose run --rm -T cloud status
