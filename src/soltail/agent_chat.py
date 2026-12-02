"""
Grounded Natural-Language Agent & Multi-Token Comparator for SolTail Sentinel.

Supports:
1. Natural-language Solana research prompts ("Why is CLAUDIA pumping?", "Compare BONK vs JUP",
   "Show top Solana trending risks", "Audit <mint>") using live CoinGecko Onchain + MCP tools.
2. Optional Gemini / OpenAI narrative synthesis strictly gated by verify_claims():
   if an external LLM introduces ANY unverified number, it is rejected and automatically
   replaced with 100% receipt-verified deterministic claims.
"""
from __future__ import annotations

import asyncio
import os
import re
from typing import Any

import httpx
from pydantic import BaseModel, Field

from .analyzer import _fmt_usd, analyze_solana_token, build_solana_radar
from .coingecko import CoinGeckoMCPClient, CoinGeckoOnchainClient, _utc_now
from .grounding import verify_claims
from .models import DataReceipt, GroundedClaim, GroundingVerification, TokenDueDiligence

_MINT_RE = re.compile(r"\b[1-9A-HJ-NP-Za-km-z]{32,44}\b")
_STOPWORDS = {
    "WHY", "DID", "WHAT", "HOW", "IS", "ARE", "THE", "THIS", "THAT", "AND", "FOR",
    "WITH", "COMPARE", "VS", "VERSUS", "AUDIT", "CHECK", "ANALYZE", "RISK", "RUG",
    "TOKEN", "COIN", "POOL", "SOLANA", "MOVING", "PUMPING", "DUMPING", "MOVE",
    "TODAY", "NOW", "LIVE", "PRICE", "LIQUIDITY", "VOLUME", "TRENDING", "TOP",
    "RADAR", "MEMO", "SHOW", "TELL", "ABOUT", "SAFE", "BUY", "SELL", "BEST", "NEW",
}


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=2, max_length=600)


class ChatResponse(BaseModel):
    generated_at_utc: str
    user_message: str
    intent: str
    answer_markdown: str
    claims: list[GroundedClaim]
    grounding: GroundingVerification
    receipts: list[DataReceipt]
    llm_enhanced: bool = False
    referenced_tokens: list[str] = Field(default_factory=list)


class TokenCompareItem(BaseModel):
    token_address: str
    symbol: str
    name: str
    price_usd: float | None = None
    total_reserve_in_usd: float | None = None
    volume_24h_usd: float | None = None
    price_change_h24_pct: float | None = None
    est_10k_sell_impact_pct: float | None = None
    overall_risk_score: int
    risk_grade: str
    grounding_score_pct: float
    geckoterminal_url: str


class CompareResponse(BaseModel):
    generated_at_utc: str
    tokens: list[TokenCompareItem]
    winner_safest_symbol: str | None = None
    summary_claims: list[GroundedClaim]
    grounding: GroundingVerification
    receipts: list[DataReceipt]


def _extract_candidate_queries(message: str) -> list[str]:
    mints = _MINT_RE.findall(message)
    if mints:
        return list(dict.fromkeys(mints))[:3]

    # Look for $TICKER or uppercase/mixed ticker tokens
    dollar_tickers = re.findall(r"\$([A-Za-z][A-Za-z0-9]{1,12})\b", message)
    if dollar_tickers:
        return list(dict.fromkeys(t.upper() for t in dollar_tickers))[:3]

    # Look for "compare X vs Y" or "audit X"
    m_cmp = re.search(r"(?:compare|vs\.?|versus)\s+([A-Za-z0-9]{2,14})\s+(?:vs\.?|versus|and|with)\s+([A-Za-z0-9]{2,14})", message, re.I)
    if m_cmp:
        return [m_cmp.group(1).upper(), m_cmp.group(2).upper()]

    # Fallback: uppercase words not in stopwords
    words = re.findall(r"\b[A-Z][A-Z0-9]{1,10}\b", message)
    filtered = [w for w in words if w not in _STOPWORDS]
    if filtered:
        return list(dict.fromkeys(filtered))[:3]

    # Try well-known Solana ticker mentions case-insensitively
    known = ["bonk", "jup", "wif", "popcat", "ray", "orca", "pyth", "trump", "pengu", "fartcoin", "ai16z", "usdc"]
    lower = message.lower()
    found = [k.upper() for k in known if re.search(rf"\b{k}\b", lower)]
    return found[:3]


