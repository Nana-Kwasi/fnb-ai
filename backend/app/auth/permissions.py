"""What each role inside a bank is allowed to see and do.

The problem this solves
-----------------------
Roles were one dimension: owner > editor > viewer. That answers "how much can this person
change" and says nothing about "which part of the bank do they work in". So a fraud manager
added to a bank had to be made an `editor`, which also handed them the care agent inbox — every
customer conversation, including the escalations — and the knowledge base, and model training.
A bank will not accept that, and it is the wrong default even if they did: a person should see
the part of the system they are accountable for.

So permissions are two-dimensional here:

    DOMAIN   fraud | care | models | knowledge | reports | admin
    ACTION   view  (read it)  |  work (act on the day-to-day)  |  manage (change how it behaves)

A capability is `domain.action`. A role is a named bundle of capabilities. Screens and
endpoints ask for a capability, never for a role name — that way adding a role is a data change
here rather than an edit spread across the codebase.

Why the legacy roles are still first-class
------------------------------------------
`owner`, `editor` and `viewer` are defined below in terms of the same capabilities, with the
breadth they already had. Every existing `require_platform_roles({"editor","owner"})` call site
keeps working unchanged, and the new roles are mapped onto an equivalent LEVEL so they satisfy
those checks too. Migrating 128 call sites to capabilities in one change would be a large,
risky diff that adds no safety on its own — the domain separation is enforced where it is
actually visible: the navigation, the screens, and the routers that own a domain.
"""
from __future__ import annotations

from typing import Dict, FrozenSet, List

# ── Capabilities ──────────────────────────────────────────────────────────────────────
# Kept as plain strings so they can travel to the browser in /me and gate the UI directly.

FRAUD_VIEW = "fraud.view"          # see the fraud desk, cases, scores
FRAUD_WORK = "fraud.work"          # take, resolve and act on fraud cases
FRAUD_MANAGE = "fraud.manage"      # thresholds, rules, policy — how fraud behaves

CARE_VIEW = "care.view"            # see conversations and care health
CARE_WORK = "care.work"            # answer customers, work the agent inbox
CARE_MANAGE = "care.manage"        # tone, escalation policy, business hours

MODELS_VIEW = "models.view"        # registry, model cards, observability
MODELS_MANAGE = "models.manage"    # train, register, promote, calibrate

KNOWLEDGE_VIEW = "knowledge.view"
KNOWLEDGE_MANAGE = "knowledge.manage"   # upload and remove documents

REPORTS_VIEW = "reports.view"
REPORTS_MANAGE = "reports.manage"  # build and edit report presets, run report jobs

# Data-protection actions, separated from ordinary admin because their blast radius is
# different in kind. Erasure is irreversible and export hands a person's whole record to
# whoever asked; neither belongs to "can edit things".
DATA_EXPORT = "data.export"        # subject access request — read, but a serious read
DATA_ERASE = "data.erase"          # right to erasure — irreversible

ADMIN_USERS = "admin.users"        # add and remove people, set their roles
ADMIN_BANKS = "admin.banks"        # onboard a new bank — platform-level, not bank-level
ADMIN_OPS = "admin.ops"            # cutover, strict-mode flags, ops levers

ALL_CAPABILITIES: FrozenSet[str] = frozenset({
    FRAUD_VIEW, FRAUD_WORK, FRAUD_MANAGE,
    CARE_VIEW, CARE_WORK, CARE_MANAGE,
    MODELS_VIEW, MODELS_MANAGE,
    KNOWLEDGE_VIEW, KNOWLEDGE_MANAGE,
    REPORTS_VIEW, REPORTS_MANAGE,
    DATA_EXPORT, DATA_ERASE,
    ADMIN_USERS, ADMIN_BANKS, ADMIN_OPS,
})

_VIEW_ONLY: FrozenSet[str] = frozenset({
    FRAUD_VIEW, CARE_VIEW, MODELS_VIEW, KNOWLEDGE_VIEW, REPORTS_VIEW,
})


# ── Roles ─────────────────────────────────────────────────────────────────────────────
# `level` exists only so the legacy require_platform_roles() checks keep passing: a role with
# level "editor" is accepted anywhere {"editor","owner"} is required. It is deliberately NOT
# what decides visibility — capabilities are.

