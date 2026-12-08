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
# Run from anywhere; it cd's into backend/ so the paths are stable. Keep
# pip-tools pinned to the version CI's drift job uses (7.7.0) so the generated
# bytes match; see CONTRIBUTING.md.
set -euo pipefail

cd "$(dirname "$0")/../backend"

# --all-extras: the lock covers the `dev` extra too, so CI's `.[dev]` install is
#   pinned as tightly as the runtime-only image install.
# --strip-extras: a constraints file cannot carry extras (`uvicorn[standard]`),
#   and the extra's own dependencies are still resolved into the lock.
# --no-header / --no-annotate: pip-compile's default header records the
#   generating Python version, and its "# via" annotation lists can differ
#   between interpreters — either would change the file's bytes (and redden the
#   drift job with an unrelated-looking diff) when a contributor regenerates on
#   a different 3.13/3.14/3.15 Python even though every pin is identical.
#   Dropping both makes the output pure `name==version` lines, byte-stable
#   across interpreters.
# --output-file=constraints.txt: match the checked-in filename; pip-compile
#   reads the existing file so unchanged pins stay put (only forced changes
#   move), which is what makes the drift check stable over time.
exec pip-compile \
  --all-extras \
  --output-file=constraints.txt \
  --strip-extras \
  --no-header \
  --no-annotate \
  pyproject.toml \
  "$@"
