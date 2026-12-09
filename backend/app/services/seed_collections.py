"""Seed the database with starter Collections/Artifacts shipped in the repo's collections/ dir.

collections/base/<slug>/ and collections/additional/<slug>/ hold hand-authored
example content in the same on-disk shape the scanner already reads (skills/,
agents/, commands/, AGENTS.md) and reuses its exact per-file parsers — see
_scan_seeded_collection() below for why this doesn't go through
scanner.scan_directory() itself. This module walks those directories and
turns them into Collection/Artifact rows, owned by a dedicated system
account, on every backend startup. Most are seeded as starter packs
(is_starter_pack=True); a small set of highly-specialized add-ons is seeded
from COMMUNITY_CONTRIBUTED_COLLECTIONS with is_starter_pack=False so they
classify as community packs. It's idempotent: each collection is looked up by
its stable seed:// git_url before insertion, so repeated boots/restarts and
multi-replica startups never create duplicates.
"""

import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import NotRequired, TypedDict
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.config import settings
from app.models.artifact import Artifact, counts_toward_total
from app.models.collection import Collection
from app.models.user import User
from app.services.scanner import (
    _parse_agent_file,
    _parse_agents_md,
    _parse_command_file,
    _parse_opencode_json,
    _parse_permissions_json,
    _parse_skill_file,
)

logger = logging.getLogger("myace")

class PackMeta(TypedDict):
    """Registry entry for one seeded pack.

    `layers_on` names packs this one assumes are in the same setup (the cloud
    add-ons layer on `iac-expert`); `pairs_with` is a softer suggestion. Both
    hold registry slugs and are advisory only, like `handoff_to` (rule 34):
    nothing enforces them, and a slug that does not resolve on a deployment is
    dropped when the API resolves them.
    """

    name: str
    category: str
    description: str
    layers_on: NotRequired[list[str]]
    pairs_with: NotRequired[list[str]]


def relations_json(meta: PackMeta) -> str | None:
    """Encode a registry entry's relations for `Collection.relations` (NULL if none)."""
    layers_on = list(meta.get("layers_on", []))
    pairs_with = list(meta.get("pairs_with", []))
    if not layers_on and not pairs_with:
        return None
    return json.dumps({"layers_on": layers_on, "pairs_with": pairs_with})


SYSTEM_USER_EMAIL = "starter-packs@myace.local"
SYSTEM_USER_DISPLAY_NAME = "MyACE Starter Packs"