async def compare_tokens(cg: CoinGeckoOnchainClient, queries: list[str]) -> CompareResponse:
    cleaned = [q.strip() for q in queries if q.strip()][:3]
    if len(cleaned) < 2:
        raise ValueError("Provide at least 2 Solana tokens (mints or tickers) to compare.")

    dds: list[TokenDueDiligence] = await asyncio.gather(
        *[analyze_solana_token(cg, q, include_deep=False) for q in cleaned]
    )

    # Re-index receipts cleanly so receipt_ids are globally unique across compared tokens
    merged_receipts: list[DataReceipt] = []
    derived: list[float] = []
    token_first_rid: dict[str, str] = {}
    for dd in dds:
        for i, rec in enumerate(dd.receipts):
            new_id = f"R{len(merged_receipts) + 1}"
            if i == 0:
                token_first_rid[dd.symbol] = new_id
            merged_receipts.append(rec.model_copy(update={"receipt_id": new_id}))

    items: list[TokenCompareItem] = []
    for dd in dds:
        items.append(
            TokenCompareItem(
                token_address=dd.token_address,
                symbol=dd.symbol,
                name=dd.name,
                price_usd=dd.price_usd,
                total_reserve_in_usd=dd.total_reserve_in_usd,
                volume_24h_usd=dd.volume_24h_usd,
                price_change_h24_pct=dd.price_change_h24_pct,
                est_10k_sell_impact_pct=dd.est_10k_sell_impact_pct,
                overall_risk_score=dd.overall_risk_score,
                risk_grade=dd.risk_grade,
                grounding_score_pct=dd.grounding.grounding_score_pct,
                geckoterminal_url=dd.links.get("geckoterminal_token", ""),
            )
        )
        derived.append(float(dd.overall_risk_score))
        if dd.est_10k_sell_impact_pct is not None:
            derived.append(dd.est_10k_sell_impact_pct)

    safest = min(items, key=lambda x: x.overall_risk_score)
    riskiest = max(items, key=lambda x: x.overall_risk_score)
    all_first_rids = list(token_first_rid.values())

    claims = [
        GroundedClaim(
            claim_text=(
                f"Lowest composite risk: {safest.symbol} ({safest.overall_risk_score}/100, {safest.risk_grade}) "
                f"with {_fmt_usd(safest.total_reserve_in_usd)} reserve and {_fmt_usd(safest.volume_24h_usd)} 24h volume "
                f"[{token_first_rid[safest.symbol]}]."
            ),
            receipt_ids=[token_first_rid[safest.symbol]],
        ),
        GroundedClaim(
            claim_text=(
                f"Highest composite risk: {riskiest.symbol} ({riskiest.overall_risk_score}/100, {riskiest.risk_grade}) "
                f"with {_fmt_usd(riskiest.total_reserve_in_usd)} reserve and "
                + (
                    f"{riskiest.est_10k_sell_impact_pct:.2f}% est. $10K sell impact "
                    if riskiest.est_10k_sell_impact_pct is not None
                    else "thin exit depth "
                )
                + f"[{token_first_rid[riskiest.symbol]}]."
            ),
            receipt_ids=[token_first_rid[riskiest.symbol]],
        ),
    ]
    grounding = verify_claims(claims, merged_receipts, derived_numbers=derived)

    return CompareResponse(
        generated_at_utc=_utc_now(),
        tokens=items,
        winner_safest_symbol=safest.symbol,
        summary_claims=claims,
        grounding=grounding,
        receipts=merged_receipts,
    )


async def _optional_llm_polish(
    user_message: str,
    claims: list[GroundedClaim],
    receipts: list[DataReceipt],
    derived_nums: list[float],
) -> tuple[str | None, bool]:
    """Optional Gemini synthesis strictly guarded by verify_claims(). Never leaks ungrounded numbers."""
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not gemini_key:
        return None, False

    facts_block = "\n".join(f"- {c.claim_text}" for c in claims)
    prompt = (
        "You are SolTail Sentinel, a zero-hallucination Solana onchain analyst. "
        "Answer the user question in 3 concise bullet points using ONLY the verified facts below. "
        "Keep every [R#] receipt citation and NEVER invent or alter any number.\n\n"
        f"User question: {user_message}\n\nVerified CoinGecko facts:\n{facts_block}"
    )
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={gemini_key}",
                json={"contents": [{"parts": [{"text": prompt}]}]},
            )
            resp.raise_for_status()
            text = (
                resp.json()
                .get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
                .strip()
            )
            if not text:
                return None, False
            # Strict Zero-Hallucination Guard on LLM output!
            all_rids = [r.receipt_id for r in receipts]
            guard_check = verify_claims(
                [GroundedClaim(claim_text=text, receipt_ids=all_rids)],
                receipts,
                derived_numbers=derived_nums,
            )
            if guard_check.strict_pass:
                return text, True
    except Exception:
        pass
    return None, False


