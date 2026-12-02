"""
Dual-Engine CoinGecko Client:
1. Official CoinGecko MCP Server (Streamable HTTP JSON-RPC: keyless or Pro).
2. CoinGecko Onchain Solana API (GeckoTerminal v2 / CoinGecko Pro v3 /onchain) + CoinGecko v3 Market API.

Every response generates an immutable DataReceipt for zero-hallucination verification.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from .models import DataReceipt, MCPStatusResponse

USER_AGENT = "SolTail-Sentinel/1.0 (Superteam CoinGecko Hackathon)"

# Canonical Solana mainnet mints for instant zero-search resolution (avoids extra /search calls)
KNOWN_SOLANA_MINTS: dict[str, str] = {
    "BONK": "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263",
    "JUP": "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN",
    "WIF": "EKpQGSJtjMFqKZ9KQanSqYXRcF8fBopzLHYxdM65zcjm",
    "RAY": "4k3Dyjzvzp8eMZWUXbBCjEvwSkkk59S5iCNLY3QrkX6R",
    "ORCA": "orcaEKTdK7LKz57vaAYr9QeNsVEPfiu6QeMU1kektZE",
    "PYTH": "HZ1JovNiVvGrGNiiYvEozEVgZ58xaU3RKwX8eACQBCt3",
    "POPCAT": "7GCihgDB8fe6KNjn2MYtkzZcRjQy3t9GHdC8uHYmW2hr",
    "PENGU": "2zMMhcVQEXDtdEjfvsFS7S7D5oUodfJHE8vd1gnBouau",
    "TRUMP": "6p6xgHyF7AeE6TZkSmFsko444wqoP15icUSqi2jfGiPN",
    "SOL": "So11111111111111111111111111111111111111112",
    "WSOL": "So11111111111111111111111111111111111111112",
    "USDC": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
    "USDT": "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _safe_int(val: Any) -> int | None:
    if val is None or val == "":
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


class ReceiptLedger:
    def __init__(self) -> None:
        self.receipts: list[DataReceipt] = []

    def add(
        self,
        *,
        source: str,
        endpoint: str,
        http_status: int,
        extracted_numbers: dict[str, float | int | str],
        summary: str,
        verification_url: str | None = None,
    ) -> DataReceipt:
        rid = f"R{len(self.receipts) + 1}"
        rec = DataReceipt(
            receipt_id=rid,
            source=source,
            endpoint=endpoint,
            fetched_at_utc=_utc_now(),
            http_status=http_status,
            verification_url=verification_url,
            extracted_numbers=extracted_numbers,
            summary=summary,
        )
        self.receipts.append(rec)
        return rec


class CoinGeckoMCPClient:
    """Live client for CoinGecko's official Streamable HTTP MCP server."""

    def __init__(self, pro_api_key: str | None = None) -> None:
        self.pro_api_key = (pro_api_key or os.getenv("COINGECKO_PRO_API_KEY", "")).strip()
        self.endpoint = (
            "https://mcp.pro-api.coingecko.com/mcp"
            if self.pro_api_key
            else "https://mcp.api.coingecko.com/mcp"
        )

    def _headers(self, session_id: str | None = None) -> dict[str, str]:
        h = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": USER_AGENT,
        }
        if self.pro_api_key:
            h["x-cg-pro-api-key"] = self.pro_api_key
        if session_id:
            h["mcp-session-id"] = session_id
        return h

    @staticmethod
    def _parse_mcp_body(text: str) -> dict[str, Any]:
        text = text.strip()
        if text.startswith("{"):
            return json.loads(text)
        # Parse SSE `data: {...}` frames
        for line in text.splitlines():
            if line.startswith("data:"):
                payload = line[5:].strip()
                if payload.startswith("{"):
                    return json.loads(payload)
        return {}

    async def check_status(self) -> MCPStatusResponse:
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                init_resp = await client.post(
                    self.endpoint,
                    headers=self._headers(),
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {},
                            "clientInfo": {"name": "soltail-sentinel", "version": "1.0.0"},
                        },
                    },
                )
                init_resp.raise_for_status()
                session_id = init_resp.headers.get("mcp-session-id")
                init_json = self._parse_mcp_body(init_resp.text)
                result = init_json.get("result", {})
                server_info = result.get("serverInfo", {})

                tools: list[str] = []
                if session_id:
                    tools_resp = await client.post(
                        self.endpoint,
                        headers=self._headers(session_id),
                        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                    )
                    if tools_resp.status_code == 200:
                        tjson = self._parse_mcp_body(tools_resp.text)
                        tools = [t["name"] for t in tjson.get("result", {}).get("tools", []) if "name" in t]

                return MCPStatusResponse(
                    endpoint=self.endpoint,
                    connected=True,
                    protocol_version=result.get("protocolVersion"),
                    server_name=server_info.get("name"),
                    server_version=server_info.get("version"),
                    session_id=session_id,
                    tools=tools,
                )
        except Exception as exc:
            return MCPStatusResponse(endpoint=self.endpoint, connected=False, error=str(exc))


