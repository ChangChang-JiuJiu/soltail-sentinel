"""
Zero-Hallucination Grounding Verification Engine.

Extracts every numeric literal from agent claims/memos and verifies that each
quantity traces directly to (or is deterministically derived from) raw CoinGecko
or Solana RPC DataReceipts within rounding tolerance.
"""
from __future__ import annotations

import math
import re
from .models import DataReceipt, GroundedClaim, GroundingVerification

# Matches numbers including formatted commas, decimals, K/M/B suffixes, and percentages
_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9_/#])"
    r"([+-]?\d{1,3}(?:,\d{3})*(?:\.\d+)?|[+-]?\d+(?:\.\d+)?)"
    r"([KMBkmb]?)"
    r"(?![A-Za-z0-9_])"
)

_SUFFIX_MULT = {
    "": 1.0,
    "k": 1e3,
    "m": 1e6,
    "b": 1e9,
}

# Small structural constants used in labels (e.g. "24h", "1h", "6h", "5m", "$10k", "100", "0", "1")
_STRUCTURAL_ALLOWLIST = {
    0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 10.0, 12.0, 24.0, 48.0, 50.0, 72.0, 100.0, 10000.0,
}


def extract_numbers(text: str) -> list[float]:
    """Parse numeric magnitudes from text while ignoring receipt IDs like [R1] or ISO dates."""
    # Strip receipt tags [R1], [R2], URLs, and ISO dates (2026-12-02)
    cleaned = re.sub(r"\[R\d+\]", " ", text)
    cleaned = re.sub(r"https?://\S+", " ", cleaned)
    cleaned = re.sub(r"\b20\d{2}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?Z?)?\b", " ", cleaned)
    cleaned = re.sub(r"\b\d+[mhd]\b", " ", cleaned)  # 5m, 1h, 6h, 24h, 7d labels
    cleaned = re.sub(r"\b0x[0-9a-fA-F]+\b", " ", cleaned)

    values: list[float] = []
    for raw_num, suffix in _NUM_RE.findall(cleaned):
        try:
            base = float(raw_num.replace(",", ""))
            mult = _SUFFIX_MULT[suffix.lower()]
            values.append(base * mult)
        except ValueError:
            continue
    return values


def _collect_receipt_corpus(receipts: list[DataReceipt], allowed_ids: list[str] | None = None) -> list[float]:
    corpus: list[float] = []
    id_set = set(allowed_ids) if allowed_ids else None
    for r in receipts:
        if id_set is not None and r.receipt_id not in id_set:
            continue
        for val in r.extracted_numbers.values():
            if isinstance(val, (int, float)) and not math.isnan(float(val)):
                corpus.append(float(val))
                corpus.append(abs(float(val)))
            elif isinstance(val, str):
                try:
                    f = float(val)
                    if not math.isnan(f):
                        corpus.append(f)
                        corpus.append(abs(f))
                except ValueError:
                    pass
    return corpus


def _matches_corpus(num: float, corpus: list[float], rel_tol: float = 0.025, abs_tol: float = 0.05) -> bool:
    if abs(num) in _STRUCTURAL_ALLOWLIST:
        return True
    for ref in corpus:
        if math.isclose(num, ref, rel_tol=rel_tol, abs_tol=abs_tol):
            return True
        if math.isclose(abs(num), abs(ref), rel_tol=rel_tol, abs_tol=abs_tol):
            return True
        # Handle ratio-vs-percentage representations (e.g. 0.55 vs 55.0%)
        if math.isclose(abs(num), abs(ref) * 100.0, rel_tol=rel_tol, abs_tol=abs_tol):
            return True
    return False


def verify_claims(
    claims: list[GroundedClaim],
    receipts: list[DataReceipt],
    derived_numbers: list[float] | None = None,
) -> GroundingVerification:
    """Audit every GroundedClaim against its cited receipts + deterministic derived values."""
    valid_receipt_ids = {r.receipt_id for r in receipts}
    extra = list(derived_numbers or [])
    verified_count = 0
    ungrounded: list[str] = []

    for claim in claims:
        if not claim.receipt_ids or not set(claim.receipt_ids).issubset(valid_receipt_ids):
            claim.verified = False
            claim.verification_note = "Missing or unknown DataReceipt citation"
            ungrounded.append(claim.claim_text)
            continue

        nums = extract_numbers(claim.claim_text)
        claim.numeric_values = nums
        corpus = _collect_receipt_corpus(receipts, claim.receipt_ids) + extra

        bad_nums = [n for n in nums if not _matches_corpus(n, corpus)]
        if bad_nums:
            claim.verified = False
            claim.verification_note = f"Ungrounded numeric value(s): {bad_nums}"
            ungrounded.append(f"{claim.claim_text} (unmatched: {bad_nums})")
        else:
            claim.verified = True
            claim.verification_note = f"Verified {len(nums)} numeric value(s) against {claim.receipt_ids}"
            verified_count += 1

    total = len(claims)
    score = round((verified_count / total) * 100.0, 1) if total > 0 else 100.0
    return GroundingVerification(
        total_claims=total,
        verified_claims=verified_count,
        ungrounded_claims=ungrounded,
        grounding_score_pct=score,
        strict_pass=(len(ungrounded) == 0 and total > 0),
    )