STARTER_COLLECTIONS: dict[str, dict[str, PackMeta]] = {
    "base": {
        "vibecoder": {
            "name": "Vibecoder",
            "category": "Base Profiles",
            "description": (
                "For solo or prototype work where speed matters more than process. "
                "Minimal gates, broad tool access, and a ship-then-iterate mindset — "
                "with guardrails on secrets and destructive commands."
            ),
        },
        "software-engineer": {
            "name": "Software Engineer",
            "category": "Base Profiles",
            "description": (
                "For production code that must be tested, reviewed, and documented. "
                "A gated multi-agent pipeline (build, verify, security, review, docs) "
                "plus a file-based memory system to carry context across sessions."
            ),
        },
        "data-scientist": {
            "name": "Data Scientist",
            "category": "Base Profiles",
            "description": (
                "For ML and data work that must be reproducible. Notebook-first "
                "exploration, mandatory experiment tracking, data-validation gates, "
                "and rigorous model evaluation before anything ships."
            ),
        },
        "devops-engineer": {
            "name": "DevOps Engineer",
            "category": "Base Profiles",
            "description": (
                "For infrastructure, CI/CD, and platform work that must be safe and "
                "reproducible. A gated multi-agent pipeline (build, verify, security, "
                "review, docs) specialized for IaC (Terraform/Bicep), DevSecOps, "
                "observability, and incident response."
            ),
        },
    },
    "additional": {
        "frontend": {
            "name": "Frontend Specialist",
            "category": "Frontend",
            "pairs_with": ["accessibility"],
            "description": (
                "For building and maintaining UI code. Component and accessibility "
                "conventions, plus a rule that nothing is done until it's been "
                "visually verified in the running app."
            ),
        },
        "backend": {
            "name": "Backend Specialist",
            "category": "Backend",
            "description": (
                "For service and API code. Clean API design, reversible database "
                "migrations, and test coverage that actually guards the behavior."
            ),
        },
        "iac-expert": {
            "name": "Infrastructure as Code Expert",
            "category": "Infrastructure",
            "pairs_with": ["devops-engineer"],
            "description": (
                "For managing infrastructure as code across any cloud. Consistent "
                "naming and invariants, approval-gated applies, documented "
                "exceptions, and review against the well-architected pillars."
            ),
        },
        "azure": {
            "name": "Azure Cloud Architect",
            "category": "Infrastructure",
            "layers_on": ["iac-expert"],
            "pairs_with": ["devops-engineer"],
            "description": (
                "For Azure infrastructure and governance. Well-architected pillars, "
                "landing zones, Entra ID identity, and Azure Policy/Defender security "
                "posture. Layers on the cloud-agnostic iac-expert collection."
            ),
        },
        "aws": {
            "name": "AWS Cloud Architect",
            "category": "Infrastructure",
            "layers_on": ["iac-expert"],
            "pairs_with": ["devops-engineer"],
            "description": (
                "For AWS infrastructure and governance. Well-architected pillars, "
                "landing zones, IAM identity, and Security Hub/GuardDuty/Config "
                "posture. Layers on the cloud-agnostic iac-expert collection."
            ),
        },
        "gcp": {
            "name": "Google Cloud Architect",
            "category": "Infrastructure",
            "layers_on": ["iac-expert"],
            "pairs_with": ["devops-engineer"],
            "description": (
                "For Google Cloud infrastructure and governance. Well-Architected "
                "pillars, landing zones, IAM/service-account identity, "
                "and Security Command Center posture. Layers on the cloud-agnostic "
                "iac-expert collection."
            ),
        },
        "auditor": {
            "name": "Security Auditor",
            "category": "Governance & Security",
            "description": (
                "For reviewing code and infrastructure for security issues before "
                "merge. Read-only, checklist-driven review of auth, injection, "
                "secrets, and data handling — grounded in OWASP and NIST."
            ),
        },
        "editor": {
            "name": "Documentation Editor",
            "category": "Documentation",
            "description": (
                "For keeping documentation accurate to the code and worth following. "
                "Read-only specialist that updates README, AGENTS/CLAUDE, and inline "
                "docs in the same change set, writes docs an agent can execute, and "
                "keeps every claim traceable to its source."
            ),
        },
        "dev-writing": {
            "name": "Developer Writing",
            "category": "Documentation",
            "description": (
                "For the text developers publish under their own name. Review "
                "comments and replies, PR descriptions, code comments, commit "
                "subjects, and status messages, written in a plain, short, specific "
                "voice. A style guide only; it never changes AI-authorship marking."
            ),
        },
        "fullstack": {
            "name": "Full-Stack Developer",
            "category": "Frontend",
            "description": (
                "For features that span frontend and backend. Contract-first "
                "development, shared type boundaries, and correctness that holds "
                "across the whole stack, not just one layer."
            ),
        },
        "devops": {
            "name": "DevOps / Platform Engineer",
            "category": "Infrastructure",
            "pairs_with": ["devops-engineer"],
            "description": (
                "For CI/CD, containers, and platform tooling. Pipeline design, "
                "container builds, observability, incident response, and release "
                "gates that keep deploys safe and repeatable."
            ),
        },
        "java-spring": {
            "name": "Java / Spring Developer",
            "category": "Languages & Platforms",
            "pairs_with": ["software-engineer"],
            "description": (
                "For Java and Spring Boot services. Layered architecture, dependency "
                "injection discipline, Spring conventions, and reproducible builds."
            ),
        },
        "spec-driven-dev": {
            "name": "Spec-Driven Development",
            "category": "Process & Methodology",
            "description": (
                "For underspecified feature requests that need a written spec before "
                "code. A clarify-plan-analyze workflow with testable acceptance "
                "criteria and a cross-check gate before implementation starts."
            ),
        },
        "ai-engineering": {
            "name": "AI / LLM Engineering",
            "category": "AI/LLM Engineering",
            "pairs_with": ["software-engineer"],
            "description": (
                "For building features around LLMs. Prompt iteration backed by evals, "
                "treating model output as untrusted input, and deliberate "
                "context-window curation — grounded in the 12-factor-agents principles."
            ),
        },
        "database": {
            "name": "Database Specialist",
            "category": "Backend",
            "description": (
                "For schema, migration, and query work that must stay correct and "
                "fast as data grows. Constraint-driven schema design, safe "
                "migrations, index discipline, and explicit data-integrity decisions."
            ),
        },
        "qa-testing": {
            "name": "QA / Test Engineer",
            "category": "Process & Methodology",
            "description": (
                "For keeping the test suite a real safety net. Test strategy at the "
                "right level, failure-mode coverage, deterministic automation, and "
                "a regression test with every bug fix."
            ),
        },
        "git-practices": {
            "name": "Git Practices",
            "category": "Process & Methodology",
            "description": (
                "For teams that want a clean, reviewable history. Branching and "
                "commit conventions, a pre-commit gate that catches secrets and "
                "broken tests, and a repeatable release flow built on the GitHub CLI."
            ),
        },
        "design-and-scaffold": {
            "name": "Design & Scaffold",
            "category": "Process & Methodology",
            "description": (
                "For starting something new with the right shape. A structured design "
                "interrogation before code, a day-one repository scaffold, dependency "
                "due diligence, and durable decision and handoff records."
            ),
        },
        "self-hosted-deploy": {
            "name": "Self-Hosted Deployment",
            "category": "Infrastructure",
            "description": (
                "For shipping a small app you can actually operate. The "
                "single-container plus SQLite archetype, with dev/prod compose "
                "layering, hardening, and health checks that keep it safe."
            ),
        },
        "enterprise-ai-governance": {
            "name": "Enterprise AI Governance",
            "category": "Governance & Security",
            "description": (
                "For organizations that need AI work to be accountable. Declared "
                "guardrails for destructive and production actions, sensitivity-based "
                "model routing with a zero-egress path, and an audit trail that "
                "separates AI-authored from human-authored changes."
            ),
        },
        "python-developer": {
            "name": "Python Developer",
            "category": "Languages & Platforms",
            "pairs_with": ["software-engineer"],
            "description": (
                "For Python services, libraries and scripts. Typed public APIs, "
                "boundary validation, locked dependencies, safe handling of "
                "untrusted input, and pytest practice. Layers on a base pack."
            ),
        },
        "typescript-node": {
            "name": "TypeScript / Node Developer",
            "category": "Languages & Platforms",
            "pairs_with": ["software-engineer"],
            "description": (
                "For TypeScript and Node.js services, libraries and CLIs. Strict "
                "compiler settings, runtime validation at boundaries, promise and "
                "process safety, and npm supply-chain hygiene. Layers on a base "
                "pack."
            ),
        },
        "kubernetes": {
            "name": "Kubernetes Engineer",
            "category": "Infrastructure",
            "pairs_with": ["devops-engineer", "iac-expert"],
            "description": (
                "For Kubernetes manifests, Helm and Kustomize. Least-privilege "
                "pods, resources and probes, RBAC and network policy, secrets "
                "handling, and confirm-before-apply rollouts with a rollback plan."
            ),
        },
        "accessibility": {
            "name": "Accessibility",
            "category": "Frontend",
            "pairs_with": ["frontend", "fullstack"],
            "description": (
                "For accessible web UI to WCAG 2.2 AA. Semantic HTML first, "
                "keyboard and focus rules, labels and contrast, accessible forms "
                "and authentication, and a tested-not-assumed review method."
            ),
        },
        "observability-sre": {
            "name": "Observability & Incident Review",
            "category": "Infrastructure",
            "pairs_with": ["devops-engineer", "devops"],
            "description": (
                "For telemetry, SLOs, alerting and incident review. Standard "
                "logging, metrics and tracing conventions, symptom-based owned "
                "alerts, no secrets in telemetry, and blameless postmortems with "
                "tracked actions."
            ),
        },
        "privacy-data-protection": {
            "name": "Privacy & Data Protection",
            "category": "Governance & Security",
            "pairs_with": ["eu-ai-act", "auditor"],
            "description": (
                "For software that handles personal data, built around the EU GDPR. "
                "Data inventory, minimisation and retention, no personal data in "
                "logs or prompts, subject-request and breach runbooks, and DPIA "
                "drafts. Drafts only, never legal advice."
            ),
        },
    },
}

