from __future__ import annotations

from typing import Any
from pydantic import BaseModel, Field


class DataReceipt(BaseModel):
    """Immutable provenance receipt for every CoinGecko / Solana API call."""

    receipt_id: str
    source: str  # e.g. "coingecko_onchain", "coingecko_mcp", "coingecko_v3", "solana_rpc"
    endpoint: str
    fetched_at_utc: str
    http_status: int
    verification_url: str | None = None
    extracted_numbers: dict[str, float | int | str] = Field(default_factory=dict)
    summary: str = ""


class GroundedClaim(BaseModel):
    claim_text: str
    receipt_ids: list[str]
    numeric_values: list[float] = Field(default_factory=list)
    verified: bool = True
    verification_note: str = ""


class GroundingVerification(BaseModel):
    total_claims: int
    verified_claims: int
    ungrounded_claims: list[str] = Field(default_factory=list)
    grounding_score_pct: float
    strict_pass: bool


class RiskPillar(BaseModel):
    name: str
    score: int  # 0 (safest) to 100 (highest risk)
    severity: str  # "LOW" | "MODERATE" | "HIGH" | "CRITICAL"
    detail: str
    receipt_ids: list[str] = Field(default_factory=list)


class CandlePoint(BaseModel):
    timestamp: int
    open: float
    high: float
    low: float
    close: float
    volume_usd: float


class TradeSnapshot(BaseModel):
    tx_hash: str
    block_timestamp: str
    kind: str  # "buy" | "sell"
    volume_usd: float
    price_usd: float
    maker: str | None = None


class TokenDueDiligence(BaseModel):
    generated_at_utc: str
    token_address: str
    symbol: str
    name: str
    price_usd: float | None = None
    fdv_usd: float | None = None
    market_cap_usd: float | None = None
    total_reserve_in_usd: float | None = None
    volume_24h_usd: float | None = None
    price_change_m5_pct: float | None = None
    price_change_h1_pct: float | None = None
    price_change_h6_pct: float | None = None
    price_change_h24_pct: float | None = None
    primary_pool_address: str | None = None
    primary_pool_name: str | None = None
    primary_dex: str | None = None
    pool_age_hours: float | None = None
    buys_24h: int | None = None
    sells_24h: int | None = None
    buyers_24h: int | None = None
    sellers_24h: int | None = None
    est_10k_sell_impact_pct: float | None = None
    overall_risk_score: int
    risk_grade: str  # "LOW RISK" | "MODERATE RISK" | "ELEVATED RISK" | "HIGH RISK"
    risk_pillars: list[RiskPillar]
    why_did_it_move: list[GroundedClaim]
    memo_markdown: str
    grounding: GroundingVerification
    candles_1h: list[CandlePoint] = Field(default_factory=list)
    recent_trades: list[TradeSnapshot] = Field(default_factory=list)
    receipts: list[DataReceipt] = Field(default_factory=list)
    links: dict[str, str] = Field(default_factory=dict)


class RadarPoolItem(BaseModel):
    pool_address: str
    token_address: str
    name: str
    dex: str
    price_usd: float | None = None
    reserve_in_usd: float | None = None
    volume_24h_usd: float | None = None
    price_change_h1_pct: float | None = None
    price_change_h24_pct: float | None = None
    buys_24h: int | None = None
    sells_24h: int | None = None
    turnover_ratio: float | None = None
    pool_age_hours: float | None = None
    anomaly_tags: list[str] = Field(default_factory=list)
    source_feed: str  # "trending" | "new_pools"
    geckoterminal_url: str


class RadarResponse(BaseModel):
    generated_at_utc: str
    sol_price_usd: float | None = None
    sol_change_24h_pct: float | None = None
    pools: list[RadarPoolItem]
    receipts: list[DataReceipt]


class WalletTokenHolding(BaseModel):
    mint: str
    symbol: str
    name: str
    ui_amount: float
    price_usd: float | None = None
    value_usd: float | None = None
    reserve_in_usd: float | None = None
    volume_24h_usd: float | None = None
    exit_impact_pct: float | None = None
    risk_flag: str  # "LIQUID" | "THIN_LIQUIDITY" | "ILLIQUID_TRAP" | "UNPRICED_LONG_TAIL"
    geckoterminal_url: str


class WalletPortfolioAudit(BaseModel):
    generated_at_utc: str
    wallet_address: str
    sol_balance: float
    sol_value_usd: float | None = None
    total_priced_usd: float
    illiquid_exposure_usd: float
    illiquid_exposure_pct: float
    token_count: int
    holdings: list[WalletTokenHolding]
    audit_claims: list[GroundedClaim]
    grounding: GroundingVerification
    receipts: list[DataReceipt]


class MCPStatusResponse(BaseModel):
    endpoint: str
    connected: bool
    protocol_version: str | None = None
    server_name: str | None = None
    server_version: str | None = None
    session_id: str | None = None
    tools: list[str] = Field(default_factory=list)
    error: str | None = None
