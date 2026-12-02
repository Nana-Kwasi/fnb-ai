"""RBAC invariants that must not drift.

The permission table is data, and data gets edited casually. These tests exist so that a
well-meant change — adding a capability to a role, adding a role to a bundle — cannot silently
hand a fraud analyst the customer conversations or make a read-only auditor able to delete.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

from app.auth.permissions import (
    ALL_CAPABILITIES,
    CARE_VIEW,
    CARE_WORK,
    DATA_ERASE,
    FRAUD_VIEW,
    FRAUD_WORK,
    ROLES,
    capabilities_for,
    normalise_role,
    role_catalogue,
    satisfies_legacy_roles,
)

BACKEND = Path(__file__).resolve().parent.parent


class TestRoleTable(unittest.TestCase):
    def test_every_capability_a_role_grants_actually_exists(self):
        """A typo in a role bundle would otherwise create a capability nothing ever checks —
        the role looks generous and grants nothing."""
        for rid, meta in ROLES.items():
            unknown = set(meta["capabilities"]) - ALL_CAPABILITIES
            self.assertEqual(unknown, set(), f"{rid} grants unknown capabilities {unknown}")

    def test_unknown_roles_fall_back_to_the_least_privilege(self):
        for junk in ("", None, "administrator", "Fraud Manager", "root"):
            self.assertEqual(normalise_role(junk), "viewer")

    def test_catalogue_is_serialisable_for_the_console(self):
        for row in role_catalogue():
            self.assertTrue(row["label"] and row["description"])
            self.assertIsInstance(row["capabilities"], list)


class TestDomainSeparation(unittest.TestCase):
    """The reason this module exists: a person sees the part of the bank they work in."""

    def test_fraud_roles_cannot_reach_customer_conversations(self):
        for role in ("fraud_manager", "fraud_analyst"):
            caps = capabilities_for(role)
            self.assertNotIn(CARE_VIEW, caps, f"{role} can read customer conversations")
            self.assertNotIn(CARE_WORK, caps, f"{role} can reply to customers")

    def test_care_roles_cannot_reach_the_fraud_desk(self):
        for role in ("care_manager", "care_agent"):
            caps = capabilities_for(role)
            self.assertNotIn(FRAUD_VIEW, caps, f"{role} can see fraud cases")
            self.assertNotIn(FRAUD_WORK, caps, f"{role} can work fraud cases")

    def test_an_analyst_cannot_change_the_thresholds_that_measure_them(self):
        self.assertNotIn("fraud.manage", capabilities_for("fraud_analyst"))
        self.assertIn("fraud.manage", capabilities_for("fraud_manager"))

    def test_compliance_reads_but_never_writes(self):
        caps = capabilities_for("compliance")
        self.assertNotIn(DATA_ERASE, caps, "a read-only auditor must not be able to erase")
        for cap in caps:
            self.assertFalse(
                cap.endswith(".work") or cap.endswith(".manage"),
                f"compliance holds write capability {cap}",
            )


class TestLegacyCompatibility(unittest.TestCase):
    def test_new_roles_satisfy_the_editor_level_checks(self):
        """~57 endpoints still gate on require_platform_roles({"editor","owner"}). If the new
        roles did not satisfy that level they could do nothing at all."""
        for role in ("fraud_manager", "fraud_analyst", "care_manager", "care_agent", "bank_admin"):
            self.assertTrue(satisfies_legacy_roles(role, {"editor", "owner"}), role)

    def test_owner_only_endpoints_stay_owner_only(self):
        """Nothing below platform-owner may satisfy an {"owner"} gate — that is the tightest
        gate in the system and several irreversible operations rely on it."""
        for role in ROLES:
            if role == "owner":
                continue
            self.assertFalse(
                satisfies_legacy_roles(role, {"owner"}),
                f"{role} satisfies an owner-only check",
            )


class TestAssignableRoles(unittest.TestCase):
    """The picker and the escalation guard must agree, or the UI offers choices that 403."""

    def test_bank_admin_is_not_offered_platform_roles(self):
        from app.auth.permissions import assignable_roles

        offered = set(assignable_roles("bank_admin"))
        for legacy in ("owner", "editor", "viewer"):
            self.assertNotIn(legacy, offered, f"bank_admin offered the platform role {legacy}")
        self.assertIn("fraud_manager", offered)
        self.assertIn("care_agent", offered)

    def test_owner_may_assign_everything(self):
        from app.auth.permissions import assignable_roles

        self.assertEqual(set(assignable_roles("owner")), set(ROLES))

    def test_nobody_is_offered_a_role_they_could_not_grant(self):
        """Every offered role must also pass the capability-subset rule the API enforces."""
        from app.auth.permissions import assignable_roles

        for granter in ROLES:
            held = capabilities_for(granter)
            if ROLES[granter]["scope"] == "platform":
                continue
            for target in assignable_roles(granter):
                self.assertTrue(
                    capabilities_for(target) <= held,
                    f"{granter} is offered {target}, which holds capabilities it lacks",
                )

    def test_a_functional_manager_cannot_cross_domains(self):
        from app.auth.permissions import assignable_roles

        self.assertNotIn("care_agent", assignable_roles("fraud_manager"))
        self.assertNotIn("fraud_analyst", assignable_roles("care_manager"))


class TestRoutersEnforce(unittest.TestCase):
    def test_escalations_guards_every_queue_entry_point(self):
        """The care/fraud split is enforced per request because one router serves both queues.
        Every endpoint that reaches a queue must call the guard; a new one that forgets would
        expose the other desk."""
        src = (BACKEND / "app" / "routers" / "escalations.py").read_text()
        n_endpoints = len(re.findall(r"^@router\.", src, re.M))
        n_guards = len(re.findall(r"_require_queue\(", src)) - 1  # minus the definition
        self.assertGreaterEqual(
            n_guards,
            n_endpoints,
            f"{n_endpoints} endpoints but only {n_guards} queue guards — one can reach the "
            f"other desk",
        )

    def test_knowledge_is_fully_on_capabilities(self):
        src = (BACKEND / "app" / "routers" / "knowledge.py").read_text()
        self.assertNotIn("require_platform_roles", src)


if __name__ == "__main__":
    unittest.main()
