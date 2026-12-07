"""LongTail Evidence Agent — core logic.

Scans long-tail Solana tokens via the CoinGecko onchain API (GeckoTerminal
endpoints exposed through CoinGecko), builds a quantified evidence card per
candidate token, and verifies each token mint on Solana mainnet via public
JSON-RPC.

Data sources
------------
* CoinGecko API (core data source): onchain trending/new pools on Solana,
  pool detail, token info.
* Solana mainnet RPC: mint account verification (supply, decimals,
  mint/freeze authority status).

If no CoinGecko API key is configured, or the API is unreachable /
rate-limited, the agent falls back to built-in sample data and labels every
card SAMPLE MODE. Nothing is silently fabricated: live cards carry the
endpoint used and the fetch timestamp.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

SOLANA_RPC_URL = os.environ.get("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
# Public fallbacks tried in order when the primary RPC times out / errors.
SOLANA_RPC_FALLBACKS = [
    "https://solana-mainnet.g.alchemy.com/v2/demo",
]
COINGECKO_API_KEY = os.environ.get("COINGECKO_API_KEY", "").strip()
COINGECKO_PLAN = os.environ.get("COINGECKO_PLAN", "demo").strip().lower()  # demo | pro
NETWORK = "solana"

CG_BASE = {
    "demo": "https://api.coingecko.com/api/v3",
    "pro": "https://pro-api.coingecko.com/api/v3",
}

# CoinGecko endpoints used by this agent (documented in README).
CG_ENDPOINTS = {
    "trending_pools": "/onchain/networks/{network}/trending_pools",
    "new_pools": "/onchain/networks/{network}/new_pools",
    "pool_detail": "/onchain/networks/{network}/pools/{pool_address}",
    "token_info": "/onchain/networks/{network}/tokens/{token_address}/info",
}

USER_AGENT = "LongTailEvidenceAgent/1.0 (Superteam CoinGecko Hackathon)"


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------
# HTTP helpers (stdlib only)
# --------------------------------------------------------------------------

class ApiError(Exception):
    """Raised when an upstream API call fails; carries a short reason."""


def _http_json(url: str, headers: dict | None = None, data: bytes | None = None,
               timeout: int = 20) -> dict:
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    req.add_header("User-Agent", USER_AGENT)
    req.add_header("Accept", "application/json")
    if data:
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:200]
        raise ApiError(f"HTTP {e.code} from {url.split('?')[0]}: {body}") from e
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
        raise ApiError(f"request failed for {url.split('?')[0]}: {e}") from e


# --------------------------------------------------------------------------
# CoinGecko client
# --------------------------------------------------------------------------

class CoinGeckoClient:
    """Thin client for the CoinGecko onchain endpoints used by the agent."""

    def __init__(self, api_key: str | None = None, plan: str | None = None):
        # Read env at construction time so runtime configuration works.
        self.api_key = COINGECKO_API_KEY if api_key is None else api_key
        plan = COINGECKO_PLAN if plan is None else plan
        self.plan = plan if plan in CG_BASE else "demo"
        self.base = CG_BASE[self.plan]
        self.calls: list[str] = []  # endpoint log, surfaced in cards/README

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def _headers(self) -> dict:
        if not self.api_key:
            return {}
        header = "x-cg-pro-api-key" if self.plan == "pro" else "x-cg-demo-api-key"
        return {header: self.api_key}

    def _get(self, path_template: str, **kw) -> dict:
        path = path_template.format(network=NETWORK, **kw)
        url = self.base + path
        self.calls.append(f"GET {path}")
        return _http_json(url, headers=self._headers())

    def trending_pools(self) -> dict:
        return self._get(CG_ENDPOINTS["trending_pools"])

    def new_pools(self) -> dict:
        return self._get(CG_ENDPOINTS["new_pools"])

    def pool_detail(self, pool_address: str) -> dict:
        return self._get(CG_ENDPOINTS["pool_detail"], pool_address=pool_address)

    def token_info(self, token_address: str) -> dict:
        return self._get(CG_ENDPOINTS["token_info"], token_address=token_address)


def _pool_candidates(payload: dict) -> list[dict]:
    """Normalize a CoinGecko pools payload into candidate dicts."""
    out = []
    for item in payload.get("data", []) or []:
        attrs = item.get("attributes", {}) or {}
        rel = item.get("relationships", {}) or {}
        base_token = ((rel.get("base_token", {}) or {}).get("data", {}) or {}).get("id", "")
        mint = base_token.split("_", 1)[-1] if base_token else ""
        out.append({
            "pool_address": attrs.get("address", ""),
            "pool_name": attrs.get("name", ""),
            "mint": mint,
            "dex": ((rel.get("dex", {}) or {}).get("data", {}) or {}).get("id", ""),
            "price_usd": _f(attrs.get("base_token_price_usd")),
            "liquidity_usd": _f(attrs.get("reserve_in_usd")),
            "volume_24h_usd": _f((attrs.get("volume_usd", {}) or {}).get("h24")),
            "price_change_24h_pct": _f((attrs.get("price_change_percentage", {}) or {}).get("h24")),
            "pool_created_at": attrs.get("pool_created_at", ""),
            "fdv_usd": _f(attrs.get("fdv_usd")),
            "market_cap_usd": _f(attrs.get("market_cap_usd")),
            "txns_24h": _txns(attrs),
        })
    return [c for c in out if c["pool_address"]]


def _txns(attrs: dict) -> dict:
    t = ((attrs.get("transactions", {}) or {}).get("h24", {}) or {})
    return {"buys": t.get("buys"), "sells": t.get("sells"),
            "buyers": t.get("buyers"), "sellers": t.get("sellers")}


def _f(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------
# Solana RPC mint verification
# --------------------------------------------------------------------------

def solana_rpc(method: str, params: list, rpc_url: str = SOLANA_RPC_URL) -> dict:
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    urls = [rpc_url] + [u for u in SOLANA_RPC_FALLBACKS if u != rpc_url]
    last_err: Exception | None = None
    for url in urls:
        for attempt in range(3):
            try:
                resp = _http_json(url, data=payload, timeout=45)
                if "error" in resp:
                    raise ApiError(f"Solana RPC {method} error: {resp['error']}")
                return resp.get("result", {})
            except ApiError as e:
                last_err = e
                if "429" in str(e) and attempt < 2:
                    time.sleep(2 * (attempt + 1))  # public RPC throttles; back off
                    continue
                break
    raise ApiError(f"all Solana RPC endpoints failed for {method}: {last_err}")


def verify_mint(mint: str, rpc_url: str = SOLANA_RPC_URL) -> dict:
    """Verify a Solana token mint via public RPC.

    Returns supply, decimals, and whether mint/freeze authority has been
    renounced (authority == null). Raises ApiError on RPC failure so callers
    can degrade gracefully instead of crashing.
    """
    if not mint:
        raise ApiError("empty mint address")
    supply = solana_rpc("getTokenSupply", [mint], rpc_url)
    info = solana_rpc("getAccountInfo", [mint, {"encoding": "jsonParsed"}], rpc_url)
    parsed = (((info.get("value") or {}).get("data") or {}).get("parsed") or {}).get("info") or {}
    return {
        "mint": mint,
        "supply_ui": (supply.get("value") or {}).get("uiAmountString"),
        "decimals": (supply.get("value") or {}).get("decimals"),
        "mint_authority": parsed.get("mintAuthority"),
        "mint_authority_renounced": parsed.get("mintAuthority") is None,
        "freeze_authority": parsed.get("freezeAuthority"),
        "freeze_authority_renounced": parsed.get("freezeAuthority") is None,
        "rpc": rpc_url,
        "verified_at": utcnow_iso(),
    }


def holders_via_rpc(mint: str, rpc_url: str = SOLANA_RPC_URL) -> dict:
    """Holder concentration from Solana RPC largest token accounts.

    Computes the share of supply held by the top 10 token accounts — a
    concentration signal CoinGecko's token endpoint does not return on
    every plan.
    """
    largest = solana_rpc("getTokenLargestAccounts", [mint], rpc_url)
    supply = solana_rpc("getTokenSupply", [mint], rpc_url)
    total = float((supply.get("value") or {}).get("uiAmount") or 0)
    accounts = largest.get("value") or []
    if not total or not accounts:
        return {"note": "largest-accounts data unavailable via RPC"}
    top10 = sum(float(a.get("uiAmount") or 0) for a in accounts[:10])
    top1 = float(accounts[0].get("uiAmount") or 0)
    return {
        "source": "Solana RPC getTokenLargestAccounts",
        "top1_pct": round(100 * top1 / total, 2),
        "top10_pct": round(100 * top10 / total, 2),
        "largest_accounts_returned": len(accounts),
    }


# --------------------------------------------------------------------------
# Evidence card construction
# --------------------------------------------------------------------------

def _pool_age_hours(created_at: str) -> float | None:
    if not created_at:
        return None
    try:
        dt = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        return round((datetime.now(timezone.utc) - dt).total_seconds() / 3600, 1)
    except ValueError:
        return None


def grade_risk(card: dict) -> tuple[str, list[str]]:
    """Rule-based liquidity-risk grading. Returns (grade, flags)."""
    flags: list[str] = []
    liq = card.get("liquidity_usd") or 0
    ratio = card.get("volume_liquidity_ratio")
    age = card.get("pool_age_hours")
    chg = card.get("price_change_24h_pct")
    mint = card.get("mint_verification") or {}

    if liq < 10_000:
        grade = "HIGH"
        flags.append(f"liquidity ${liq:,.0f} < $10k")
    elif liq < 50_000:
        grade = "MED"
        flags.append(f"liquidity ${liq:,.0f} < $50k")
    else:
        grade = "LOW"

    if ratio is not None and ratio > 3:
        flags.append(f"24h volume/liquidity = {ratio:.1f}x (churn / possible wash trading)")
        grade = _bump(grade)
    if age is not None and age < 24:
        flags.append(f"pool age {age:.1f}h < 24h (new pool)")
        grade = _bump(grade)
    if chg is not None and abs(chg) > 50:
        flags.append(f"24h price move {chg:+.1f}% (high volatility)")
        grade = _bump(grade)
    if mint and mint.get("mint_authority_renounced") is False:
        flags.append("mint authority NOT renounced (supply can be inflated)")
        grade = _bump(grade)
    if mint and mint.get("freeze_authority_renounced") is False:
        flags.append("freeze authority active (accounts can be frozen)")
    return grade, flags


def _bump(grade: str) -> str:
    return {"LOW": "MED", "MED": "HIGH", "HIGH": "HIGH"}[grade]


def build_card(candidate: dict, mode: str, source: str,
               mint_verification: dict | None = None,
               holders: dict | None = None) -> dict:
    price = candidate.get("price_usd")
    chg = candidate.get("price_change_24h_pct")
    anchor = None
    if price is not None and chg is not None and (1 + chg / 100) != 0:
        anchor = price / (1 + chg / 100)  # implied 24h-ago price (anchor)
    liq = candidate.get("liquidity_usd")
    vol = candidate.get("volume_24h_usd")
    ratio = round(vol / liq, 2) if (vol is not None and liq) else None

    name = candidate.get("pool_name", "")
    symbol = name.split("/")[0].strip() if name else candidate.get("symbol", "?")

    card = {
        "symbol": symbol,
        "pool_name": name,
        "mint": candidate.get("mint", ""),
        "pool_address": candidate.get("pool_address", ""),
        "dex": candidate.get("dex", ""),
        "price_usd": price,
        "anchor_price_24h_usd": anchor,
        "price_deviation_vs_anchor_pct": chg,
        "liquidity_usd": liq,
        "volume_24h_usd": vol,
        "volume_liquidity_ratio": ratio,
        "pool_age_hours": _pool_age_hours(candidate.get("pool_created_at", "")),
        "pool_created_at": candidate.get("pool_created_at", ""),
        "fdv_usd": candidate.get("fdv_usd"),
        "market_cap_usd": candidate.get("market_cap_usd"),
        "txns_24h": candidate.get("txns_24h"),
        "holders": holders,
        "mint_verification": mint_verification,
        "mode": mode,
        "source": source,
        "fetched_at": utcnow_iso(),
    }
    grade, flags = grade_risk(card)
    card["risk_grade"] = grade
    card["risk_flags"] = flags
    card["verdict"] = _verdict(card, grade, flags)
    return card


def _verdict(card: dict, grade: str, flags: list[str]) -> str:
    liq = card.get("liquidity_usd") or 0
    base = {
        "LOW": "Liquidity looks workable for small size; still verify before trading.",
        "MED": "Thin liquidity — expect slippage; size down and verify mint controls.",
        "HIGH": "High liquidity risk — exit may be difficult; treat as speculative only.",
    }[grade]
    if flags:
        return f"{grade} risk: {base} Flags: {'; '.join(flags[:3])}."
    return f"{grade} risk: {base} Liquidity ${liq:,.0f}, no rule flags triggered."


# --------------------------------------------------------------------------
# Sample data (used when no API key / API unavailable) — clearly labeled
# --------------------------------------------------------------------------

SAMPLE_CANDIDATES = [
    {"pool_address": "SAMPLE_POOL_1", "pool_name": "BONK / SOL", "mint": "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263",
     "dex": "raydium", "price_usd": 0.0000123, "liquidity_usd": 2_450_000, "volume_24h_usd": 980_000,
     "price_change_24h_pct": 4.2, "pool_created_at": "2023-01-05T00:00:00Z", "fdv_usd": 810_000_000,
     "market_cap_usd": 790_000_000, "txns_24h": {"buys": 5210, "sells": 4980, "buyers": 3100, "sellers": 2950}},
    {"pool_address": "SAMPLE_POOL_2", "pool_name": "WIF / SOL", "mint": "EKpQGSJtjMFqKZ9KQanSqYXRcF8fBopzLHYxdM65zcjm",
     "dex": "raydium", "price_usd": 0.62, "liquidity_usd": 1_120_000, "volume_24h_usd": 3_900_000,
     "price_change_24h_pct": -12.8, "pool_created_at": "2023-11-20T00:00:00Z", "fdv_usd": 620_000_000,
     "market_cap_usd": 618_000_000, "txns_24h": {"buys": 8900, "sells": 9200, "buyers": 5400, "sellers": 5600}},
    {"pool_address": "SAMPLE_POOL_3", "pool_name": "MOONCAT / SOL", "mint": "SAMPLE_MINT_MOONCAT",
     "dex": "pumpfun", "price_usd": 0.00045, "liquidity_usd": 8_400, "volume_24h_usd": 61_000,
     "price_change_24h_pct": 132.0, "pool_created_at": "2026-12-07T08:00:00Z", "fdv_usd": 450_000,
     "market_cap_usd": 450_000, "txns_24h": {"buys": 640, "sells": 210, "buyers": 380, "sellers": 150}},
    {"pool_address": "SAMPLE_POOL_4", "pool_name": "ORBIT / USDC", "mint": "SAMPLE_MINT_ORBIT",
     "dex": "orca", "price_usd": 1.84, "liquidity_usd": 36_500, "volume_24h_usd": 9_800,
     "price_change_24h_pct": -3.1, "pool_created_at": "2025-06-14T00:00:00Z", "fdv_usd": 4_200_000,
     "market_cap_usd": 3_900_000, "txns_24h": {"buys": 120, "sells": 98, "buyers": 85, "sellers": 70}},
    {"pool_address": "SAMPLE_POOL_5", "pool_name": "PEPE2 / SOL", "mint": "SAMPLE_MINT_PEPE2",
     "dex": "raydium", "price_usd": 0.000021, "liquidity_usd": 4_900, "volume_24h_usd": 2_100,
     "price_change_24h_pct": -47.5, "pool_created_at": "2026-12-06T22:00:00Z", "fdv_usd": 210_000,
     "market_cap_usd": 205_000, "txns_24h": {"buys": 45, "sells": 88, "buyers": 30, "sellers": 61}},
    {"pool_address": "SAMPLE_POOL_6", "pool_name": "JUP / SOL", "mint": "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN",
     "dex": "meteora", "price_usd": 0.21, "liquidity_usd": 3_800_000, "volume_24h_usd": 1_450_000,
     "price_change_24h_pct": 2.4, "pool_created_at": "2024-01-31T00:00:00Z", "fdv_usd": 2_900_000_000,
     "market_cap_usd": 640_000_000, "txns_24h": {"buys": 4100, "sells": 3900, "buyers": 2600, "sellers": 2450}},
]

SAMPLE_MINT_INFO = {
    "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263": {"supply_ui": "88000000000000", "decimals": 5,
        "mint_authority": None, "mint_authority_renounced": True,
        "freeze_authority": None, "freeze_authority_renounced": True},
    "EKpQGSJtjMFqKZ9KQanSqYXRcF8fBopzLHYxdM65zcjm": {"supply_ui": "998877665", "decimals": 6,
        "mint_authority": None, "mint_authority_renounced": True,
        "freeze_authority": None, "freeze_authority_renounced": True},
    "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN": {"supply_ui": "13500000000", "decimals": 6,
        "mint_authority": "SAMPLE_AUTHORITY", "mint_authority_renounced": False,
        "freeze_authority": None, "freeze_authority_renounced": True},
}


def sample_cards() -> list[dict]:
    cards = []
    for c in SAMPLE_CANDIDATES:
        mv = None
        if c["mint"] in SAMPLE_MINT_INFO:
            mv = dict(SAMPLE_MINT_INFO[c["mint"]])
            mv.update({"mint": c["mint"], "rpc": "SAMPLE (built-in)", "verified_at": utcnow_iso()})
        cards.append(build_card(c, mode="SAMPLE",
                                source="Built-in sample dataset (no CoinGecko API key)",
                                mint_verification=mv,
                                holders={"note": "holder distribution requires live token-info endpoint"}))
    return cards


# --------------------------------------------------------------------------
# Live scan
# --------------------------------------------------------------------------

def live_cards(client: CoinGeckoClient, limit: int = 12, verify: bool = True) -> list[dict]:
    """Fetch trending + new Solana pools from CoinGecko and build cards."""
    candidates: list[dict] = []
    seen: set[str] = set()
    sources = []
    for name, fn in (("trending_pools", client.trending_pools), ("new_pools", client.new_pools)):
        payload = fn()
        sources.append(f"CoinGecko {CG_ENDPOINTS[name].format(network=NETWORK)}")
        for c in _pool_candidates(payload):
            if c["pool_address"] not in seen:
                seen.add(c["pool_address"])
                candidates.append(c)
    # Long-tail focus: sort by liquidity ascending so thin pools surface first,
    # but keep the biggest ones visible too via the dashboard sort control.
    candidates.sort(key=lambda c: (c.get("liquidity_usd") is None, c.get("liquidity_usd") or 0))

    cards = []
    for c in candidates[:limit]:
        mv, holders = None, None
        if verify and c.get("mint"):
            try:
                mv = verify_mint(c["mint"])
            except ApiError as e:
                mv = {"mint": c["mint"], "error": str(e), "verified_at": utcnow_iso()}
        if c.get("mint"):
            try:
                info = client.token_info(c["mint"])
                holders = _holders_from_token_info(info)
            except ApiError:
                holders = {"note": "token-info endpoint unavailable on current plan"}
            if holders.get("note") and verify:
                try:
                    holders = holders_via_rpc(c["mint"])
                except ApiError as e:
                    holders = {"note": f"holder concentration unavailable ({e})"}
        cards.append(build_card(c, mode="LIVE", source="; ".join(sources),
                                mint_verification=mv, holders=holders))
    return cards


def _holders_from_token_info(info: dict) -> dict:
    attrs = ((info.get("data") or {}).get("attributes") or {})
    holders = attrs.get("holders") or {}
    if not holders:
        return {"note": "holder distribution not returned by token-info on this plan"}
    dist = holders.get("distribution_percentage") or {}
    return {
        "count": holders.get("count"),
        "top10_pct": dist.get("top_10"),
        "top11_20_pct": dist.get("11_20"),
        "rest_pct": dist.get("rest"),
    }


def get_cards(limit: int = 12) -> dict:
    """Top-level entry: live if possible, sample otherwise. Never crashes."""
    client = CoinGeckoClient()
    meta = {"mode": "SAMPLE", "notice": "", "generated_at": utcnow_iso(),
            "endpoints_used": [], "network": NETWORK}
    if not client.configured:
        meta["notice"] = "COINGECKO_API_KEY not set — running in SAMPLE MODE with built-in data."
        return {"meta": meta, "cards": sample_cards()}
    try:
        cards = live_cards(client, limit=limit)
        if not cards:
            raise ApiError("CoinGecko returned no pools")
        meta["mode"] = "LIVE"
        meta["endpoints_used"] = client.calls
        return {"meta": meta, "cards": cards}
    except ApiError as e:
        meta["notice"] = f"CoinGecko API unavailable ({e}) — degraded to SAMPLE MODE."
        meta["endpoints_used"] = client.calls
        return {"meta": meta, "cards": sample_cards()}


if __name__ == "__main__":
    result = get_cards()
    print(json.dumps(result, indent=2, ensure_ascii=False))
