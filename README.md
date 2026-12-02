# SolTail Sentinel — Zero-Hallucination Solana Long-Tail DD & Anomaly Agent

> Built for **Superteam Earn × CoinGecko API Hackathon (`Long Tail: AI Agents with Coingecko Data`)**

[![License: MIT](https://img.shields.io/badge/License-MIT-emerald.svg)](LICENSE)
[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/ChangChang-JiuJiu/soltail-sentinel)

**SolTail Sentinel** is an institutional-grade Solana long-tail token due-diligence, anomaly attribution ("Why Did It Move?"), and wallet exit-liquidity auditing AI agent powered by **CoinGecko's Official MCP Server** and **CoinGecko Onchain Solana API**.

Unlike typical crypto AI agents that hallucinate prices or liquidity numbers, SolTail Sentinel enforces a **deterministic Zero-Hallucination Grounding Verification Engine**: every single API call is stamped into an immutable `DataReceipt` (`[R1]`, `[R2]`, ...), and every numeric figure in every report, chat answer, and Blink card is programmatically audited against those raw CoinGecko receipts before being rendered.

---

## Architecture

```mermaid
flowchart LR
    U[User / Phantom Wallet / Solana Blink] --> API[FastAPI Server + Dark Terminal UI]
    API --> CG_MCP[CoinGecko Official MCP Server<br/>mcp.api.coingecko.com/mcp]
    API --> CG_REST[CoinGecko Onchain Solana API<br/>Trending, New Pools, OHLCV, Trades]
    API --> SOL_RPC[Solana Mainnet RPC<br/>SOL + SPL / Token-2022 Balances]

    CG_MCP --> LEDGER[Immutable DataReceipt Ledger]
    CG_REST --> LEDGER
    SOL_RPC --> LEDGER

    LEDGER --> ANALYZER[5-Pillar Risk & Anomaly Engine<br/>+ Grounded NL Chat / Comparator]
    ANALYZER --> VERIFIER[Zero-Hallucination Grounding Verifier<br/>verify_claims -> 100% Traced Proof]
    VERIFIER --> API
```

---

## Key Features (100% Live Data — Zero Mocks)

1. **Live CoinGecko Official MCP Integration (`/api/mcp/status`)**
   - Performs live Streamable HTTP JSON-RPC handshakes (`initialize` + `tools/list`) against CoinGecko's official MCP endpoint (`https://mcp.api.coingecko.com/mcp`, auto-upgrading to `https://mcp.pro-api.coingecko.com/mcp` when `COINGECKO_PRO_API_KEY` is configured).
2. **"Why Did It Move?" Solana Long-Tail Anomaly Radar (`/api/radar`)**
   - Scans live Solana trending pools and brand-new DEX deployments (Raydium, Orca, Meteora, PumpSwap) and flags `1H_SPIKE`, `24H_SURGE`, `HIGH_TURNOVER`, `THIN_LIQUIDITY`, `FRESH_POOL`, and `BUY_PRESSURE / SELL_PRESSURE`.
3. **5-Pillar Grounded Token Due-Diligence Memo (`/api/dd/{mint_or_ticker}`)**
   - Computes composite risk (`0–100`): Liquidity Depth & `$10K` AMM Sell Impact, Turnover/Wash-Trade Ratio, 24h Buy/Sell Order-Flow Imbalance, Pool Maturity Age, and 24h OHLCV Realized Volatility.
   - Outputs 24h hourly OHLCV chart, live swap tape flow, copyable Markdown memo, and verifiable `DataReceipt` links to GeckoTerminal & Solscan.
4. **Grounded Natural-Language AI Chat & Side-by-Side Comparator (`/api/chat`, `/api/compare`)**
   - Ask `"Compare BONK vs JUP risk and liquidity"`, `"Top Solana movers now"`, or `"Why is WIF moving?"` — optional Gemini synthesis is strictly gated by `verify_claims()` so any ungrounded number is blocked automatically.
5. **Solana Mainnet Wallet Exit-Liquidity Auditor (`/api/wallet/{address}` + Phantom Connect)**
   - Reads native SOL + SPL & Token-2022 accounts from Solana Mainnet RPC and batch-prices every long-tail holding via CoinGecko Onchain API to quantify illiquid trap exposure (`%` of portfolio).
6. **Solana Actions / Blinks Compliant Endpoints (`/actions.json`, `/api/actions/token/{mint}`)**
   - Serves live CoinGecko-grounded risk audit Blink cards linking directly to Jupiter Swap (`https://jup.ag/swap/SOL-{mint}`) and GeckoTerminal.

---

## API Reference

| Endpoint | Method | Purpose |
| :--- | :---: | :--- |
| `/` | `GET` | Institutional Dark-Mode Web Terminal UI (with Phantom Wallet Connect) |
| `/api/health` | `GET` | Service, CoinGecko tier, MCP endpoint & Solana RPC health |
| `/api/mcp/status` | `GET` | Live CoinGecko Official MCP handshake session & tools proof |
| `/api/radar` | `GET` | Live Solana trending + new DEX pools anomaly radar |
| `/api/dd/{query}` | `GET` | Full grounded due-diligence memo by Solana mint or ticker |
| `/api/chat` | `POST` | Grounded natural-language research agent (`{"message": "..."}`) |
| `/api/compare?tokens=BONK,JUP` | `GET` | Multi-token side-by-side risk & liquidity comparison |
| `/api/wallet/{address}` | `GET` | Live Solana mainnet wallet SPL & exit-liquidity risk audit |
| `/actions.json` | `GET` | Solana Actions / Blinks manifest |
| `/api/actions/token/{mint}` | `GET` | Solana Action card for any SPL token mint |

---

## Quickstart (Runs Live Out-of-the-Box with Zero API Keys)

```bash
git clone https://github.com/ChangChang-JiuJiu/soltail-sentinel.git
cd soltail-sentinel
uv sync --extra dev
uv run uvicorn soltail.app:app --reload --port 8080
```

Open `http://127.0.0.1:8080`.

### Optional Pro Upgrade (Never Commit `.env`)
Copy `.env.example` to `.env` and optionally configure:
- `COINGECKO_PRO_API_KEY`: Automatically upgrades both REST and MCP endpoints to CoinGecko Pro / Analyst tier.
- `GEMINI_API_KEY`: Enables LLM narrative polish (still strictly enforced by `verify_claims()` zero-hallucination guard).

### Automated Unit + Live Integration Tests
```bash
uv run pytest -v
```

### One-Click Cloud Deployment
Click **Deploy to Render** above (uses included [`render.yaml`](render.yaml) and [`Dockerfile`](Dockerfile)).