ROLES: Dict[str, dict] = {
    # ── Platform-wide (existing, unchanged in breadth) ──
    "owner": {
        "legacy": True,
        "label": "Owner",
        "level": "owner",
        "scope": "platform",
        "description": "Full control of the platform and every bank on it.",
        "capabilities": ALL_CAPABILITIES,
    },
    "editor": {
        "legacy": True,
        "label": "Editor",
        "level": "editor",
        "scope": "bank",
        "description": "Can change anything within their assigned banks, except user accounts.",
        "capabilities": ALL_CAPABILITIES - {ADMIN_USERS, ADMIN_BANKS},
    },
    "viewer": {
        "legacy": True,
        "label": "Viewer",
        "level": "viewer",
        "scope": "bank",
        "description": "Read-only across their assigned banks.",
        "capabilities": _VIEW_ONLY,
    },

    # ── Bank-side functional roles ──
    "bank_admin": {
        "label": "Bank administrator",
        "level": "editor",
        "scope": "bank",
        "description": "Runs their bank on the platform, including adding their own staff.",
        "capabilities": ALL_CAPABILITIES - {ADMIN_BANKS},
    },
    "fraud_manager": {
        "label": "Fraud manager",
        "level": "editor",
        "scope": "bank",
        "description": (
            "Owns fraud outcomes: works cases and sets the thresholds and rules behind them. "
            "Sees model performance because thresholds depend on it. No customer conversations."
        ),
        "capabilities": frozenset({
            FRAUD_VIEW, FRAUD_WORK, FRAUD_MANAGE,
            MODELS_VIEW, MODELS_MANAGE,
            REPORTS_VIEW, REPORTS_MANAGE,
        }),
    },
    "fraud_analyst": {
        "label": "Fraud analyst",
        "level": "editor",
        "scope": "bank",
        "description": (
            "Works the fraud queue day to day. Can resolve cases but not change the thresholds "
            "that create them — the person doing the work should not be able to quietly widen "
            "the net that measures them."
        ),
        "capabilities": frozenset({FRAUD_VIEW, FRAUD_WORK, MODELS_VIEW, REPORTS_VIEW}),
    },
    "care_manager": {
        "label": "Customer care manager",
        "level": "editor",
        "scope": "bank",
        "description": "Owns the care channel: the agent inbox, tone, escalation policy and the knowledge base.",
        "capabilities": frozenset({
            CARE_VIEW, CARE_WORK, CARE_MANAGE,
            KNOWLEDGE_VIEW, KNOWLEDGE_MANAGE,
            MODELS_VIEW, REPORTS_VIEW, REPORTS_MANAGE,
        }),
    },
    "care_agent": {
        "label": "Customer care agent",
        "level": "editor",
        "scope": "bank",
        "description": (
            "Answers customers and works handoffs. Reads the knowledge base but cannot change "
            "it, and never sees the fraud desk."
        ),
        "capabilities": frozenset({CARE_VIEW, CARE_WORK, KNOWLEDGE_VIEW}),
    },
    "compliance": {
        "label": "Compliance / risk",
        "level": "viewer",
        "scope": "bank",
        "description": (
            "Reads everything and changes nothing. Exists because a model-risk or audit function "
            "needs the fairness and lineage evidence without being able to alter it. Can "
            "export a customer's record to answer a subject access request, but not erase one."
        ),
        "capabilities": _VIEW_ONLY | {DATA_EXPORT},
    },
}

# Which legacy level a role satisfies, so `require_platform_roles({"editor","owner"})` and
# friends keep working without touching their call sites.
_LEVEL_SATISFIES: Dict[str, FrozenSet[str]] = {
    "owner": frozenset({"owner", "editor", "viewer"}),
    "editor": frozenset({"editor", "viewer"}),
    "viewer": frozenset({"viewer"}),
}

DEFAULT_ROLE = "viewer"


def normalise_role(role: str | None) -> str:
    r = str(role or "").strip().lower()
    return r if r in ROLES else DEFAULT_ROLE


def capabilities_for(role: str | None) -> FrozenSet[str]:
    return ROLES[normalise_role(role)]["capabilities"]


def has_capability(role: str | None, capability: str) -> bool:
    return capability in capabilities_for(role)


def satisfies_legacy_roles(role: str | None, required: set[str]) -> bool:
    """True when `role` should pass a legacy `require_platform_roles(required)` check.

    A fraud_manager is an editor as far as "how much can they change" is concerned, so it must
    satisfy {"editor","owner"} — otherwise every existing endpoint would 403 for the new roles
    and they would be unable to do anything at all. Domain separation is applied on top of
    this, not instead of it.
    """
    r = normalise_role(role)
    if r in required:
        return True
    return bool(_LEVEL_SATISFIES.get(ROLES[r]["level"], frozenset()) & set(required))


def assignable_roles(granter_role: str | None) -> List[str]:
    """Which roles this person may actually hand out.

    Two filters, and the catalogue must apply both or the picker offers choices the server will
    reject — a menu item that always errors is worse than no menu item.

    1. No granting capabilities you do not hold yourself. Same rule as the escalation guard in
       platform_admin, so the two cannot disagree.
    2. The three pre-RBAC roles (owner / editor / viewer) are platform-operator roles and are
       offered only to a platform-scoped caller. A bank administrator staffing their own bank
       should be choosing between "fraud manager" and "care agent" — job titles — not between
       "editor" and "viewer", which describe how much of the *platform* someone may edit and
       cut straight across the domain separation the functional roles exist to create.
    """
    granter = normalise_role(granter_role)
    is_platform = ROLES[granter]["scope"] == "platform"
    held = capabilities_for(granter)
    out = []
    for rid, meta in ROLES.items():
        if meta.get("legacy") and not is_platform:
            continue
        if not is_platform and not (meta["capabilities"] <= held):
            continue
        out.append(rid)
    return out


def role_catalogue(granter_role: str | None = None) -> List[dict]:
    """Roles in a form the admin console can render in a picker.

    With no granter the full table is returned (documentation, tests). With one, it is filtered
    to what that person may actually assign — see assignable_roles.
    """
    allowed = set(ROLES) if granter_role is None else set(assignable_roles(granter_role))
    return [
        {
            "id": rid,
            "label": meta["label"],
            "scope": meta["scope"],
            "description": meta["description"],
            "capabilities": sorted(meta["capabilities"]),
        }
        for rid, meta in ROLES.items()
        if rid in allowed
    ]
