"""The published API surface is a promise; these tests are what keeps it one.

/docs is what a bank's integration engineer reads first. Before this, it listed all 149
routes — mostly our own console — and a two-call product looked like a migration project.
A new console endpoint is private by default; making one public is a deliberate act that
shows up here as a failing test.
"""
import unittest

from app.main import PUBLISHED_ROUTES, app


def _documented() -> set[tuple[str, str]]:
    spec = app.openapi()
    verbs = {"get", "post", "put", "patch", "delete"}
    return {
        (m.upper(), path)
        for path, ops in spec["paths"].items()
        for m in ops
        if m.lower() in verbs
    }


class TestPublishedSurface(unittest.TestCase):
    def test_documented_set_matches_the_allowlist(self):
        self.assertEqual(_documented(), PUBLISHED_ROUTES)

    def test_console_and_admin_routes_are_not_published(self):
        for _, path in _documented():
            self.assertFalse(
                path.startswith("/api/v1/admin") or path.startswith("/api/v1/platform"),
                f"{path} is console/platform surface and must not be in the public spec",
            )

    def test_surface_stays_small(self):
        """Not a style rule. Every published route is supported for the life of the
        contract, so growth here should require someone to argue for it."""
        self.assertLessEqual(len(_documented()), 12)

    def test_hiding_a_route_does_not_unregister_it(self):
        """include_in_schema affects documentation, never reachability — the console still
        calls these, and auth dependencies remain the actual access control."""
        registered = {
            (m, r.path)
            for r in app.routes
            for m in (getattr(r, "methods", None) or ())
        }
        self.assertIn(("GET", "/api/v1/fraud/alerts"), registered)
        self.assertNotIn(("GET", "/api/v1/fraud/alerts"), _documented())

    def test_the_two_calls_that_are_the_integration_are_published(self):
        self.assertIn(("POST", "/api/v1/fraud/score"), _documented())
        self.assertIn(("POST", "/api/v1/fraud/outcome"), _documented())

    def test_every_published_route_explains_itself(self):
        spec = app.openapi()
        verbs = {"get", "post", "put", "patch", "delete"}
        for path, ops in spec["paths"].items():
            for m, op in ops.items():
                if m.lower() not in verbs:
                    continue
                with self.subTest(route=f"{m.upper()} {path}"):
                    self.assertTrue(op.get("summary"), "needs a summary")
                    # /health is self-evident; everything a customer integrates against
                    # needs prose, because this is the documentation.
                    if path != "/api/v1/health":
                        self.assertTrue(
                            (op.get("description") or "").strip(),
                            "needs a docstring — it is the integration guide",
                        )

    def test_deprecated_route_stays_visible_and_is_marked(self):
        """Hiding it would strand existing integrators on it with no notice to find."""
        spec = app.openapi()
        op = spec["paths"]["/api/v1/fraud/predict"]["post"]
        self.assertTrue(op.get("deprecated"))
        self.assertIn("/fraud/score", op.get("description", ""))


class TestScoreIncludeContract(unittest.TestCase):
    def test_cross_customer_evidence_is_unreachable_from_the_customer_path(self):
        """graph_evidence names other customers' accounts. /fraud/score is the response
        gateways forward to the end-user app, so it must not be obtainable there."""
        from app.routers.fraud import FraudScoreOut

        self.assertNotIn("graph_evidence", FraudScoreOut.model_fields)

    def test_include_graph_is_refused_with_a_pointer(self):
        from fastapi import HTTPException

        from app.routers.fraud import _parse_score_include

        with self.assertRaises(HTTPException) as ctx:
            _parse_score_include("graph")
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("score/detail", str(ctx.exception.detail))

    def test_unknown_include_fails_loudly(self):
        """Silently ignoring a typo means an integrator ships without the field they wanted."""
        from fastapi import HTTPException

        from app.routers.fraud import _parse_score_include

        with self.assertRaises(HTTPException):
            _parse_score_include("shp")

    def test_include_parsing_is_forgiving_about_form(self):
        from app.routers.fraud import _parse_score_include

        self.assertEqual(_parse_score_include(None), set())
        self.assertEqual(_parse_score_include(" SHAP , components "), {"shap", "components"})

    def test_default_response_is_unchanged_by_the_new_parameter(self):
        """Existing integrators sent no ?include= and must see exactly what they saw before."""
        from app.routers.fraud import _apply_score_include

        full = {
            "transaction_id": "t1", "decision": "BLOCK", "fraud_score": 0.9,
            "confidence": "HIGH", "reasons": [], "recommended_action": "decline",
            "processing_time_ms": 5, "degraded_features": [],
            "shap_values": {"amount": 0.4}, "model_score": 0.8, "anomaly_score": 0.2,
            "rule_score": 0.1, "network_risk_score": 0.3, "graph_risk_score": 0.4,
        }
        self.assertEqual(
            set(_apply_score_include(full, set())),
            {"transaction_id", "decision", "fraud_score", "confidence", "reasons",
             "recommended_action", "processing_time_ms", "degraded_features"},
        )

    def test_a_retry_can_ask_for_different_extras_than_the_original_call(self):
        """The remembered copy holds every block, so replay is not stuck with whichever
        shape happened to be persisted first."""
        from app.routers.fraud import _apply_score_include

        stored = {"transaction_id": "t1", "decision": "BLOCK", "fraud_score": 0.9,
                  "confidence": "HIGH", "reasons": [], "recommended_action": "decline",
                  "processing_time_ms": 5, "degraded_features": [],
                  "shap_values": {"amount": 0.4}, "model_score": 0.8, "anomaly_score": 0.2,
                  "rule_score": 0.1, "network_risk_score": 0.3, "graph_risk_score": 0.4}
        self.assertIn("shap_values", _apply_score_include(stored, {"shap"}))
        self.assertIn("model_score", _apply_score_include(stored, {"components"}))


if __name__ == "__main__":
    unittest.main()
