# Base pack content audit

> **Status: pass 1 done (read-only audit plus a first batch of fixes).**
> Audited 2026-12-22 on branch `chore/seed-content-audit` against main
> (5dcd12c). All four base packs (`collections/base/`: vibecoder,
> software-engineer, data-scientist, devops-engineer) were read in full. The
> add-on packs were covered by [addon-pack-quality-audit.md](addon-pack-quality-audit.md)
> and are out of scope here. Compiled output (MCP `download_pack`, adapters)
> was **not** sampled; findings come from source files, a link/handoff script
> and the test suite.

## Fixed in this pass

| # | Pack | Defect | Fix |
|---|---|---|---|
| F1 | devops-engineer | `verify` cited a `test-patterns` skill and `plan` an `architecture-review` skill; neither ships in this pack (dangling) | `verify` now points at the Testing Discipline rule; `plan` inlines the design-note content |
| F2 | software-engineer, devops-engineer | `memory-system` (shared) cited `test-patterns`, which DevOps lacks | cites the Testing Discipline rule, which both packs carry |
| F3 | software-engineer, devops-engineer | `debugger` had no inbound handoff: no agent routed a bug or incident to it | orchestrators list it in `handoff_to` and route bug reports/incidents to it first |
| F4 | devops-engineer | "Fix forward, then fix backward ... (rollback)" mislabels rollback as fix-forward, and contradicts `pipeline-design` ("Rollback over fix-forward") | rule and skill reworded: restore first (roll back, fail over, mitigate), investigate after |
| F5 | devops-engineer | `iac-patterns` named a skill in another pack (`iac-expert`) as if present | made conditional on the add-on being composed |
| F6 | devops-engineer | `pipeline-design` had nothing on securing the pipeline itself | item 9: SHA-pinned actions, least-privilege token, OIDC |
| F7 | devops-engineer | `deploy-live-debug` builds on the host, against `pipeline-design`'s "never rebuild"; rollback ran a hard reset with no approval statement | skill names itself the single-host variant; rollback to the recorded point is covered by the step-5 approval, anything else needs a new yes |
| F8 | devops-engineer | "Plan Before Apply" is enforced for terraform/tofu/pulumi only, though the rule names Bicep and CloudFormation | added ask rules for terragrunt, kubectl apply/delete, helm install/upgrade/uninstall, aws cloudformation deploy/delete-stack, az group delete (restrict-only; match semantics not verified against a real binary) |
| F9 | data-scientist | `data-explorer` lists `data-privacy-reviewer` in `handoff_to` but never says when; three agents lacked the no-subagent fallback | prose and fallback sentences added |
| F10 | vibecoder | `quick-reviewer` had no caller (`local-build` handed off to nobody); commit subject length ~50 in `git-workflow` vs ~65 in `commit-format` | `local-build` offers `quick-reviewer` before non-trivial pushes; lengths aligned to ~65 |

## Open findings (not changed)

- **M** software-engineer *Schema And Migration Safety* says `downgrade()`, which
  is Alembic vocabulary in a portable rule (the "or equivalent" saves it).
- **M** software-engineer `security-checklist` has no SSRF, unsafe
  deserialization, or logging/monitoring categories, although `security-auditor`
  walks the diff for deserialization.
- **M** devops-engineer has no `test-patterns`/`architecture-review` skills; its
  Testing Discipline rule is the only guidance. Infra testing (policy tests,
  plan assertions, smoke tests) deserves a skill. Content decision.
- **M** data-scientist has a *Monitor What Matters* rule but no monitoring skill,
  and no model-card / documentation skill. `evaluate` says to run the held-out
  test set without separating validation from test use (repeated test-set tuning).
- **L** `verify` (SE, DevOps) step 8 and `docs-writer` both append the decision
  log entry; one should own it. DevOps `verify` steps 1 and 4 overlap on lint.
- **L** vibecoder `git-workflow` says push directly for low-stakes work while the
  *Secrets And Destructive Actions* rule says confirm before pushing to shared or
  default branches; `ship` step 6 reconciles them, the skill does not say so.
- **L** `iac-patterns` covers Terraform and Bicep only, while the IaC rule lists
  CloudFormation and Pulumi; no mention of saved-plan = applied-plan or deletion
  protection for stateful resources.

## Verified

- `scripts/sync_shared_core.py --check`, the pack-content tests and a handoff and
  skill-reference script (every `handoff_to` resolves; no orphan agents; no
  reference to a skill missing from its own pack).

## Not verified

- Compiled output on any framework; real behaviour of the new permission globs.
- Seeded deployments only pick these edits up through
  `reconcile_seeded_collections --apply --update-content` (rule 25).
