# backend/app/database/ledger_integrity.py
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

GENESIS_PREV_HASH = "0" * 64
HEX64_CHARS = frozenset("0123456789abcdef")


def is_valid_hex64(digest: str) -> bool:
    return isinstance(digest, str) and len(digest) == 64 and all(c in HEX64_CHARS for c in digest)


def canonical_ledger_payload(
    *,
    sequence_number: int,
    decision_id: str,
    doc_id: str,
    doc_version: str,
    rule_id: str,
    action: str,
    old_value: Any,
    new_value: Any,
    unit: str,
    reviewer_id: str,
    previous_hash: str,
) -> str:
    payload = {
        "action": str(action).upper(),
        "decision_id": str(decision_id),
        "doc_id": str(doc_id),
        "doc_version": str(doc_version),
        "new_value": "" if new_value is None else str(new_value),
        "old_value": "" if old_value is None else str(old_value),
        "previous_hash": str(previous_hash),
        "reviewer_id": str(reviewer_id),
        "rule_id": str(rule_id),
        "sequence_number": int(sequence_number),
        "unit": str(unit or ""),
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def compute_entry_hash(entry_or_canonical_json: str | dict[str, Any]) -> str:
    if isinstance(entry_or_canonical_json, dict):
        payload = {k: v for k, v in entry_or_canonical_json.items() if k not in ("hash", "current_hash")}
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    else:
        canonical = str(entry_or_canonical_json)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def verify_hash_chain(entries: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Strictly verifies every entry in sequence order from GENESIS_PREV_HASH ('0' * 64).
    Fails closed on any prefix ('sha256:'), short legacy hash, sequence gap, or payload mismatch.
    """
    now_iso = datetime.now(timezone.utc).isoformat()
    if not entries:
        return {
            "valid": True,
            "total_entries": 0,
            "verified_entries": 0,
            "first_invalid_sequence": None,
            "expected_hash": GENESIS_PREV_HASH,
            "stored_hash": GENESIS_PREV_HASH,
            "chain_head": GENESIS_PREV_HASH,
            "verified_at": now_iso,
            "mode": "STRICT_SHA256_HEX64",
        }

    ordered = sorted(entries, key=lambda item: int(item.get("sequence_number", 0)))
    expected_prev = GENESIS_PREV_HASH
    verified_count = 0

    for idx, entry in enumerate(ordered, start=1):
        seq = int(entry.get("sequence_number") or idx)
        stored_prev = str(entry.get("previous_hash") or "")
        stored_curr = str(entry.get("current_hash") or entry.get("hash") or "")

        if seq != idx or not is_valid_hex64(stored_prev) or not is_valid_hex64(stored_curr):
            return {
                "valid": False,
                "total_entries": len(ordered),
                "verified_entries": verified_count,
                "first_invalid_sequence": seq,
                "reason": "Malformed 64-hex hash or broken sequence numbering.",
                "expected_hash": expected_prev,
                "stored_hash": stored_curr,
                "chain_head": ordered[-1].get("current_hash") if ordered else None,
                "verified_at": now_iso,
                "mode": "STRICT_SHA256_HEX64",
            }

        if stored_prev != expected_prev:
            return {
                "valid": False,
                "total_entries": len(ordered),
                "verified_entries": verified_count,
                "first_invalid_sequence": seq,
                "reason": "Previous-hash pointer mismatch.",
                "expected_hash": expected_prev,
                "stored_hash": stored_prev,
                "chain_head": ordered[-1].get("current_hash") if ordered else None,
                "verified_at": now_iso,
                "mode": "STRICT_SHA256_HEX64",
            }

        canonical_str = entry.get("canonical_payload") or canonical_ledger_payload(
            sequence_number=seq,
            decision_id=entry.get("decision_id", f"DEC-{seq:04d}"),
            doc_id=entry.get("doc_id", ""),
            doc_version=entry.get("doc_version", "v1.0"),
            rule_id=entry.get("rule_id", ""),
            action=entry.get("action", "APPROVED"),
            old_value=entry.get("old_value", ""),
            new_value=entry.get("new_value", ""),
            unit=entry.get("unit", ""),
            reviewer_id=entry.get("reviewer_id", "system"),
            previous_hash=stored_prev,
        )
        recomputed = compute_entry_hash(canonical_str)
        if recomputed != stored_curr:
            return {
                "valid": False,
                "total_entries": len(ordered),
                "verified_entries": verified_count,
                "first_invalid_sequence": seq,
                "reason": "Cryptographic payload digest mismatch (tampering detected).",
                "expected_hash": recomputed,
                "stored_hash": stored_curr,
                "chain_head": ordered[-1].get("current_hash") if ordered else None,
                "verified_at": now_iso,
                "mode": "STRICT_SHA256_HEX64",
            }

        expected_prev = stored_curr
        verified_count += 1

    return {
        "valid": True,
        "total_entries": len(ordered),
        "verified_entries": verified_count,
        "first_invalid_sequence": None,
        "expected_hash": expected_prev,
        "stored_hash": expected_prev,
        "chain_head": expected_prev,
        "verified_at": now_iso,
        "mode": "STRICT_SHA256_HEX64",
    }
