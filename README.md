# LongTail Evidence Agent

Quantified **evidence cards** for long-tail Solana tokens — built for the
Superteam Earn **CoinGecko Long Tail Hackathon (AI Agents track)**.

Most long-tail token tools show a price and a hype score. This agent shows
*evidence*: for every candidate pool it computes the numbers a careful
trader would check by hand, verifies the token mint on Solana mainnet, and
grades liquidity risk with explicit, inspectable rules.

## What it does

1. **Scans** Solana onchain pools through the **CoinGecko API** (trending +
   new pools), the core data source.
2. **Builds an evidence card** per token:
   - price and deviation vs. the implied 24h anchor price
   - liquidity (USD), 24h volume, and the volume/liquidity churn ratio
   - pool age, FDV / market cap, 24h buy/sell counts
   - holder concentration (top-1 / top-10 share of supply)
   - **Solana mint verification**: supply, decimals, and whether mint /
     freeze authority has been renounced
   - a rule-based risk grade (LOW / MED / HIGH) with every triggered flag
     spelled out, plus a one-line verdict
3. **Serves a dashboard** (single page, risk filter, refresh) backed by a
   JSON API.

Every card carries its data source, fetch timestamp, and mode
(`LIVE` / `SAMPLE`). Without an API key — or if the API is rate-limited —
the agent degrades to a clearly labeled built-in sample dataset instead of
crashing or fabricating numbers.

## CoinGecko API usage (core data source)

Base URL: `https://api.coingecko.com/api/v3` (Demo) or
`https://pro-api.coingecko.com/api/v3` (Analyst/Pro). Auth header:
`x-cg-demo-api-key` or `x-cg-pro-api-key`, key read from the
`COINGECKO_API_KEY` environment variable.

| Endpoint | Used for |
|---|---|
| `GET /onchain/networks/solana/trending_pools` | Candidate pools: price, reserve (liquidity), 24h volume, price change, txns, pool creation time |
| `GET /onchain/networks/solana/new_pools` | Freshly created pools (long-tail discovery) |
| `GET /onchain/networks/solana/pools/{pool_address}` | Pool detail (available in client) |
| `GET /onchain/networks/solana/tokens/{token_address}/info` | Token metadata / holder distribution when the plan returns it |