# Highly-specialized add-ons that ship on the community shelf rather than as
# starter packs. Content and metadata are identical in shape to a starter
# entry and live in the same `collections/additional/<slug>/` directory, but
# these are seeded with `is_starter_pack=False` (still public + published +
# approved) so `packSource()` classifies them as Community and the Home /
# landing highlights have real content to show. Moving a slug between the two
# maps reclassifies the existing seeded row in place — see
# `seed_starter_collections()` — so don't add the same slug to both.
COMMUNITY_CONTRIBUTED_COLLECTIONS: dict[str, dict[str, PackMeta]] = {
    "additional": {
        "eu-ai-act": {
            "name": "EU AI Act Compliance",
            "category": "Governance & Security",
            "pairs_with": ["privacy-data-protection", "auditor"],
            "description": (
                "For assessing AI systems against the EU AI Act (Regulation "
                "2024/1689). Risk-tier classification, high-risk/transparency/GPAI "
                "obligation reviews, and compliance documentation drafts."
            ),
        },
        "scaleway": {
            "name": "Scaleway Cloud Architect",
            "category": "Infrastructure",
            "layers_on": ["iac-expert"],
            "pairs_with": ["devops-engineer"],
            "description": (
                "For Scaleway infrastructure and governance. Organization/project "
                "structure, IAM permission scoping, VPC/private-network topology, "
                "security groups, and WAF edge protection. Layers on the "
                "cloud-agnostic iac-expert collection."
            ),
        },
        "ios-developer": {
            "name": "iOS Developer",
            "category": "Languages & Platforms",
            "pairs_with": ["software-engineer"],
            "description": (
                "For building iOS apps. SwiftUI-first development, state management "
                "patterns, offline-first architecture, and App Store readiness."
            ),
        },
        "android-developer": {
            "name": "Android Developer",
            "category": "Languages & Platforms",
            "pairs_with": ["software-engineer"],
            "description": (
                "For building Android apps. Jetpack Compose-first development, state "
                "hoisting, lifecycle-aware architecture, and Play Store readiness."
            ),
        },
        "go-developer": {
            "name": "Go Developer",
            "category": "Languages & Platforms",
            "pairs_with": ["software-engineer"],
            "description": (
                "For Go services, libraries and CLIs. Explicit error handling, "
                "context propagation, goroutine ownership, module hygiene with "
                "vulnerability checks, and race-clean table-driven tests."
            ),
        },
        "rust-developer": {
            "name": "Rust Developer",
            "category": "Languages & Platforms",
            "pairs_with": ["software-engineer"],
            "description": (
                "For Rust services, libraries and CLIs. Typed errors, a strict "
                "unsafe policy, clippy and format gates, async care, and Cargo "
                "supply-chain checks."
            ),
        },
        "cyd-macropad": {
            "name": "CYD Macropad",
            "category": "Tools & Devices",
            "description": (
                "For giving any agent a physical desk surface. Drives a CYD "
                "(ESP32 touchscreen) over its REST/MCP API to show dashboards and "
                "progress, push alerts, and ask the human yes/no or up-to-four-choice "
                "questions with answer buttons — with offline-safe, timeout-aware "
                "patterns for live sessions."
            ),
        },
    },
}


