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

- The operator runs git. Do not commit, push or open a pull request; leave the work in the working
  tree and say what is ready.

## Asking and reporting

- Ask before you decide something the task leaves open.
- Report what you built, what you ran and how it ended, and what you did not do.

## Checking the work

The tests run against a real PostgreSQL, the one the Compose file brings up:

```
docker compose up -d --wait
uv run pytest
```
