from __future__ import annotations

import asyncio
from fastapi.testclient import TestClient

from soltail.app import app
from soltail.grounding import extract_numbers, verify_claims
from soltail.models import DataReceipt, GroundedClaim


def test_grounding_verifier_passes_valid_receipt_numbers():
    receipts = [
        DataReceipt(
            receipt_id="R1",
            source="coingecko_onchain",
            endpoint="https://api.geckoterminal.com/api/v2/networks/solana/tokens/TEST",
            fetched_at_utc="2026-12-02T06:00:00Z",
            http_status=200,
            extracted_numbers={
                "price_usd": 0.0155,
                "total_reserve_in_usd": 608865.87,
                "volume_24h_usd": 10577692.59,
                "price_change_h24_pct": 115.1,
            },
        )
    ]
    claims = [
        GroundedClaim(
            claim_text="TEST trades at $0.015500 with $608.87K reserve and $10.58M 24h volume (+115.10%) [R1].",
            receipt_ids=["R1"],
        )
    ]
    res = verify_claims(claims, receipts)
    assert res.strict_pass is True
    assert res.grounding_score_pct == 100.0
    assert res.ungrounded_claims == []


def test_grounding_verifier_catches_hallucinated_number():
    receipts = [
        DataReceipt(
            receipt_id="R1",
            source="coingecko_onchain",
            endpoint="https://api.geckoterminal.com/api/v2/networks/solana/tokens/TEST",
            fetched_at_utc="2026-12-02T06:00:00Z",
            http_status=200,
            extracted_numbers={"price_usd": 0.0155, "total_reserve_in_usd": 608865.87},
        )
    ]
    # Hallucinated $99.5M TVL never appeared in receipt R1!
    claims = [
        GroundedClaim(
            claim_text="TEST trades at $0.015500 with $99.50M hidden liquidity [R1].",
            receipt_ids=["R1"],
        )
    ]
    res = verify_claims(claims, receipts)
    assert res.strict_pass is False
    assert res.verified_claims == 0
    assert len(res.ungrounded_claims) == 1


def test_extract_numbers_ignores_dates_and_receipt_tags():
    nums = extract_numbers("On 2026-12-02 06:00 UTC, 24h volume hit $1.25M (+42.5%) [R1] [R2].")
    assert 1_250_000.0 in nums
    assert 42.5 in nums
    assert 2026.0 not in nums


def test_live_endpoints_and_solana_actions():
    client = TestClient(app)

    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"

    r_actions = client.get("/actions.json")
    assert r_actions.status_code == 200
    assert "rules" in r_actions.json()

    r_mcp = client.get("/api/mcp/status")
    assert r_mcp.status_code == 200
    assert r_mcp.json()["connected"] is True

    # Live BONK due-diligence end-to-end test against real CoinGecko Solana Onchain API
    r_dd = client.get("/api/dd/DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263")
    assert r_dd.status_code == 200
    dd = r_dd.json()
    assert dd["symbol"].upper() == "BONK"
    assert dd["grounding"]["strict_pass"] is True
    assert dd["grounding"]["grounding_score_pct"] == 100.0
    assert len(dd["receipts"]) >= 3

    # Live Solana Blink Action card
    r_blink = client.get("/api/actions/token/DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263")
    assert r_blink.status_code == 200
    blink = r_blink.json()
    assert blink["type"] == "action"
    assert "SolTail Audit" in blink["title"]

    # Live Grounded AI Chat (multi-token comparison BONK vs JUP)
    r_chat = client.post("/api/chat", json={"message": "Compare BONK vs JUP risk and liquidity"})
    assert r_chat.status_code == 200
    chat = r_chat.json()
    assert chat["intent"] == "compare_tokens"
    assert chat["grounding"]["strict_pass"] is True
    assert chat["grounding"]["grounding_score_pct"] == 100.0
    assert len(chat["receipts"]) >= 2
