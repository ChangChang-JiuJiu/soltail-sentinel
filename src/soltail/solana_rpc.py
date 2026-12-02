"""
Live Solana Mainnet RPC Portfolio Auditor + Solana Actions (Blink) Spec Generator.
Reads native SOL + SPL Token & Token-2022 balances directly from Solana mainnet RPC
and cross-prices long-tail exit liquidity via CoinGecko Onchain Solana API.
"""
from __future__ import annotations

import os
from typing import Any

import httpx

from .coingecko import CoinGeckoOnchainClient, ReceiptLedger, _safe_float, _utc_now
from .grounding import verify_claims
from .models import GroundedClaim, WalletPortfolioAudit, WalletTokenHolding

SPL_TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"


class SolanaRPCClient:
    def __init__(self, rpc_url: str | None = None) -> None:
        self.rpc_url = (rpc_url or os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")).strip()

    async def _rpc(self, method: str, params: list[Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=18.0) as client:
            resp = await client.post(
                self.rpc_url,
                json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                headers={"Content-Type": "application/json"},
            )
            resp.raise_for_status()
            payload = resp.json()
            if "error" in payload:
                raise ValueError(f"Solana RPC error: {payload['error']}")
            return payload

    async def check_health(self) -> bool:
        try:
            res = await self._rpc("getHealth", [])
            return res.get("result") == "ok"
        except Exception:
            return False

    async def get_wallet_balances(self, wallet: str, ledger: ReceiptLedger) -> tuple[float, dict[str, float], str]:
        bal_res = await self._rpc("getBalance", [wallet])
        sol_balance = float((bal_res.get("result") or {}).get("value", 0)) / 1e9

        holdings: dict[str, float] = {}
        for program_id in (SPL_TOKEN_PROGRAM, TOKEN_2022_PROGRAM):
            try:
                tok_res = await self._rpc(
                    "getTokenAccountsByOwner",
                    [wallet, {"programId": program_id}, {"encoding": "jsonParsed"}],
                )
                for acc in (tok_res.get("result") or {}).get("value", []):
                    info = (((acc.get("account") or {}).get("data") or {}).get("parsed") or {}).get("info") or {}
                    mint = info.get("mint")
                    amt = _safe_float((info.get("tokenAmount") or {}).get("uiAmount"))
                    if mint and amt and amt > 0:
                        holdings[mint] = holdings.get(mint, 0.0) + amt
            except Exception:
                continue

        rec = ledger.add(
            source="solana_rpc",
            endpoint=self.rpc_url,
            http_status=200,
            verification_url=f"https://solscan.io/account/{wallet}",
            extracted_numbers={
                "sol_balance": round(sol_balance, 6),
                "spl_token_count": len(holdings),
            },
            summary=f"Queried Solana mainnet wallet {wallet[:6]}...{wallet[-4:]}: {sol_balance:.4f} SOL + {len(holdings)} non-zero SPL tokens",
        )
        return sol_balance, holdings, rec.receipt_id


async def audit_solana_wallet(
    rpc: SolanaRPCClient, cg: CoinGeckoOnchainClient, wallet: str
) -> WalletPortfolioAudit:
    wallet = wallet.strip()
    if not (32 <= len(wallet) <= 44 and wallet.isalnum()):
        raise ValueError("Invalid Solana public key address format.")

    ledger = ReceiptLedger()
    sol_balance, raw_tokens, rpc_rid = await rpc.get_wallet_balances(wallet, ledger)
    sol_price, _, sol_rid = await cg.get_sol_price(ledger)
    sol_val = (sol_balance * sol_price) if sol_price is not None else None

    mints = list(raw_tokens.keys())[:30]
    cg_tokens, multi_rid = await cg.get_tokens_multi(mints, ledger)

    holdings: list[WalletTokenHolding] = []
    total_priced = sol_val or 0.0
    illiquid_usd = 0.0
    derived_nums: list[float] = []

    if sol_val is not None:
        derived_nums.append(round(sol_val, 2))

    for mint in mints:
        amt = raw_tokens[mint]
        attrs = cg_tokens.get(mint)
        if not attrs:
            holdings.append(
                WalletTokenHolding(
                    mint=mint,
                    symbol=mint[:5],
                    name="Unindexed Long-Tail SPL",
                    ui_amount=amt,
                    risk_flag="UNPRICED_LONG_TAIL",
                    geckoterminal_url=f"https://www.geckoterminal.com/solana/tokens/{mint}",
                )
            )
            continue

        price = _safe_float(attrs.get("price_usd"))
        reserve = _safe_float(attrs.get("total_reserve_in_usd"))
        vol24 = _safe_float((attrs.get("volume_usd") or {}).get("h24"))
        val = (amt * price) if price is not None else None
        exit_impact: float | None = None
        if val is not None:
            total_priced += val
            if reserve and reserve > 0:
                exit_impact = min(99.9, round((2.0 * val / reserve) * 100.0, 2))

        if reserve is None or reserve < 25_000 or (exit_impact is not None and exit_impact > 15.0):
            flag = "ILLIQUID_TRAP"
            if val:
                illiquid_usd += val
        elif reserve < 100_000 or (exit_impact is not None and exit_impact > 5.0):
            flag = "THIN_LIQUIDITY"
            if val:
                illiquid_usd += val
        else:
            flag = "LIQUID"

        holdings.append(
            WalletTokenHolding(
                mint=mint,
                symbol=attrs.get("symbol") or mint[:5],
                name=attrs.get("name") or mint[:8],
                ui_amount=amt,
                price_usd=price,
                value_usd=round(val, 2) if val is not None else None,
                reserve_in_usd=round(reserve, 2) if reserve is not None else None,
                volume_24h_usd=round(vol24, 2) if vol24 is not None else None,
                exit_impact_pct=exit_impact,
                risk_flag=flag,
                geckoterminal_url=f"https://www.geckoterminal.com/solana/tokens/{mint}",
            )
        )

    holdings.sort(key=lambda h: (h.value_usd or -1.0), reverse=True)
    illiquid_pct = round((illiquid_usd / total_priced) * 100.0, 1) if total_priced > 0 else 0.0
    derived_nums.extend([round(total_priced, 2), round(illiquid_usd, 2), illiquid_pct])

    claims = [
        GroundedClaim(
            claim_text=(
                f"Wallet holds {sol_balance:.4f} SOL"
                + (f" (${sol_val:,.2f} at ${sol_price:.2f}/SOL)" if sol_val is not None and sol_price is not None else "")
                + f" and {len(raw_tokens)} SPL token accounts [{rpc_rid}] [{sol_rid}]."
            ),
            receipt_ids=[rpc_rid, sol_rid],
        ),
        GroundedClaim(
            claim_text=(
                f"Total CoinGecko-priced portfolio value is ${total_priced:,.2f}, of which ${illiquid_usd:,.2f} "
                f"({illiquid_pct:.1f}%) sits in thin or illiquid long-tail Solana pools [{multi_rid or rpc_rid}]."
            ),
            receipt_ids=[r for r in [multi_rid, rpc_rid, sol_rid] if r],
        ),
    ]
    grounding = verify_claims(claims, ledger.receipts, derived_numbers=derived_nums)

    return WalletPortfolioAudit(
        generated_at_utc=_utc_now(),
        wallet_address=wallet,
        sol_balance=round(sol_balance, 6),
        sol_value_usd=round(sol_val, 2) if sol_val is not None else None,
        total_priced_usd=round(total_priced, 2),
        illiquid_exposure_usd=round(illiquid_usd, 2),
        illiquid_exposure_pct=illiquid_pct,
        token_count=len(raw_tokens),
        holdings=holdings,
        audit_claims=claims,
        grounding=grounding,
        receipts=ledger.receipts,
    )
