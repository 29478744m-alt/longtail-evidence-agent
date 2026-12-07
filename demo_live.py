"""Live demo runner (maintainer use).

Builds real evidence cards from live CoinGecko data fetched through the
Muse CoinGecko connector helper, then verifies each mint on Solana
mainnet. The public agent (agent.py) reads COINGECKO_API_KEY from the
environment; this script exists so the hackathon demo can run against the
connector-held Analyst key without ever exposing the key.

Usage: python3 demo_live.py [--limit 8] [--out docs/example-live-output.json]
"""

from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path

import agent

HELPER = Path.home() / "workspace/custom-connectors/custom.coingecko/bin/coingecko.py"


def _load_helper():
    """Import the connector helper module to reuse its credentialed GET.

    The helper's CLI truncates printed JSON at 4000 chars, so the demo calls
    its get() directly; the API key stays inside the connector credential
    flow and never appears in this process's files or logs.
    """
    spec = importlib.util.spec_from_file_location("coingecko_helper", HELPER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_HELPER = _load_helper()


def helper_json(path: str) -> dict:
    status, data = _HELPER.get(path)
    if status != 200 or not isinstance(data, dict):
        raise agent.ApiError(f"CoinGecko {path} -> HTTP {status}: {str(data)[:200]}")
    return data


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=8)
    ap.add_argument("--out", default="docs/example-live-output.json")
    args = ap.parse_args()

    ping = helper_json("/ping")
    print(f"CoinGecko ping: {ping}")

    candidates: list[dict] = []
    seen: set[str] = set()
    for cmd, path in (("trending-pools", "/onchain/networks/solana/trending_pools"),
                      ("new-pools", "/onchain/networks/solana/new_pools")):
        payload = helper_json(path)
        got = agent._pool_candidates(payload)
        print(f"{cmd}: {len(got)} pools")
        for c in got:
            if c["pool_address"] not in seen:
                seen.add(c["pool_address"])
                candidates.append(c)
    candidates.sort(key=lambda c: (c.get("liquidity_usd") is None, c.get("liquidity_usd") or 0))
    # Evenly spaced sample across the liquidity range so the dashboard shows
    # the full risk spectrum, not only brand-new micro pools.
    if len(candidates) > args.limit:
        step = len(candidates) / args.limit
        picked = [candidates[int(i * step)] for i in range(args.limit)]
    else:
        picked = candidates

    cards = []
    for c in picked:
        mv, holders = None, None
        if c.get("mint"):
            try:
                mv = agent.verify_mint(c["mint"])
            except agent.ApiError as e:
                mv = {"mint": c["mint"], "error": str(e), "verified_at": agent.utcnow_iso()}
            try:
                holders = agent._holders_from_token_info(
                    helper_json(f"/onchain/networks/solana/tokens/{c['mint']}"))
            except Exception as e:  # helper shape may vary; degrade, don't crash
                holders = {"note": f"token-info unavailable: {e}"}
            if holders.get("note"):
                try:
                    holders = agent.holders_via_rpc(c["mint"])
                except agent.ApiError as e:
                    holders = {"note": f"holder concentration unavailable ({e})"}
        cards.append(agent.build_card(
            c, mode="LIVE",
            source="CoinGecko API /onchain/networks/solana/trending_pools + new_pools (Analyst plan)",
            mint_verification=mv, holders=holders))

    result = {"meta": {"mode": "LIVE", "generated_at": agent.utcnow_iso(),
                       "network": "solana",
                       "endpoints_used": [
                           "GET /onchain/networks/solana/trending_pools",
                           "GET /onchain/networks/solana/new_pools",
                           "GET /onchain/networks/solana/tokens/{token_address}/info",
                           "Solana RPC getTokenSupply + getAccountInfo"]},
              "cards": cards}
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False))
    print(f"\n{len(cards)} LIVE cards -> {out}")
    for c in cards:
        mv = c.get("mint_verification") or {}
        print(f"{c['symbol'][:18]:18s} {c['risk_grade']:4s} liq=${(c['liquidity_usd'] or 0):>12,.0f} "
              f"vol/liq={c['volume_liquidity_ratio']} dev={c['price_deviation_vs_anchor_pct']}% "
              f"age={c['pool_age_hours']}h mint_renounced={mv.get('mint_authority_renounced')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
