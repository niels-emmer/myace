#!/usr/bin/env bash
# Regenerate the committed backend dependency lock (backend/constraints.txt).
#
# The lock pins every backend dependency (runtime + the `dev` extra, transitive
# included) to an exact version. backend/Dockerfile and every backend CI job
# install *through* it (`pip install ... -c constraints.txt`), so the image and
# CI agree on exact versions instead of re-resolving pyproject's ranges on each
# build. Any change to backend/pyproject.toml's dependencies must regenerate
# this file in the same PR; the `Backend (lockfile drift)` CI job fails when it
# does not. See AGENTS.md rule 46 and docs/deployment.md.
#
# Run from anywhere; it cd's into backend/ so pip-compile's recorded command in
# the header stays stable (the drift check diffs the generated output verbatim).
set -euo pipefail

cd "$(dirname "$0")/../backend"

# --all-extras: the lock covers the `dev` extra too, so CI's `.[dev]` install is
#   pinned as tightly as the runtime-only image install.
# --strip-extras: a constraints file cannot carry extras (`uvicorn[standard]`),
#   and the extra's own dependencies are still resolved into the lock.
# --output-file=constraints.txt: match the checked-in filename; pip-compile
#   reads the existing file so unchanged pins stay put (only forced changes
#   move), which is what makes the drift check stable over time.
exec pip-compile \
  --all-extras \
  --output-file=constraints.txt \
  --strip-extras \
  pyproject.toml \
  "$@"
