"""Security hardening and crisis controls: the pure, database-free parts."""

import time
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from fastapi import HTTPException


class TestRuleSandbox(unittest.TestCase):
    def setUp(self):
        from app.services.rule_engine import UnsafeRuleExpression, _compile_expression

        self.compile = _compile_expression
        self.Unsafe = UnsafeRuleExpression

    def test_seeded_rules_still_work(self):
        ctx = dict(txn_count_1h=12, velocity_1h_threshold=10, is_new_device=1, amount=20_000,
                   amount_threshold=50_000, location_country="RU", suspicious_countries=frozenset({"RU"}),
                   fingerprint_velocity_1h=1, accounts_seen_for_device_7d=6)
        self.assertTrue(self.compile("txn_count_1h >= velocity_1h_threshold")(ctx))
        self.assertTrue(self.compile("is_new_device == 1 and amount >= amount_threshold * 0.2")(ctx))
        self.assertTrue(self.compile("location_country in suspicious_countries")(ctx))
        self.assertFalse(self.compile("fingerprint_velocity_1h >= 3")(ctx))
        self.assertTrue(self.compile('location_country in ("NG", "RU")')(ctx))

    def test_escapes_are_rejected_at_compile_time(self):
        for bad in (
            "().__class__.__base__.__subclasses__()",
            '__import__("os").system("id")',
            "[c for c in ()]",
            'open("/etc/passwd")',
            "_fingerprint_id == 1",
            "(lambda: 1)()",
            '{}["a"]',
            "x.y",
        ):
            with self.assertRaises(self.Unsafe, msg=bad):
                self.compile(bad)


class TestTimestampWindow(unittest.TestCase):
    def setUp(self):
        from app.routers.fraud import _checked_tx_timestamp

        self.check = _checked_tx_timestamp

    def _iso(self, delta):
        return (datetime.now(timezone.utc) + delta).isoformat().replace("+00:00", "Z")

    def test_now_is_accepted(self):
        self.check(self._iso(timedelta(0)))

    def test_backdated_is_refused(self):
        with self.assertRaises(HTTPException) as cm:
            self.check(self._iso(-timedelta(hours=3)))
        self.assertEqual(cm.exception.status_code, 422)

    def test_future_is_refused(self):
        with self.assertRaises(HTTPException):
            self.check(self._iso(timedelta(hours=1)))

    def test_garbage_is_refused_not_replaced_with_now(self):
        with self.assertRaises(HTTPException):
            self.check("not-a-date")


class TestProceedFlag(unittest.TestCase):
    def test_allowlist_fails_closed(self):
        from app.routers.fraud import FraudScoreOut

        def out(decision):
            return FraudScoreOut(transaction_id="t", decision=decision, fraud_score=0.1, confidence="x",
                                 reasons=[], recommended_action="", processing_time_ms=1).model_dump()["proceed"]

        self.assertTrue(out("APPROVE"))
        self.assertTrue(out("LIMITED_APPROVAL"))
        for d in ("BLOCK", "REQUEST_OTP", "MANUAL_REVIEW", "SOFT_DECLINE", "", "SOMETHING_NEW"):
            self.assertFalse(out(d), d)


class TestTwoPersonRules(unittest.TestCase):
    def setUp(self):
        from app.services.security_governance import shadow_mode_active, weakening_reasons

        self.weak = weakening_reasons
        self.shadow_active = shadow_mode_active

    def test_resubmitting_defaults_is_not_weakening(self):
        self.assertEqual(self.weak({}, {"fraud_block_threshold": 0.8, "approve_max_amount": 1e6,
                                        "model_weight": 0.5, "shadow_mode": False}), [])

    def test_tightening_is_not_weakening(self):
        self.assertEqual(self.weak({}, {"fraud_block_threshold": 0.7, "kill_switch": True}), [])

    def test_loosening_is_caught(self):
        reasons = self.weak({"kill_switch": True, "heuristic_suspicious_countries": ["RU", "KP"]},
                            {"kill_switch": False, "scoring_enabled": False,
                             "fraud_block_threshold": 0.95, "heuristic_suspicious_countries": ["RU"]})
        joined = " ".join(reasons)
        for needle in ("kill_switch", "scoring_enabled", "fraud_block_threshold", "KP"):
            self.assertIn(needle, joined)

    def test_break_glass_shadow_expires(self):
        past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        self.assertFalse(self.shadow_active({"shadow_mode": True, "shadow_mode_expires_at": past}))
        self.assertTrue(self.shadow_active({"shadow_mode": True, "shadow_mode_expires_at": future}))
        self.assertTrue(self.shadow_active({"shadow_mode": True}))