async def run_grounded_chat(
    cg: CoinGeckoOnchainClient,
    mcp: CoinGeckoMCPClient,
    message: str,
) -> ChatResponse:
    msg = message.strip()
    lower = msg.lower()
    candidates = _extract_candidate_queries(msg)

    # Intent 1: Multi-token comparison
    if len(candidates) >= 2 and any(k in lower for k in ("compare", "vs", "versus", "better", "safer", "对比", "比较")):
        cmp = await compare_tokens(cg, candidates[:2])
        md = (
            f"### Grounded Solana Comparison: {' vs '.join(t.symbol for t in cmp.tokens)}\n"
            + "\n".join(f"- **[VERIFIED]** {c.claim_text}" for c in cmp.summary_claims)
        )
        return ChatResponse(
            generated_at_utc=_utc_now(),
            user_message=msg,
            intent="compare_tokens",
            answer_markdown=md,
            claims=cmp.summary_claims,
            grounding=cmp.grounding,
            receipts=cmp.receipts,
            referenced_tokens=[t.token_address for t in cmp.tokens],
        )

    # Intent 2: Live Trending / Anomaly Radar overview
    if not candidates or any(k in lower for k in ("trending", "radar", "top movers", "hot", "异动", "热门", "新池")):
        radar = await build_solana_radar(cg)
        top_pools = radar.pools[:3]
        rid_sol = radar.receipts[0].receipt_id if radar.receipts else "R1"
        rid_trend = radar.receipts[1].receipt_id if len(radar.receipts) > 1 else rid_sol
        derived: list[float] = []
        claims: list[GroundedClaim] = []
        if radar.sol_price_usd is not None and radar.sol_change_24h_pct is not None:
            claims.append(
                GroundedClaim(
                    claim_text=f"SOL trades at {_fmt_usd(radar.sol_price_usd)} ({radar.sol_change_24h_pct:+.2f}% in 24h) [{rid_sol}].",
                    receipt_ids=[rid_sol],
                )
            )
        for p in top_pools:
            for val in (p.price_usd, p.reserve_in_usd, p.volume_24h_usd, p.price_change_h24_pct):
                if val is not None:
                    derived.append(val)
            claims.append(
                GroundedClaim(
                    claim_text=(
                        f"{p.name} ({p.dex}): {_fmt_usd(p.price_usd)}, 24h "
                        + (f"{p.price_change_h24_pct:+.2f}%" if p.price_change_h24_pct is not None else "N/A")
                        + f", reserve {_fmt_usd(p.reserve_in_usd)}, 24h vol {_fmt_usd(p.volume_24h_usd)} "
                        + (f"— flags: {', '.join(p.anomaly_tags)} " if p.anomaly_tags else "")
                        + f"[{rid_trend}]."
                    ),
                    receipt_ids=[rid_trend],
                )
            )
        grounding = verify_claims(claims, radar.receipts, derived_numbers=derived)
        md = "### Live Solana Long-Tail Movers (CoinGecko Onchain Radar)\n" + "\n".join(
            f"- **[VERIFIED]** {c.claim_text}" for c in claims
        )
        return ChatResponse(
            generated_at_utc=_utc_now(),
            user_message=msg,
            intent="solana_radar",
            answer_markdown=md,
            claims=claims,
            grounding=grounding,
            receipts=radar.receipts,
            referenced_tokens=[p.token_address for p in top_pools],
        )

    # Intent 3: Single-token Deep Due Diligence & "Why Did It Move?"
    dd = await analyze_solana_token(cg, candidates[0])
    derived = [float(dd.overall_risk_score)]
    if dd.est_10k_sell_impact_pct is not None:
        derived.append(dd.est_10k_sell_impact_pct)
    for c in dd.why_did_it_move:
        derived.extend(c.numeric_values)

    polished, used_llm = await _optional_llm_polish(msg, dd.why_did_it_move, dd.receipts, derived)
    md = polished or dd.memo_markdown
    return ChatResponse(
        generated_at_utc=_utc_now(),
        user_message=msg,
        intent="token_due_diligence",
        answer_markdown=md,
        claims=dd.why_did_it_move,
        grounding=dd.grounding,
        receipts=dd.receipts,
        llm_enhanced=used_llm,
        referenced_tokens=[dd.token_address],
    )
