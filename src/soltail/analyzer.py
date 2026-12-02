"""
Quantitative 5-Pillar Risk Engine & 'Why Did It Move?' Attribution Engine.

All analytical metrics and natural-language claims are strictly derived from
live CoinGecko Onchain API / MCP responses and verified via grounding.verify_claims().
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from .coingecko import CoinGeckoOnchainClient, ReceiptLedger, _safe_float, _safe_int, _utc_now
from .grounding import verify_claims
from .models import (
    CandlePoint,
    GroundedClaim,
    RadarPoolItem,
    RadarResponse,
    RiskPillar,
    TokenDueDiligence,
    TradeSnapshot,
)


def _fmt_usd(val: float | None) -> str:
    if val is None:
        return "N/A"
    if abs(val) == 0:
        return "$0.00"
    if abs(val) >= 1e9:
        return f"${val / 1e9:.2f}B"
    if abs(val) >= 1e6:
        return f"${val / 1e6:.2f}M"
    if abs(val) >= 1e3:
        return f"${val / 1e3:.2f}K"
    if abs(val) >= 1.0:
        return f"${val:.2f}"
    if abs(val) >= 0.0001:
        return f"${val:.6f}"
    return f"${val:.8f}"


def _severity(score: int) -> str:
    if score >= 75:
        return "CRITICAL"
    if score >= 50:
        return "HIGH"
    if score >= 25:
        return "MODERATE"
    return "LOW"


def _risk_grade(score: int) -> str:
    if score >= 70:
        return "HIGH RISK"
    if score >= 45:
        return "ELEVATED RISK"
    if score >= 25:
        return "MODERATE RISK"
    return "LOW RISK"


def _pool_age_hours(created_at: str | None) -> float | None:
    if not created_at:
        return None
    try:
        dt = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        return max(0.0, (datetime.now(timezone.utc) - dt).total_seconds() / 3600.0)
    except ValueError:
        return None


def _parse_radar_pool(pool: dict[str, Any], source_feed: str) -> RadarPoolItem | None:
    attrs = pool.get("attributes") or {}
    rels = pool.get("relationships") or {}
    base_id = ((rels.get("base_token") or {}).get("data") or {}).get("id", "")
    dex_id = ((rels.get("dex") or {}).get("data") or {}).get("id", "solana-dex")
    token_addr = base_id.split("solana_")[-1] if "solana_" in base_id else ""
    pool_addr = attrs.get("address", "")
    if not token_addr or not pool_addr:
        return None

    reserve = _safe_float(attrs.get("reserve_in_usd"))
    vol24 = _safe_float((attrs.get("volume_usd") or {}).get("h24"))
    chg1 = _safe_float((attrs.get("price_change_percentage") or {}).get("h1"))
    chg24 = _safe_float((attrs.get("price_change_percentage") or {}).get("h24"))
    tx24 = (attrs.get("transactions") or {}).get("h24") or {}
    buys24 = _safe_int(tx24.get("buys"))
    sells24 = _safe_int(tx24.get("sells"))
    age_h = _pool_age_hours(attrs.get("pool_created_at"))
    turnover = (vol24 / reserve) if (vol24 is not None and reserve and reserve > 0) else None

    tags: list[str] = []
    if chg1 is not None and abs(chg1) >= 15.0:
        tags.append(f"1H_SPIKE ({chg1:+.1f}%)")
    if chg24 is not None and abs(chg24) >= 40.0:
        tags.append(f"24H_SURGE ({chg24:+.1f}%)")
    if turnover is not None and turnover >= 8.0:
        tags.append(f"HIGH_TURNOVER ({turnover:.1f}x)")
    if reserve is not None and reserve < 50_000:
        tags.append("THIN_LIQUIDITY")
    if age_h is not None and age_h < 24.0:
        tags.append(f"FRESH_POOL ({age_h:.1f}h)")
    if buys24 is not None and sells24 is not None and (buys24 + sells24) > 50:
        buy_share = buys24 / (buys24 + sells24)
        if buy_share >= 0.65:
            tags.append("BUY_PRESSURE")
        elif buy_share <= 0.35:
            tags.append("SELL_PRESSURE")

    return RadarPoolItem(
        pool_address=pool_addr,
        token_address=token_addr,
        name=attrs.get("name", token_addr[:8]),
        dex=dex_id,
        price_usd=_safe_float(attrs.get("base_token_price_usd")),
        reserve_in_usd=reserve,
        volume_24h_usd=vol24,
        price_change_h1_pct=chg1,
        price_change_h24_pct=chg24,
        buys_24h=buys24,
        sells_24h=sells24,
        turnover_ratio=round(turnover, 2) if turnover is not None else None,
        pool_age_hours=round(age_h, 1) if age_h is not None else None,
        anomaly_tags=tags,
        source_feed=source_feed,
        geckoterminal_url=f"https://www.geckoterminal.com/solana/pools/{pool_addr}",
    )


async def build_solana_radar(cg: CoinGeckoOnchainClient) -> RadarResponse:
    ledger = ReceiptLedger()
    sol_price, sol_chg, _ = await cg.get_sol_price(ledger)
    trending_raw = await cg.get_trending_solana_pools(ledger)
    new_raw = await cg.get_new_solana_pools(ledger)

    seen_pools: set[str] = set()
    items: list[RadarPoolItem] = []
    for raw, feed in [(trending_raw, "trending"), (new_raw, "new_pools")]:
        for p in raw:
            parsed = _parse_radar_pool(p, feed)
            if parsed and parsed.pool_address not in seen_pools:
                seen_pools.add(parsed.pool_address)
                items.append(parsed)

    # Sort by anomaly richness then 24h volume
    items.sort(
        key=lambda x: (len(x.anomaly_tags), x.volume_24h_usd or 0.0),
        reverse=True,
    )
    return RadarResponse(
        generated_at_utc=_utc_now(),
        sol_price_usd=sol_price,
        sol_change_24h_pct=sol_chg,
        pools=items[:24],
        receipts=ledger.receipts,
    )


async def analyze_solana_token(
    cg: CoinGeckoOnchainClient,
    query: str,
    *,
    include_deep: bool = True,
) -> TokenDueDiligence:
    ledger = ReceiptLedger()
    mint = await cg.search_solana_token(query, ledger)
    if not mint:
        raise ValueError(f"No live Solana token or pool found on CoinGecko for '{query}'.")

    token_data, top_pools, token_rid = await cg.get_token_with_top_pools(mint, ledger)
    t_attrs = token_data.get("attributes") or {}
    symbol = t_attrs.get("symbol") or mint[:6]
    name = t_attrs.get("name") or symbol
    price_usd = _safe_float(t_attrs.get("price_usd"))
    fdv_usd = _safe_float(t_attrs.get("fdv_usd"))
    mcap_usd = _safe_float(t_attrs.get("market_cap_usd"))
    total_reserve = _safe_float(t_attrs.get("total_reserve_in_usd"))
    vol24 = _safe_float((t_attrs.get("volume_usd") or {}).get("h24"))

    primary_pool = top_pools[0] if top_pools else None
    p_attrs = (primary_pool or {}).get("attributes") or {}
    p_rels = (primary_pool or {}).get("relationships") or {}
    primary_pool_addr = p_attrs.get("address")
    primary_pool_name = p_attrs.get("name")
    primary_dex = ((p_rels.get("dex") or {}).get("data") or {}).get("id")
    primary_reserve = _safe_float(p_attrs.get("reserve_in_usd")) or total_reserve
    pool_age_h = _pool_age_hours(p_attrs.get("pool_created_at"))

    chg_m5 = _safe_float((p_attrs.get("price_change_percentage") or {}).get("m5"))
    chg_h1 = _safe_float((p_attrs.get("price_change_percentage") or {}).get("h1"))
    chg_h6 = _safe_float((p_attrs.get("price_change_percentage") or {}).get("h6"))
    chg_h24 = _safe_float((p_attrs.get("price_change_percentage") or {}).get("h24"))

    tx24 = (p_attrs.get("transactions") or {}).get("h24") or {}
    buys_24h = _safe_int(tx24.get("buys"))
    sells_24h = _safe_int(tx24.get("sells"))
    buyers_24h = _safe_int(tx24.get("buyers"))
    sellers_24h = _safe_int(tx24.get("sellers"))

    candles: list[CandlePoint] = []
    trades: list[TradeSnapshot] = []
    ohlcv_rid: str | None = None
    trades_rid: str | None = None

    if primary_pool_addr and include_deep:
        ohlcv_res, trades_res = await asyncio.gather(
            cg.get_pool_ohlcv_1h(primary_pool_addr, ledger, limit=24),
            cg.get_pool_trades(primary_pool_addr, ledger),
            return_exceptions=True,
        )
        if not isinstance(ohlcv_res, Exception):
            raw_ohlcv, ohlcv_rid = ohlcv_res
            for row in reversed(raw_ohlcv):  # chronological oldest -> newest
                if len(row) >= 6:
                    candles.append(
                        CandlePoint(
                            timestamp=int(row[0]),
                            open=float(row[1]),
                            high=float(row[2]),
                            low=float(row[3]),
                            close=float(row[4]),
                            volume_usd=float(row[5]),
                        )
                    )
        if not isinstance(trades_res, Exception):
            raw_trades, trades_rid = trades_res
            for t in raw_trades:
                ta = t.get("attributes") or {}
                trades.append(
                    TradeSnapshot(
                        tx_hash=ta.get("tx_hash", ""),
                        block_timestamp=ta.get("block_timestamp", ""),
                        kind=ta.get("kind", "unknown"),
                        volume_usd=_safe_float(ta.get("volume_in_usd")) or 0.0,
                        price_usd=_safe_float(ta.get("price_to_in_usd"))
                        or _safe_float(ta.get("price_from_in_usd"))
                        or (price_usd or 0.0),
                        maker=ta.get("tx_from_address"),
                    )
                )

    # Derived deterministic metrics tracked for grounding verification
    derived_nums: list[float] = []

    # 1. Liquidity & $10k exit impact pillar (constant-product proxy: ~2 * trade / reserve)
    est_10k_impact: float | None = None
    if primary_reserve and primary_reserve > 0:
        est_10k_impact = min(99.9, round((2.0 * 10_000.0 / primary_reserve) * 100.0, 2))
        derived_nums.append(est_10k_impact)

    if primary_reserve is None or primary_reserve < 25_000:
        liq_score = 92
    elif primary_reserve < 100_000:
        liq_score = 72
    elif primary_reserve < 500_000:
        liq_score = 45
    elif primary_reserve < 2_000_000:
        liq_score = 22
    else:
        liq_score = 10

    liq_to_fdv = (total_reserve / fdv_usd * 100.0) if (total_reserve and fdv_usd and fdv_usd > 0) else None
    if liq_to_fdv is not None:
        derived_nums.append(round(liq_to_fdv, 2))
        if liq_to_fdv < 1.0:
            liq_score = min(100, liq_score + 15)

    # 2. Turnover / Wash-trading anomaly pillar
    turnover = (vol24 / primary_reserve) if (vol24 is not None and primary_reserve and primary_reserve > 0) else None
    if turnover is not None:
        derived_nums.append(round(turnover, 2))
    if turnover is None:
        turn_score = 55
    elif turnover > 25.0:
        turn_score = 88
    elif turnover > 10.0:
        turn_score = 65
    elif turnover > 3.0:
        turn_score = 35
    elif turnover < 0.05:
        turn_score = 60  # dead/illiquid pool
    else:
        turn_score = 18

    # 3. Order-flow & participant balance pillar
    buy_ratio_pct: float | None = None
    if buys_24h is not None and sells_24h is not None and (buys_24h + sells_24h) > 0:
        buy_ratio_pct = round((buys_24h / (buys_24h + sells_24h)) * 100.0, 1)
        derived_nums.extend([buy_ratio_pct, float(buys_24h + sells_24h)])
    if buy_ratio_pct is None:
        flow_score = 50
    elif buy_ratio_pct < 35.0 or buy_ratio_pct > 80.0:
        flow_score = 70
    elif buy_ratio_pct < 42.0 or buy_ratio_pct > 70.0:
        flow_score = 42
    else:
        flow_score = 20

    # 4. Pool maturity & age pillar
    if pool_age_h is not None:
        derived_nums.append(round(pool_age_h, 1))
        derived_nums.append(round(pool_age_h / 24.0, 1))
    if pool_age_h is None:
        age_score = 50
    elif pool_age_h < 24.0:
        age_score = 90
    elif pool_age_h < 72.0:
        age_score = 72
    elif pool_age_h < 24 * 14:
        age_score = 45
    elif pool_age_h < 24 * 90:
        age_score = 25
    else:
        age_score = 10

    # 5. OHLCV realized volatility pillar
    range_24h_pct: float | None = None
    peak_candle: CandlePoint | None = None
    if candles:
        hi = max(c.high for c in candles)
        lo = min(c.low for c in candles)
        if lo > 0:
            range_24h_pct = round(((hi - lo) / lo) * 100.0, 1)
            derived_nums.extend([range_24h_pct, hi, lo])
        peak_candle = max(candles, key=lambda c: c.volume_usd)
        derived_nums.append(round(peak_candle.volume_usd, 2))

    if range_24h_pct is None:
        vol_score = 45
    elif range_24h_pct > 80.0:
        vol_score = 88
    elif range_24h_pct > 35.0:
        vol_score = 62
    elif range_24h_pct > 15.0:
        vol_score = 38
    else:
        vol_score = 15

    pillars = [
        RiskPillar(
            name="Liquidity Depth & Exit Slippage",
            score=liq_score,
            severity=_severity(liq_score),
            detail=(
                f"Primary pool holds {_fmt_usd(primary_reserve)} reserve "
                + (f"(~{est_10k_impact:.2f}% est. impact on a $10K sell)" if est_10k_impact is not None else "")
                + (f"; Liquidity/FDV = {liq_to_fdv:.2f}%" if liq_to_fdv is not None else "")
            ),
            receipt_ids=[token_rid],
        ),
        RiskPillar(
            name="Turnover & Wash-Trade Anomaly",
            score=turn_score,
            severity=_severity(turn_score),
            detail=(
                f"24h volume {_fmt_usd(vol24)} vs reserve {_fmt_usd(primary_reserve)} "
                + (f"({turnover:.2f}x daily turnover)" if turnover is not None else "")
            ),
            receipt_ids=[token_rid],
        ),
        RiskPillar(
            name="Order-Flow Imbalance",
            score=flow_score,
            severity=_severity(flow_score),
            detail=(
                f"24h trades: {buys_24h} buys vs {sells_24h} sells ({buy_ratio_pct:.1f}% buy share)"
                if buy_ratio_pct is not None
                else "Order-flow counts unavailable on primary pool"
            ),
            receipt_ids=[token_rid],
        ),
        RiskPillar(
            name="Pool Maturity & Survival Age",
            score=age_score,
            severity=_severity(age_score),
            detail=(
                f"Primary pool age: {pool_age_h / 24.0:.1f} days ({pool_age_h:.1f} hours)"
                if pool_age_h is not None
                else "Pool creation timestamp unavailable"
            ),
            receipt_ids=[token_rid],
        ),
        RiskPillar(
            name="24h Realized Volatility",
            score=vol_score,
            severity=_severity(vol_score),
            detail=(
                f"24h high-low trading range: {range_24h_pct:.1f}% across {len(candles)} hourly candles"
                if range_24h_pct is not None
                else "Hourly OHLCV range unavailable"
            ),
            receipt_ids=[ohlcv_rid] if ohlcv_rid else [token_rid],
        ),
    ]

    overall_score = round(
        0.30 * liq_score
        + 0.20 * turn_score
        + 0.15 * flow_score
        + 0.15 * age_score
        + 0.20 * vol_score
    )
    derived_nums.append(float(overall_score))

    # Build grounded "Why Did It Move?" + Due Diligence claims
    claims: list[GroundedClaim] = []

    price_claim = (
        f"{symbol} trades at {_fmt_usd(price_usd)} with {_fmt_usd(total_reserve)} total Solana onchain reserve"
        + (f" and {_fmt_usd(fdv_usd)} FDV" if fdv_usd is not None else "")
        + (f"; 24h volume is {_fmt_usd(vol24)}" if vol24 is not None else "")
        + f" [{token_rid}]."
    )
    claims.append(GroundedClaim(claim_text=price_claim, receipt_ids=[token_rid]))

    if chg_h1 is not None or chg_h24 is not None:
        parts = []
        if chg_m5 is not None:
            parts.append(f"5m {chg_m5:+.2f}%")
        if chg_h1 is not None:
            parts.append(f"1h {chg_h1:+.2f}%")
        if chg_h6 is not None:
            parts.append(f"6h {chg_h6:+.2f}%")
        if chg_h24 is not None:
            parts.append(f"24h {chg_h24:+.2f}%")
        direction = (
            "accelerating upward momentum"
            if (chg_h24 or 0) > 10 and (chg_h1 or 0) > 0
            else "pullback after prior move"
            if (chg_h24 or 0) > 10 and (chg_h1 or 0) < 0
            else "downward sell pressure"
            if (chg_h24 or 0) < -10
            else "range-bound price action"
        )
        claims.append(
            GroundedClaim(
                claim_text=f"Price action shows {direction} across timeframes ({', '.join(parts)}) [{token_rid}].",
                receipt_ids=[token_rid],
            )
        )

    if buy_ratio_pct is not None and buys_24h is not None and sells_24h is not None:
        claims.append(
            GroundedClaim(
                claim_text=(
                    f"Primary pool ({primary_pool_name or primary_pool_addr}) recorded {buys_24h} buys vs "
                    f"{sells_24h} sells in 24h ({buy_ratio_pct:.1f}% buy ratio)"
                    + (f" across {buyers_24h} unique buyers and {sellers_24h} unique sellers" if buyers_24h is not None and sellers_24h is not None else "")
                    + f" [{token_rid}]."
                ),
                receipt_ids=[token_rid],
            )
        )

    if peak_candle is not None and ohlcv_rid and range_24h_pct is not None:
        peak_utc = datetime.fromtimestamp(peak_candle.timestamp, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        claims.append(
            GroundedClaim(
                claim_text=(
                    f"Peak hourly activity hit at {peak_utc} with {_fmt_usd(peak_candle.volume_usd)} volume; "
                    f"24h high-low spread reached {range_24h_pct:.1f}% [{ohlcv_rid}]."
                ),
                receipt_ids=[ohlcv_rid],
            )
        )

    if trades and trades_rid:
        buy_v = sum(t.volume_usd for t in trades if t.kind == "buy")
        sell_v = sum(t.volume_usd for t in trades if t.kind == "sell")
        max_t = max(trades, key=lambda t: t.volume_usd)
        derived_nums.extend([round(buy_v, 2), round(sell_v, 2), round(max_t.volume_usd, 2)])
        claims.append(
            GroundedClaim(
                claim_text=(
                    f"Tape flow across the {len(trades)} latest swaps shows {_fmt_usd(buy_v)} buy volume vs "
                    f"{_fmt_usd(sell_v)} sell volume, led by a {_fmt_usd(max_t.volume_usd)} {max_t.kind} print [{trades_rid}]."
                ),
                receipt_ids=[trades_rid],
            )
        )

    if est_10k_impact is not None:
        claims.append(
            GroundedClaim(
                claim_text=(
                    f"Liquidity risk check: a $10K market sell against {_fmt_usd(primary_reserve)} pool reserve "
                    f"carries an estimated {est_10k_impact:.2f}% AMM price impact; composite risk score is "
                    f"{overall_score}/100 ({_risk_grade(overall_score)}) [{token_rid}]."
                ),
                receipt_ids=[token_rid],
            )
        )

    grounding = verify_claims(claims, ledger.receipts, derived_numbers=derived_nums)

    # Assemble copyable Markdown Due-Diligence Memo
    memo_lines = [
        f"# SolTail Sentinel Due-Diligence Memo: {name} ({symbol})",
        f"- **Solana Mint:** `{mint}`",
        f"- **Generated (UTC):** {_utc_now()}",
        f"- **Composite Risk Score:** **{overall_score}/100 ({_risk_grade(overall_score)})**",
        f"- **Zero-Hallucination Grounding Audit:** **{grounding.grounding_score_pct:.1f}% Verified ({grounding.verified_claims}/{grounding.total_claims} claims traced to CoinGecko receipts)**",
        "",
        "## Why Did It Move? & Grounded Findings",
    ]
    for c in claims:
        badge = "VERIFIED" if c.verified else "FLAGGED"
        memo_lines.append(f"- [{badge}] {c.claim_text}")
    memo_lines.append("")
    memo_lines.append("## 5-Pillar Risk Breakdown")
    for p in pillars:
        memo_lines.append(f"- **{p.name}**: `{p.score}/100` ({p.severity}) — {p.detail}")
    memo_lines.append("")
    memo_lines.append("## Verifiable Data Receipts")
    for r in ledger.receipts:
        memo_lines.append(f"- **[{r.receipt_id}]** `{r.source}` (`HTTP {r.http_status}`, {r.fetched_at_utc}) — {r.summary} | {r.verification_url or r.endpoint}")

    links = {
        "geckoterminal_token": f"https://www.geckoterminal.com/solana/tokens/{mint}",
        "solscan": f"https://solscan.io/token/{mint}",
        "jupiter_swap": f"https://jup.ag/swap/SOL-{mint}",
        "solana_blink_action": f"/api/actions/token/{mint}",
    }
    if primary_pool_addr:
        links["geckoterminal_pool"] = f"https://www.geckoterminal.com/solana/pools/{primary_pool_addr}"

    return TokenDueDiligence(
        generated_at_utc=_utc_now(),
        token_address=mint,
        symbol=symbol,
        name=name,
        price_usd=price_usd,
        fdv_usd=fdv_usd,
        market_cap_usd=mcap_usd,
        total_reserve_in_usd=total_reserve,
        volume_24h_usd=vol24,
        price_change_m5_pct=chg_m5,
        price_change_h1_pct=chg_h1,
        price_change_h6_pct=chg_h6,
        price_change_h24_pct=chg_h24,
        primary_pool_address=primary_pool_addr,
        primary_pool_name=primary_pool_name,
        primary_dex=primary_dex,
        pool_age_hours=round(pool_age_h, 1) if pool_age_h is not None else None,
        buys_24h=buys_24h,
        sells_24h=sells_24h,
        buyers_24h=buyers_24h,
        sellers_24h=sellers_24h,
        est_10k_sell_impact_pct=est_10k_impact,
        overall_risk_score=overall_score,
        risk_grade=_risk_grade(overall_score),
        risk_pillars=pillars,
        why_did_it_move=claims,
        memo_markdown="\n".join(memo_lines),
        grounding=grounding,
        candles_1h=candles,
        recent_trades=trades[:25],
        receipts=ledger.receipts,
        links=links,
    )