class TestTotp(unittest.TestCase):
    def test_rfc6238_vector(self):
        import base64

        from app.auth import totp

        secret = base64.b32encode(b"12345678901234567890").decode().rstrip("=")
        self.assertEqual(totp._code(secret, 59 // 30), "287082")

    def test_verify_window(self):
        from app.auth import totp

        s = totp.new_secret()
        now = time.time()
        code = totp._code(s, int(now // 30))
        self.assertIsNotNone(totp.verify(s, code, now=now))
        self.assertIsNone(totp.verify(s, code, now=now + 300))
        self.assertIsNone(totp.verify(s, "12345", now=now))


class TestSigningKey(unittest.TestCase):
    def test_placeholder_never_signs_outside_production(self):
        from app.config import Settings

        s = Settings(secret_key="change-me-in-production", environment="development")
        self.assertNotEqual(s.secret_key, "change-me-in-production")
        self.assertGreaterEqual(len(s.secret_key), 32)

    def test_production_refuses_to_start(self):
        from app.config import Settings
        from app.services.production_hardening import assert_production_hardening

        s = Settings(secret_key="change-me-in-production", environment="production")
        with self.assertRaises(RuntimeError):
            assert_production_hardening(s)


class TestIpAllowlist(unittest.TestCase):
    def _req(self, peer, xff=None):
        headers = {"x-forwarded-for": xff} if xff else {}
        return SimpleNamespace(client=SimpleNamespace(host=peer), headers=headers)

    def test_forwarded_for_ignored_from_untrusted_peer(self):
        from app.middleware.auth import client_ip

        self.assertEqual(client_ip(self._req("203.0.113.9", "10.0.0.1")), "203.0.113.9")

    def test_forwarded_for_used_from_trusted_proxy(self):
        from app.middleware.auth import client_ip

        self.assertEqual(client_ip(self._req("127.0.0.1", "198.51.100.7")), "198.51.100.7")

    def test_allowlist(self):
        from app.middleware.auth import _ip_allowed

        bank = SimpleNamespace(tone_config={"security": {"api_ip_allowlist": ["198.51.100.0/24"]}})
        self.assertTrue(_ip_allowed(bank, "198.51.100.7"))
        self.assertFalse(_ip_allowed(bank, "203.0.113.9"))
        self.assertFalse(_ip_allowed(bank, None))
        self.assertTrue(_ip_allowed(SimpleNamespace(tone_config={}), "203.0.113.9"))


class TestTakeoverTrigger(unittest.TestCase):
    """Auto account lock must be narrow: ordinary friction never locks anyone."""

    def setUp(self):
        from app.services.crisis_controls import DEFAULTS, _takeover_trigger

        self.t = lambda fv, d, s: _takeover_trigger(fv, d, s, dict(DEFAULTS))

    def test_known_device_never_locks(self):
        self.assertIsNone(self.t({"is_new_device": 0, "is_new_location": 1}, "BLOCK", 0.99))

    def test_single_challenge_on_new_device_does_not_lock(self):
        self.assertIsNone(self.t({"is_new_device": 1, "txn_count_1h_challenged": 1}, "REQUEST_OTP", 0.7))

    def test_block_new_device_new_location_locks(self):
        self.assertIsNotNone(self.t({"is_new_device": 1, "is_new_location": 1}, "BLOCK", 0.86))

    def test_repeated_challenges_from_new_device_lock(self):
        self.assertIsNotNone(self.t({"is_new_device": 1, "txn_count_1h_challenged": 3}, "REQUEST_OTP", 0.7))


if __name__ == "__main__":
    unittest.main()
