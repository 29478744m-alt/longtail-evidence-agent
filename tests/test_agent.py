"""Offline tests for the LongTail Evidence Agent (sample mode + grading).

Run: python3 -m unittest discover -s tests -v
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import agent


class TestSampleMode(unittest.TestCase):
    def test_sample_cards_complete(self):
        cards = agent.sample_cards()
        self.assertGreaterEqual(len(cards), 5)
        required = ["symbol", "mint", "pool_address", "price_usd", "liquidity_usd",
                    "volume_24h_usd", "volume_liquidity_ratio", "pool_age_hours",
                    "risk_grade", "risk_flags", "verdict", "mode", "source", "fetched_at"]
        for c in cards:
            for k in required:
                self.assertIn(k, c, f"{c.get('symbol')} missing {k}")
            self.assertEqual(c["mode"], "SAMPLE")
            self.assertIn(c["risk_grade"], ("LOW", "MED", "HIGH"))

    def test_get_cards_no_key_degrades(self):
        # No key in test env -> sample mode with explicit notice, never crashes.
        result = agent.get_cards()
        self.assertIn(result["meta"]["mode"], ("SAMPLE", "LIVE"))
        self.assertGreaterEqual(len(result["cards"]), 5)
        if result["meta"]["mode"] == "SAMPLE":
            self.assertTrue(result["meta"]["notice"])


class TestGrading(unittest.TestCase):
    def _card(self, **kw):
        base = {"liquidity_usd": 100_000, "volume_liquidity_ratio": 0.5,
                "pool_age_hours": 500, "price_change_24h_pct": 1.0,
                "mint_verification": {"mint_authority_renounced": True,
                                      "freeze_authority_renounced": True}}
        base.update(kw)
        return base

    def test_low_risk_clean(self):
        grade, flags = agent.grade_risk(self._card())
        self.assertEqual(grade, "LOW")
        self.assertEqual(flags, [])

    def test_thin_liquidity_high(self):
        grade, flags = agent.grade_risk(self._card(liquidity_usd=5_000))
        self.assertEqual(grade, "HIGH")
        self.assertTrue(any("liquidity" in f for f in flags))

    def test_churn_bumps_grade(self):
        grade, flags = agent.grade_risk(self._card(volume_liquidity_ratio=7.2))
        self.assertEqual(grade, "MED")
        self.assertTrue(any("wash" in f for f in flags))

    def test_mint_authority_flag(self):
        grade, flags = agent.grade_risk(self._card(
            mint_verification={"mint_authority_renounced": False,
                               "freeze_authority_renounced": True}))
        self.assertEqual(grade, "MED")
        self.assertTrue(any("mint authority" in f for f in flags))


class TestCardMath(unittest.TestCase):
    def test_anchor_and_ratio(self):
        c = agent.build_card(
            {"pool_address": "P", "pool_name": "TST / SOL", "mint": "M", "dex": "raydium",
             "price_usd": 1.10, "liquidity_usd": 20_000, "volume_24h_usd": 10_000,
             "price_change_24h_pct": 10.0, "pool_created_at": "2026-01-01T00:00:00Z",
             "fdv_usd": None, "market_cap_usd": None, "txns_24h": None},
            mode="SAMPLE", source="test")
        self.assertAlmostEqual(c["anchor_price_24h_usd"], 1.0, places=6)
        self.assertEqual(c["volume_liquidity_ratio"], 0.5)
        self.assertEqual(c["symbol"], "TST")


class TestSolanaRpcShape(unittest.TestCase):
    def test_verify_mint_empty_raises(self):
        with self.assertRaises(agent.ApiError):
            agent.verify_mint("")


if __name__ == "__main__":
    unittest.main()
