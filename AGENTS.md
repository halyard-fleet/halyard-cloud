# Halyard Cloud — working rules for agents

## What goes into the repository

- Everything in the repository is in English, and nothing in it names one project, machine or
  person. Examples are general.
- The simplest thing that works. No framework, layer or setting that the work in hand does not
  need.
- No AI attribution anywhere.

## What arrives is untrusted

- What arrives is untrusted input.
- The token appears in no log and no error.

## Git is the operator's

Git is the operator's. An agent working on the operator's machine commits nothing and leaves its
changes in the working tree. An agent that works through the forge hands its work over as a branch
made from the current `dev/<version>` branch: it never pushes to `main` or to a `dev/` branch, never
merges and never opens a pull request. No commit message or pull request names an AI or a tool as
author.

## Asking and reporting

- Ask before you decide something the task leaves open.
- Report what you built, what you ran and how it ended, and what you did not do.

## Checking the work

The tests run against a real PostgreSQL, the one the Compose file brings up:

```
docker compose up -d --wait
uv run pytest
```
