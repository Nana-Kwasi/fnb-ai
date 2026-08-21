"""Segment-reliability guard: the model may only auto-decline where an audit says it ranks.

The failure this exists to prevent was live: the bias audit measured the large-amount tier at
AUC 0.50 over 48 rows, while the threshold policy independently *lowered* the block line for
large amounts on the reasoning that an expensive miss deserves a tighter one. The result was a
segment that blocked 100% of transactions at a 100% false-positive rate.
"""
import unittest

from app.services import fraud_engine as fe


class TestAmountTierMatchesAuditor(unittest.TestCase):
    def test_boundaries_match_the_bias_auditor(self):
        """If these drift apart the guard reads the wrong segment's score."""
        from app.ml.bias_audit import _amount_tier

        for amount in (0, 5, 9.99, 10, 50, 99.99, 100, 500, 999.99, 1000,
                       5000, 9999.99, 10000, 50000):
            with self.subTest(amount=amount):
                self.assertEqual(fe._amount_tier_for_audit(amount), _amount_tier(amount))


class TestSegmentReliability(unittest.TestCase):
    def setUp(self):
        self._saved = dict(fe._segment_auc)
        fe._segment_auc.clear()

    def tearDown(self):
        fe._segment_auc.clear()
        fe._segment_auc.update(self._saved)

    def test_no_audit_leaves_gating_inactive(self):
        """Without an audit there is nothing to reason from; refusing every block would
        disable the product rather than protect it."""
        ok, meta = fe._segment_reliability(50_000, 0.0)
        self.assertTrue(ok)
        self.assertEqual(meta["unreliable"], [])

    @staticmethod
    def _seg(auc, n=1000, fpr=0.01, precision=0.95):
        return {"auc": auc, "n": n, "fpr": fpr, "precision": precision}

    def test_segment_below_floor_is_unreliable(self):
        fe._segment_auc.update({"by_amount_tier": {
            "large": self._seg(0.50), "medium": self._seg(0.89)}})
        ok, meta = fe._segment_reliability(5_000, 0.0)   # -> "large"
        self.assertFalse(ok)
        self.assertIn("by_amount_tier:large", meta["unreliable"])

    def test_segment_above_floor_is_reliable(self):
        fe._segment_auc.update({"by_amount_tier": {
            "large": self._seg(0.50), "medium": self._seg(0.89)}})
        ok, meta = fe._segment_reliability(500, 0.0)     # -> "medium"
        self.assertTrue(ok)
        self.assertEqual(meta["unreliable"], [])

    def test_good_auc_does_not_excuse_a_ruinous_false_positive_rate(self):
        """The regression that motivated the FPR ceiling: after retraining, the large tier's
        AUC cleared the floor while it still declined every legitimate transaction in it.

        Note its precision was 91.7% and would have passed the precision floor — only the
        hard cap catches this, which is why the cap exists separately."""
        fe._segment_auc.update({"by_amount_tier": {
            "large": self._seg(0.617, n=1000, fpr=1.0, precision=0.917)}})
        ok, meta = fe._segment_reliability(5_000, 0.0)
        self.assertFalse(ok)
        self.assertIn("by_amount_tier:large", meta["unreliable"])

    def test_a_fraud_dense_segment_may_exceed_the_ceiling_on_precision(self):
        """High-risk merchants measured 14.3% FPR — alarming until you see the segment is
        89% fraud and precision is 98.1%. The false positives are buying real capture, so
        this is allowed deliberately rather than by oversight."""
        fe._segment_auc.update({
            "by_amount_tier": {"medium": self._seg(0.926)},
            "by_merchant_risk": {"high_risk": self._seg(0.919, n=130, fpr=0.1429,
                                                       precision=0.981)},
        })
        ok, meta = fe._segment_reliability(500, 0.2)
        self.assertTrue(ok, meta.get("reasons"))

    def test_the_same_false_positive_rate_is_refused_when_precision_is_poor(self):
        """The identical 14.3% FPR in a segment where it buys nothing. This is the pair that
        shows the rule is about what the declines achieve, not the raw rate."""
        fe._segment_auc.update({
            "by_amount_tier": {"medium": self._seg(0.926)},
            "by_merchant_risk": {"high_risk": self._seg(0.919, n=130, fpr=0.1429,
                                                       precision=0.30)},
        })
        ok, meta = fe._segment_reliability(500, 0.2)
        self.assertFalse(ok)
        self.assertIn("by_merchant_risk:high_risk", meta["unreliable"])

    def test_a_segment_that_blocks_nobody_needs_no_justification(self):
        """precision is undefined when nothing was blocked; that is not a failure."""
        fe._segment_auc.update({"by_amount_tier": {
            "micro": self._seg(0.957, fpr=0.0, precision=None)}})
        self.assertTrue(fe._segment_reliability(5, 0.0)[0])

    def test_thin_audit_stratum_decides_nothing(self):
        """48 rows at ~92% fraud leaves about four negatives — too few to license blocking."""
        fe._segment_auc.update({"by_amount_tier": {
            "large": self._seg(0.95, n=48, fpr=0.0)}})
        ok, _ = fe._segment_reliability(5_000, 0.0)
        self.assertFalse(ok)

    def test_unmeasured_segment_is_not_treated_as_safe(self):
        """The auditor ran and produced no number for this band — unproven, not proven good."""
        fe._segment_auc.update({"by_amount_tier": {"medium": self._seg(0.89)}})
        ok, meta = fe._segment_reliability(50_000, 0.0)  # -> "very_large", absent
        self.assertFalse(ok)
        self.assertIn("by_amount_tier:very_large", meta["unmeasured"])

    def test_high_risk_merchant_segment_gates_independently(self):
        fe._segment_auc.update({
            "by_amount_tier": {"medium": self._seg(0.89)},
            "by_merchant_risk": {"standard": self._seg(0.98), "high_risk": self._seg(0.76)},
        })
        self.assertTrue(fe._segment_reliability(500, 0.0)[0])
        # merchant_cat_risk > 0 selects the high_risk stratum, which is below the floor
        fe._segment_auc["by_merchant_risk"]["high_risk"] = self._seg(0.55)
        ok, meta = fe._segment_reliability(500, 0.2)
        self.assertFalse(ok)
        self.assertIn("by_merchant_risk:high_risk", meta["unreliable"])

    def test_bars_are_real(self):
        self.assertGreater(fe._SEGMENT_AUC_FLOOR, 0.5)
        self.assertGreater(fe._SEGMENT_MIN_AUDIT_ROWS, 0)
        # The ceiling is anchored to published figures: modern model-based fraud systems
        # report false-positive rates under 2% and the global average false-decline rate is
        # about 1.5%, while legacy rules-based systems run 10-20%. A ceiling inside the
        # legacy band would wave through exactly the behaviour it exists to catch.
        self.assertLessEqual(fe._SEGMENT_FPR_CEILING, 0.10)
        self.assertLess(fe._SEGMENT_FPR_CEILING, fe._SEGMENT_FPR_HARD_CAP)
        self.assertLess(fe._SEGMENT_FPR_HARD_CAP, 1.0)
        self.assertGreater(fe._SEGMENT_PRECISION_FLOOR, 0.5)


class TestDeploymentPrior(unittest.TestCase):
    def test_default_sits_between_the_published_anchors(self):
        """Card fraud is about 6.5bps of transaction value (Nilson); Visa's acquirer
        monitoring treats 50bps of settled transactions as Above Standard. The default
        belongs between those, not at either extreme and not at a made-up round number."""
        from app.config import settings

        prior = float(settings.fraud_deployment_prior)
        self.assertGreater(prior, 0.00005, "below any published fraud rate")
        self.assertLess(prior, 0.005, "above Visa's Above Standard acquirer threshold")

    def test_prior_shift_moves_a_score_down_when_deploying_into_rarer_fraud(self):
        from app.services.calibration import prior_shift

        # Calibrated at a 14% training prior, deployed where fraud is 10bps.
        shifted = prior_shift(0.90, train_prior=0.14, deploy_prior=0.001)
        self.assertLess(shifted, 0.90)
        self.assertGreater(shifted, 0.0)

    def test_prior_shift_is_identity_when_the_priors_agree(self):
        from app.services.calibration import prior_shift

        self.assertAlmostEqual(
            prior_shift(0.73, train_prior=0.14, deploy_prior=0.14), 0.73, places=6
        )


if __name__ == "__main__":
    unittest.main()
