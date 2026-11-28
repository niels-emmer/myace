# Plan: Pack Impact Check on Pull Requests

Status: **Planned — not started.** Deferred on 2026-11-28 after
`scripts/deploy.sh` shipped; worth building when content PRs are frequent enough
that writing the reconcile impact by hand becomes the bottleneck.

## Problem

Item names are identity (AGENTS.md rule 25). Renaming or removing an item in
`collections/` leaves the old row on every live deployment until reconcile runs,
and reconcile then soft-deletes it. A reviewer reading a content diff cannot see
that: a renamed heading looks like a one-line edit. Today the author works it
out by hand and writes it into the PR description (the four `dev-writing` rules
removed in #237, the five AWS and GCP items renamed in #238, and "every pack
differs" for the mechanical `pi-dev` compatibility edit in #239). That is easy to
get wrong and easy to skip.

## Goal

A PR that touches `collections/**` or `backend/app/services/seed_collections.py`
gets one comment saying what merging it would do to a deployment that matches
`main`, per pack:

- items **added**;
- items **removed or renamed**, flagged "soft-deleted on every live deployment at
  the next reconcile" (a rename is a remove plus an add by design);
- items whose **text changed** (count, and the names);
- **registry** changes (name, category, description, relations), flagged "needs
  `--update-metadata`";
- the item-count change.

It warns, and never blocks, when:

- something is removed or renamed and `CHANGELOG.md` does not mention it;
- the diff touches many packs at once, so a reviewer knows it is one mechanical
  edit rather than many.

Non-goals: checking that a pack's claims are true; knowing the state of any
particular server (manual database edits, in-app changes); gating merges.

## Design

### A script, not a database

`scripts/pack_impact.py <base_dir> <head_dir>`:

1. Scan both versions of `collections/` with the existing seed parsers
   (`_scan_seeded_collection`, so the on-disk format stays in sync with what
   seeding and reconcile understand).
2. Compare items by name per pack, using the same `CONTENT_FIELDS` reconcile
   compares (`seed_reconcile.py`), so "text changed" here means exactly what it
   means there.
3. Diff the registries. The registry is Python code, so each checkout dumps its
   `STARTER_COLLECTIONS` and `COMMUNITY_CONTRIBUTED_COLLECTIONS` to JSON in a
   separate subprocess and the script diffs the two. Importing both in one
   process would collide on module names.
4. Render Markdown.

No database is involved, so it should run in seconds. The alternative of seeding
a throwaway database from `main` and running reconcile against the PR's files
gives the same item answer but needs the base branch's code and a fixture
database for no extra information.

### CI wiring

A new job in `.github/workflows/ci.yml`, **not** a required check (so it cannot
block merges and cannot trip the "required check never reported" trap in
AGENTS.md rule 9):

- runs only when the changed paths include `collections/**` or the registry;
- checks out `main` into one directory and the PR head into another;
- posts or updates one sticky comment (find-and-edit by a hidden marker, so a
  push does not add a new comment).

The comment is generated text from the PR's own checkout, and PR comments from
forks need care: use `pull_request` (read-only token) and write the result to the
job summary if the token cannot comment, rather than switching to
`pull_request_target`.

## Tests

`backend/tests/test_pack_impact.py`, on throwaway directories, in the style of
`test_deploy_script.py`:

- a rename reports one removal and one addition;
- a removal is flagged as a soft-delete;
- a text-only edit reports "changed", not removed;
- a registry-only change is flagged for `--update-metadata`;
- an untouched pack is absent from the report;
- a missing base directory fails loudly instead of reporting everything as new.

## Effort

About half a day, mostly the script and its tests.

## Related, not planned here

Ideas from the same discussion, not designed yet: path-aware CI so content-only
PRs skip the frontend, MCP, CLI and Docker-build steps (skip steps inside jobs,
never whole required jobs); a scheduled run of `scripts/deploy.sh --check` to
alert on pack drift; and tagging only code releases so the CLI release workflow
does not rebuild identical binaries for content-only releases.
