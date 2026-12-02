"""FastAPI application for SolTail Sentinel (Superteam CoinGecko AI Agent)."""
from __future__ import annotations

from pathlib import Path
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from .agent_chat import ChatRequest, compare_tokens, run_grounded_chat
from .analyzer import analyze_solana_token, build_solana_radar
from .coingecko import CoinGeckoMCPClient, CoinGeckoOnchainClient
from .solana_rpc import SolanaRPCClient, audit_solana_wallet

load_dotenv()

STATIC_DIR = Path(__file__).resolve().parent.parent.parent / "static"

app = FastAPI(
    title="SolTail Sentinel",
    description="Zero-Hallucination Solana Long-Tail Token Due-Diligence & Anomaly Agent powered by CoinGecko MCP + Onchain API",
    version="0.1.0",
)

# CORS configured to support Solana Actions / Blinks clients
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)

cg_client = CoinGeckoOnchainClient()
mcp_client = CoinGeckoMCPClient()
solana_rpc = SolanaRPCClient()


@app.get("/", include_in_schema=False)
async def serve_ui() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
async def health() -> dict:
    rpc_ok = await solana_rpc.check_health()
    return {
        "status": "ok",
        "service": "soltail-sentinel",
        "coingecko_mode": "pro" if cg_client.pro_key else "free_onchain_and_keyless_mcp",
        "coingecko_mcp_endpoint": mcp_client.endpoint,
        "solana_rpc_ok": rpc_ok,
    }


@app.get("/api/mcp/status")
async def mcp_status():
    return await mcp_client.check_status()


@app.get("/api/radar")
async def solana_radar():
    try:
        return await build_solana_radar(cg_client)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"CoinGecko Onchain Radar error: {exc}") from exc


@app.get("/api/dd/{query}")
async def token_due_diligence(query: str):
    try:
        return await analyze_solana_token(cg_client, query)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"CoinGecko DD pipeline error: {exc}") from exc


@app.get("/api/wallet/{address}")
async def wallet_audit(address: str):
    try:
        return await audit_solana_wallet(solana_rpc, cg_client, address)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Solana wallet audit error: {exc}") from exc


@app.post("/api/chat")
async def grounded_agent_chat(req: ChatRequest):
    try:
        return await run_grounded_chat(cg_client, mcp_client, req.message)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Grounded chat error: {exc}") from exc


@app.get("/api/compare")
async def compare_solana_tokens(tokens: str):
    parts = [p.strip() for p in tokens.split(",") if p.strip()]
    try:
        return await compare_tokens(cg_client, parts)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Compare error: {exc}") from exc


# ── Solana Actions (Blinks) Spec Endpoints ────────────────────────────────────
@app.get("/actions.json")
async def solana_actions_manifest() -> JSONResponse:
    return JSONResponse(
        content={
            "rules": [
                {"pathPattern": "/api/actions/token/**", "apiPath": "/api/actions/token/**"},
            ]
        },
        headers={"X-Action-Version": "2.1.3", "X-Blockchain-Ids": "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"},
    )


@app.get("/api/actions/token/{mint}")
async def solana_token_blink(mint: str) -> JSONResponse:
    """Solana Actions / Blink card exposing live CoinGecko-grounded risk score + Jupiter route."""
    try:
        dd = await analyze_solana_token(cg_client, mint)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return JSONResponse(
        content={
            "type": "action",
            "icon": "https://www.coingecko.com/favicon.ico",
            "title": f"SolTail Audit: {dd.symbol} — Risk {dd.overall_risk_score}/100 ({dd.risk_grade})",
            "description": (
                f"Live CoinGecko-verified DD ({dd.grounding.grounding_score_pct:.0f}% grounded): "
                f"Price ${dd.price_usd or 0:.6f} | Reserve ${dd.total_reserve_in_usd or 0:,.0f} | "
                f"24h Vol ${dd.volume_24h_usd or 0:,.0f} | Est $10K Sell Impact: {dd.est_10k_sell_impact_pct or 0:.2f}%."
            ),
            "label": f"Audit {dd.symbol}",
            "links": {
                "actions": [
                    {
                        "type": "external-link",
                        "label": f"Trade {dd.symbol} on Jupiter",
                        "href": f"https://jup.ag/swap/SOL-{dd.token_address}",
                    },
                    {
                        "type": "external-link",
                        "label": "Verify on GeckoTerminal",
                        "href": f"https://www.geckoterminal.com/solana/tokens/{dd.token_address}",
                    },
                ]
            },
        },
        headers={"X-Action-Version": "2.1.3", "X-Blockchain-Ids": "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"},
    )