class CoinGeckoOnchainClient:
    """
    Live CoinGecko Onchain Solana + Market REST client with short TTL cache
    and automatic Pro API upgrade when COINGECKO_PRO_API_KEY is present.
    """

    def __init__(self) -> None:
        self.pro_key = os.getenv("COINGECKO_PRO_API_KEY", "").strip()
        self.demo_key = os.getenv("COINGECKO_DEMO_API_KEY", "").strip()
        self.onchain_base = (
            "https://pro-api.coingecko.com/api/v3/onchain"
            if self.pro_key
            else "https://api.geckoterminal.com/api/v2"
        )
        self.cg_base = (
            "https://pro-api.coingecko.com/api/v3"
            if self.pro_key
            else "https://api.coingecko.com/api/v3"
        )
        self._cache: dict[str, tuple[float, int, dict[str, Any]]] = {}
        self._ttl_seconds = 120.0
        # Free-tier GeckoTerminal enforces ~30 req/min; serialize & pace uncached free calls
        self._sem = asyncio.Semaphore(4 if self.pro_key else 1)
        self._min_interval = 0.05 if self.pro_key else 0.65
        self._last_req_ts = 0.0

    def _headers(self, for_cg_v3: bool = False) -> dict[str, str]:
        h = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self.pro_key:
            h["x-cg-pro-api-key"] = self.pro_key
        elif for_cg_v3 and self.demo_key:
            h["x-cg-demo-api-key"] = self.demo_key
        return h

    async def _get_json(self, url: str, *, for_cg_v3: bool = False) -> tuple[int, dict[str, Any]]:
        now = time.monotonic()
        cached = self._cache.get(url)
        if cached and (now - cached[0]) < self._ttl_seconds:
            return cached[1], cached[2]

        async with self._sem:
            now = time.monotonic()
            cached = self._cache.get(url)
            if cached and (now - cached[0]) < self._ttl_seconds:
                return cached[1], cached[2]

            wait_gap = self._min_interval - (now - self._last_req_ts)
            if wait_gap > 0:
                await asyncio.sleep(wait_gap)

            last_exc: Exception | None = None
            async with httpx.AsyncClient(timeout=18.0) as client:
                for attempt in range(4):
                    try:
                        self._last_req_ts = time.monotonic()
                        resp = await client.get(url, headers=self._headers(for_cg_v3=for_cg_v3))
                        if resp.status_code == 429 and attempt < 3:
                            wait = min(6.0, float(resp.headers.get("Retry-After", 1.8 * (attempt + 1))))
                            await asyncio.sleep(wait)
                            continue
                        resp.raise_for_status()
                        data = resp.json()
                        self._cache[url] = (time.monotonic(), resp.status_code, data)
                        return resp.status_code, data
                    except Exception as exc:
                        last_exc = exc
                        if attempt < 3:
                            await asyncio.sleep(1.0 * (attempt + 1))
            raise last_exc or RuntimeError(f"Failed to fetch {url}")

    async def get_sol_price(self, ledger: ReceiptLedger) -> tuple[float | None, float | None, str]:
        url = f"{self.cg_base}/simple/price?ids=solana&vs_currencies=usd&include_24hr_change=true&include_24hr_vol=true"
        status, data = await self._get_json(url, for_cg_v3=True)
        sol = data.get("solana", {})
        price = _safe_float(sol.get("usd"))
        chg = _safe_float(sol.get("usd_24h_change"))
        vol = _safe_float(sol.get("usd_24h_vol"))
        rec = ledger.add(
            source="coingecko_v3",
            endpoint=url,
            http_status=status,
            verification_url="https://www.coingecko.com/en/coins/solana",
            extracted_numbers={
                k: v for k, v in {
                    "sol_usd": price,
                    "sol_24h_change_pct": chg,
                    "sol_24h_vol_usd": vol,
                }.items() if v is not None
            },
            summary=f"Live SOL price ${price:.2f} (24h: {chg:+.2f}%)" if price is not None and chg is not None else "Live SOL price",
        )
        return price, chg, rec.receipt_id

    async def get_trending_solana_pools(self, ledger: ReceiptLedger) -> list[dict[str, Any]]:
        url = f"{self.onchain_base}/networks/solana/trending_pools?include=base_token,dex&page=1"
        status, data = await self._get_json(url)
        pools = data.get("data", [])
        nums: dict[str, float | int | str] = {"trending_pool_count": len(pools)}
        for idx, p in enumerate(pools[:5]):
            a = p.get("attributes", {})
            if a.get("reserve_in_usd"):
                nums[f"pool_{idx}_reserve_usd"] = float(a["reserve_in_usd"])
            v24 = (a.get("volume_usd") or {}).get("h24")
            if v24:
                nums[f"pool_{idx}_vol24h"] = float(v24)
        ledger.add(
            source="coingecko_onchain",
            endpoint=url,
            http_status=status,
            verification_url="https://www.geckoterminal.com/solana/pools",
            extracted_numbers=nums,
            summary=f"Fetched {len(pools)} live trending Solana pools from CoinGecko Onchain API",
        )
        return pools

    async def get_new_solana_pools(self, ledger: ReceiptLedger) -> list[dict[str, Any]]:
        url = f"{self.onchain_base}/networks/solana/new_pools?include=base_token,dex&page=1"
        status, data = await self._get_json(url)
        pools = data.get("data", [])
        ledger.add(
            source="coingecko_onchain",
            endpoint=url,
            http_status=status,
            verification_url="https://www.geckoterminal.com/solana/new-pools",
            extracted_numbers={"new_pool_count": len(pools)},
            summary=f"Fetched {len(pools)} newly created Solana DEX pools",
        )
        return pools

    async def search_solana_token(self, query: str, ledger: ReceiptLedger) -> str | None:
        q = query.strip().lstrip("$")
        if q.upper() in KNOWN_SOLANA_MINTS:
            return KNOWN_SOLANA_MINTS[q.upper()]
        # Base58 Solana mint addresses are 32-44 chars alphanumeric
        if 32 <= len(q) <= 44 and q.isalnum():
            return q
        url = f"{self.onchain_base}/search/pools?query={httpx.QueryParams({'q': q})['q']}&network=solana&page=1"
        status, data = await self._get_json(url)
        pools = data.get("data", [])
        if not pools:
            return None
        # Pick highest-liquidity matching Solana pool
        pools_sorted = sorted(
            pools,
            key=lambda p: _safe_float((p.get("attributes") or {}).get("reserve_in_usd")) or 0.0,
            reverse=True,
        )
        top = pools_sorted[0]
        base_id = (((top.get("relationships") or {}).get("base_token") or {}).get("data") or {}).get("id", "")
        mint = base_id.split("solana_")[-1] if "solana_" in base_id else None
        ledger.add(
            source="coingecko_onchain",
            endpoint=url,
            http_status=status,
            verification_url=f"https://www.geckoterminal.com/solana/tokens/{mint}" if mint else None,
            extracted_numbers={"search_matches": len(pools)},
            summary=f"Resolved query '{q}' to top Solana pool {top.get('attributes', {}).get('name', '')} ({mint})",
        )
        return mint

    async def get_token_with_top_pools(
        self, mint: str, ledger: ReceiptLedger
    ) -> tuple[dict[str, Any], list[dict[str, Any]], str]:
        url = f"{self.onchain_base}/networks/solana/tokens/{mint}?include=top_pools"
        status, data = await self._get_json(url)
        token_data = data.get("data", {})
        attrs = token_data.get("attributes", {})
        included = [x for x in data.get("included", []) if x.get("type") == "pool"]

        nums: dict[str, float | int | str] = {}
        for field in ("price_usd", "fdv_usd", "market_cap_usd", "total_reserve_in_usd"):
            v = _safe_float(attrs.get(field))
            if v is not None:
                nums[field] = v
        vol24 = _safe_float((attrs.get("volume_usd") or {}).get("h24"))
        if vol24 is not None:
            nums["volume_24h_usd"] = vol24

        # Also index primary pool stats into receipt numbers
        if included:
            p0 = included[0].get("attributes", {})
            if _safe_float(p0.get("reserve_in_usd")) is not None:
                nums["primary_pool_reserve_usd"] = float(p0["reserve_in_usd"])
            for tf in ("m5", "h1", "h6", "h24"):
                pc = _safe_float((p0.get("price_change_percentage") or {}).get(tf))
                if pc is not None:
                    nums[f"price_change_{tf}_pct"] = pc
                tx = (p0.get("transactions") or {}).get(tf) or {}
                for k in ("buys", "sells", "buyers", "sellers"):
                    iv = _safe_int(tx.get(k))
                    if iv is not None:
                        nums[f"{k}_{tf}"] = iv

        rec = ledger.add(
            source="coingecko_onchain",
            endpoint=url,
            http_status=status,
            verification_url=f"https://www.geckoterminal.com/solana/tokens/{mint}",
            extracted_numbers=nums,
            summary=f"Token {attrs.get('symbol', mint[:6])} onchain metadata & {len(included)} top Solana pools",
        )
        return token_data, included, rec.receipt_id

    async def get_pool_ohlcv_1h(
        self, pool_address: str, ledger: ReceiptLedger, limit: int = 24
    ) -> tuple[list[list[float]], str]:
        url = f"{self.onchain_base}/networks/solana/pools/{pool_address}/ohlcv/hour?aggregate=1&limit={limit}"
        status, data = await self._get_json(url)
        ohlcv = (((data.get("data") or {}).get("attributes") or {}).get("ohlcv_list")) or []
        nums: dict[str, float | int | str] = {"candle_count": len(ohlcv)}
        if ohlcv:
            highs = [float(c[2]) for c in ohlcv]
            lows = [float(c[3]) for c in ohlcv]
            vols = [float(c[5]) for c in ohlcv]
            nums["ohlcv_24h_high"] = max(highs)
            nums["ohlcv_24h_low"] = min(lows)
            nums["ohlcv_peak_hour_vol_usd"] = max(vols)
            nums["ohlcv_total_vol_usd"] = sum(vols)
            if min(lows) > 0:
                nums["ohlcv_24h_range_pct"] = ((max(highs) - min(lows)) / min(lows)) * 100.0
        rec = ledger.add(
            source="coingecko_onchain",
            endpoint=url,
            http_status=status,
            verification_url=f"https://www.geckoterminal.com/solana/pools/{pool_address}",
            extracted_numbers=nums,
            summary=f"Retrieved {len(ohlcv)} hourly OHLCV candles for Solana pool {pool_address[:8]}...",
        )
        return ohlcv, rec.receipt_id

    async def get_pool_trades(
        self, pool_address: str, ledger: ReceiptLedger
    ) -> tuple[list[dict[str, Any]], str]:
        url = f"{self.onchain_base}/networks/solana/pools/{pool_address}/trades"
        status, data = await self._get_json(url)
        trades = data.get("data", [])
        buy_vol = 0.0
        sell_vol = 0.0
        largest_trade = 0.0
        buys = 0
        sells = 0
        for t in trades:
            a = t.get("attributes", {})
            v = _safe_float(a.get("volume_in_usd")) or 0.0
            largest_trade = max(largest_trade, v)
            if a.get("kind") == "buy":
                buy_vol += v
                buys += 1
            elif a.get("kind") == "sell":
                sell_vol += v
                sells += 1
        rec = ledger.add(
            source="coingecko_onchain",
            endpoint=url,
            http_status=status,
            verification_url=f"https://www.geckoterminal.com/solana/pools/{pool_address}",
            extracted_numbers={
                "recent_trade_count": len(trades),
                "recent_buy_count": buys,
                "recent_sell_count": sells,
                "recent_buy_vol_usd": round(buy_vol, 2),
                "recent_sell_vol_usd": round(sell_vol, 2),
                "largest_recent_trade_usd": round(largest_trade, 2),
            },
            summary=f"Analyzed {len(trades)} most recent DEX trades (buy vol ${buy_vol:,.0f} vs sell vol ${sell_vol:,.0f})",
        )
        return trades, rec.receipt_id

    async def get_tokens_multi(
        self, mints: list[str], ledger: ReceiptLedger
    ) -> tuple[dict[str, dict[str, Any]], str]:
        if not mints:
            return {}, ""
        batch = mints[:30]
        joined = ",".join(batch)
        url = f"{self.onchain_base}/networks/solana/tokens/multi/{joined}"
        status, data = await self._get_json(url)
        out: dict[str, dict[str, Any]] = {}
        nums: dict[str, float | int | str] = {"queried_mints": len(batch)}
        for item in data.get("data", []):
            attrs = item.get("attributes", {})
            addr = attrs.get("address")
            if addr:
                out[addr] = attrs
                p = _safe_float(attrs.get("price_usd"))
                if p is not None:
                    nums[f"price_{addr[:6]}"] = p
                r = _safe_float(attrs.get("total_reserve_in_usd"))
                if r is not None:
                    nums[f"reserve_{addr[:6]}"] = r
        nums["priced_mints"] = len(out)
        rec = ledger.add(
            source="coingecko_onchain",
            endpoint=url,
            http_status=status,
            verification_url="https://www.geckoterminal.com/solana/pools",
            extracted_numbers=nums,
            summary=f"Batch-priced {len(out)}/{len(batch)} Solana SPL tokens via CoinGecko Onchain API",
        )
        return out, rec.receipt_id