def _scan_seeded_collection(collection_dir: Path) -> list[dict]:
    """Parse one starter-collection directory into canonical artifact dicts.

    Mirrors scanner.scan_directory()'s skills/agents/commands/AGENTS.md walk
    and reuses its exact per-file parsers, but skips scanner._resolve_path()'s
    scan_root confinement — that check exists to sandbox arbitrary,
    user-supplied paths from the local-machine-scan API route. collection_dir
    here is always one of our own hardcoded STARTER_COLLECTIONS or
    COMMUNITY_CONTRIBUTED_COLLECTIONS entries, never
    derived from user input, so that confinement doesn't apply.
    """
    artifacts: list[dict] = []

    skills_dir = collection_dir / "skills"
    if skills_dir.is_dir():
        for skill_dir in sorted(skills_dir.iterdir()):
            if skill_dir.is_dir():
                skill_file = skill_dir / "SKILL.md"
                if skill_file.exists():
                    artifact = _parse_skill_file(skill_file)
                    if artifact:
                        artifacts.append(artifact)

    agents_dir = collection_dir / "agents"
    if agents_dir.is_dir():
        for agent_file in sorted(agents_dir.glob("*.md")):
            artifact = _parse_agent_file(agent_file)
            if artifact:
                artifacts.append(artifact)

    commands_dir = collection_dir / "commands"
    if commands_dir.is_dir():
        for cmd_file in sorted(commands_dir.glob("*.md")):
            artifact = _parse_command_file(cmd_file)
            if artifact:
                artifacts.append(artifact)

    agents_md = collection_dir / "AGENTS.md"
    if agents_md.exists():
        artifacts.extend(_parse_agents_md(agents_md))

    opencode_json = collection_dir / "opencode.json"
    if opencode_json.exists():
        artifacts.extend(_parse_opencode_json(opencode_json))

    permissions_json = collection_dir / "permissions.json"
    if permissions_json.exists():
        artifacts.extend(_parse_permissions_json(permissions_json))

    return artifacts