Data attribution: market data by [CoinGecko](https://www.coingecko.com/en/api),
shown in the dashboard footer and on every card's `source` field.

## Solana usage

Mint verification runs against Solana mainnet JSON-RPC
(`https://api.mainnet-beta.solana.com`, configurable via `SOLANA_RPC_URL`,
with a public fallback endpoint):

| RPC method | Used for |
|---|---|
| `getTokenSupply` | Total supply and decimals |
| `getAccountInfo` (jsonParsed) | Mint authority / freeze authority status (renounced or active) |
| `getTokenLargestAccounts` | Holder concentration: top-1 and top-10 share of supply |

RPC calls retry with backoff on HTTP 429 (public RPC throttling) and the
card records the verification timestamp and endpoint used.

## Risk grading rules

Base grade from liquidity: `< $10k → HIGH`, `< $50k → MED`, else `LOW`.
Each triggered rule bumps the grade one level and adds a named flag:

- 24h volume/liquidity ratio `> 3x` (churn / possible wash trading)
- pool age `< 24h` (new pool)
- `|24h price move| > 50%` (high volatility)
- mint authority **not** renounced (supply can be inflated)
- freeze authority active (flagged; accounts can be frozen)

## Run it

Requirements: Python 3.10+ (standard library only — no pip installs).

```bash
git clone <this-repo>
cd longtail-evidence-agent
cp .env.example .env        # then fill in COINGECKO_API_KEY (optional)
export COINGECKO_API_KEY=...   # or leave unset for SAMPLE MODE
python3 server.py
# Dashboard: http://localhost:8787/   API: http://localhost:8787/api/cards
```

One command starts everything. Useful endpoints:

- `GET /` — dashboard
- `GET /api/cards` — evidence cards JSON (`?refresh=1` bypasses the 60s cache)
- `GET /api/health` — mode and card count

CLI mode (prints cards JSON, no server):

```bash
python3 agent.py
```

Tests (offline, sample mode):

```bash
python3 -m unittest discover -s tests -v
```

## Configuration (.env.example)

| Variable | Meaning |
|---|---|
| `COINGECKO_API_KEY` | CoinGecko Demo or Analyst/Pro key. Unset → SAMPLE MODE. |
| `COINGECKO_PLAN` | `demo` (default) or `pro` — selects base URL + auth header. |
| `SOLANA_RPC_URL` | Solana JSON-RPC endpoint for mint verification. |
| `PORT` | Dashboard port (default 8787). |

Never commit a real key; `.env` is git-ignored.

## Example output

Live run against the CoinGecko Analyst plan + Solana mainnet RPC
(full snapshot: [`docs/example-live-output.json`](docs/example-live-output.json)):

```
CoinGecko ping: {'gecko_says': '(V3) To the Moon!'}
trending-pools: 20 pools
new-pools: 20 pools

8 LIVE cards -> docs/example-live-output.json
GYAT               HIGH liq=$           0 vol/liq=None dev=0.0%      age=0.0h     mint_renounced=True
$CAT               HIGH liq=$         742 vol/liq=0.83 dev=-87.232%  age=0.0h     mint_renounced=True
$PILL              HIGH liq=$       1,601 vol/liq=0.58 dev=1.215%    age=0.0h     mint_renounced=True
MINT               HIGH liq=$       5,125 vol/liq=0.55 dev=6.939%    age=0.0h     mint_renounced=True
Jesus              HIGH liq=$      26,653 vol/liq=11.54 dev=-54.412% age=78.8h    mint_renounced=True
Blip               HIGH liq=$      72,498 vol/liq=43.83 dev=1394.065% age=23.9h   mint_renounced=True
QST                LOW  liq=$     160,269 vol/liq=1.86 dev=-23.622% age=15617.2h mint_renounced=True
AVA                MED  liq=$     929,992 vol/liq=10.63 dev=-18.9%   age=18089.3h mint_renounced=True
```

One card (trimmed):

```json
{
  "symbol": "AVA",
  "pool_name": "AVA / SOL",
  "dex": "raydium",
  "price_usd": 0.007278642925678591,
  "anchor_price_24h_usd": 0.00898,
  "price_deviation_vs_anchor_pct": -18.9,
  "liquidity_usd": 929992,
  "volume_liquidity_ratio": 10.63,
  "pool_age_hours": 18089.3,
  "mint_verification": {
    "mint": "DKu9kykSfbN5LBfFXtNNDPaX35o4Fv6vJ9FKk7pZpump",
    "supply_ui": "999189782.6792",
    "decimals": 6,
    "mint_authority_renounced": true,
    "freeze_authority_renounced": true,
    "rpc": "https://api.mainnet-beta.solana.com"
  },
  "risk_grade": "MED",
  "risk_flags": ["24h volume/liquidity = 10.6x (churn / possible wash trading)"],
  "mode": "LIVE",
  "source": "CoinGecko API /onchain/networks/solana/trending_pools + new_pools (Analyst plan)"
}
```

Dashboard (sample mode shown; live mode drops the banner):

```
┌ LongTail Evidence Agent ─────────────────────────────────────────────┐
│ [All] [LOW risk] [MED risk] [HIGH risk] [Refresh data]               │
│ ┌ MOONCAT          HIGH RISK ┐ ┌ BONK            LOW RISK ┐         │
│ │ Liquidity        $8,400    │ │ Liquidity   $2,450,000   │         │
│ │ Volume/liquidity 7.26x     │ │ Volume/liquidity 0.40x   │         │
│ │ Deviation vs 24h +132.0%   │ │ Deviation vs 24h +4.2%   │         │
│ │ Solana mint check …        │ │ Solana mint check …      │         │
│ │ HIGH risk: exit may be …   │ │ LOW risk: liquidity …    │         │
│ └────────────────────────────┘ └──────────────────────────┘         │
└──────────────────────────────────────────────────────────────────────┘
```

## Project layout

```
agent.py        CoinGecko client, Solana RPC verification, card builder, grading
server.py       HTTP server + JSON API (stdlib http.server)
static/         dashboard (single HTML page)
demo_live.py    maintainer live-demo runner (connector-held key)
tests/          offline unit tests
docs/           example live output snapshot
```

## Disclaimer

Evidence cards are informational only and are not financial advice.
Long-tail tokens are highly speculative; always verify independently
before trading.