def artifact_from_scanned(collection_id: UUID, item: dict) -> Artifact:
    """Build an Artifact row from one dict returned by `_scan_seeded_collection()`.

    Shared by the initial seed and by `seed_reconcile`, so a re-imported pack
    produces exactly the row shape the first import did. The JSON-text columns
    (`target_compatibility`, `tags`, `handoff_to`) and their `NULL` vs `"[]"`
    distinction are the easy thing to get wrong twice (AGENTS.md rule 34).
    """
    return Artifact(
        collection_id=collection_id,
        artifact_type=item["artifact_type"],
        name=item["name"],
        version=item.get("version", "1.0.0"),
        priority=item.get("priority", 50),
        target_compatibility=json.dumps(item.get("target_compatibility", [])),
        tags=json.dumps(item.get("tags", [])),
        description=item.get("description", ""),
        body=item.get("body", ""),
        file_path=item.get("file_path", ""),
        handoff_to=(
            json.dumps(item["handoff_to"]) if item.get("handoff_to") is not None else None
        ),
        permissions=(
            json.dumps(item["permissions"]) if item.get("permissions") is not None else None
        ),
    )


async def get_or_create_system_user(session: AsyncSession) -> User:
    """Idempotently fetch (or create) the owner account for starter-pack content.

    password_hash stays None so this account can never authenticate via
    /auth/login, which requires a hash to verify against — it exists purely
    to satisfy Collection.owner_id's NOT NULL foreign key.
    """
    result = await session.execute(select(User).where(User.email == SYSTEM_USER_EMAIL))
    user = result.scalar_one_or_none()
    if user is not None:
        return user

    user = User(
        email=SYSTEM_USER_EMAIL,
        display_name=SYSTEM_USER_DISPLAY_NAME,
        password_hash=None,
        is_active=True,
        is_admin=False,
    )
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def seed_starter_collections(session: AsyncSession) -> None:
    """Idempotently seed starter and community-contributed Collections/Artifacts.

    Safe to call on every backend startup — each seeded collection is matched
    by its stable `seed://<collection_type>/<slug>` `git_url` before
    insertion, so nothing is ever duplicated. Matching on the seed ref (rather
    than `(name, is_starter_pack)`) also lets a slug move between
    `STARTER_COLLECTIONS` and `COMMUNITY_CONTRIBUTED_COLLECTIONS`: the
    existing row is reclassified in place instead of being duplicated.
    """
    collections_root = Path(settings.collections_root)
    if not collections_root.is_dir():
        # Not a misconfiguration — e.g. the backend running outside Docker
        # without COLLECTIONS_ROOT set. No starter packs, nothing else changes.
        logger.info(
            "Starter collections directory not found at %s — skipping seed.", collections_root
        )
        return

    system_user: User | None = None

    seeded_sets = (
        (True, STARTER_COLLECTIONS),
        (False, COMMUNITY_CONTRIBUTED_COLLECTIONS),
    )

    for is_starter_pack, collection_types in seeded_sets:
        for collection_type, collections in collection_types.items():
            type_dir = collections_root / collection_type
            for slug, meta in collections.items():
                collection_dir = type_dir / slug
                if not collection_dir.is_dir():
                    logger.warning(
                        "Seeded collection directory missing: %s — skipping.", collection_dir
                    )
                    continue

                seed_url = f"seed://{collection_type}/{slug}"
                existing = (
                    await session.execute(
                        select(Collection).where(Collection.git_url == seed_url)
                    )
                ).scalars().first()
                if existing is not None:
                    # The collection already exists. Reconcile only its
                    # classification: a slug moved between the starter and
                    # community maps must flip its flag here, not be
                    # duplicated. Its artifacts are left untouched — that's
                    # the in-place-content-edit gap documented in rule 25.
                    if existing.is_starter_pack != is_starter_pack:
                        existing.is_starter_pack = is_starter_pack
                        session.add(existing)
                        await session.commit()
                        logger.info(
                            "Reclassified seeded collection %r as %s.",
                            meta["name"],
                            "starter" if is_starter_pack else "community",
                        )
                    continue

                if system_user is None:
                    system_user = await get_or_create_system_user(session)

                scanned = _scan_seeded_collection(collection_dir)

                collection = Collection(
                    owner_id=system_user.id,
                    name=meta["name"],
                    description=meta["description"],
                    git_url=seed_url,
                    collection_type=collection_type,
                    visibility="public",
                    published=True,
                    moderation_status="approved",
                    category=meta["category"],
                    relations=relations_json(meta),
                    content_updated_at=datetime.now(UTC),
                    is_starter_pack=is_starter_pack,
                    artifact_count=sum(
                        1 for item in scanned
                        if counts_toward_total(item["artifact_type"], item["name"])
                    ),
                )
                session.add(collection)
                await session.commit()
                await session.refresh(collection)

                for item in scanned:
                    session.add(artifact_from_scanned(collection.id, item))

                await session.commit()
                logger.info(
                    "Seeded %s collection %r (%s) with %d artifacts.",
                    "starter" if is_starter_pack else "community",
                    meta["name"],
                    collection_type,
                    len(scanned),
                )
