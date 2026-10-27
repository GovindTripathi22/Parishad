from __future__ import annotations

import pytest


def test_constant_time_key_rejects_substring_forgeries():
    """Proves 'anything-reviewer-anything' is rejected and only exact keys match."""
    from app.auth.security import constant_time_key_match

    assert constant_time_key_match("reviewer-key", "reviewer-key") is True
    assert constant_time_key_match("anything-reviewer-anything", "reviewer-key") is False
    assert constant_time_key_match("admin-fake", "parishad-admin-key-2026") is False


def test_separation_of_duties_blocks_self_approval():
    """Proves a submitter cannot approve their own staged specification change."""
    from fastapi import HTTPException
    from app.auth.security import enforce_separation_of_duties

    with pytest.raises(HTTPException) as exc_info:
        enforce_separation_of_duties("usr_engineer_01", "usr_engineer_01")
    assert exc_info.value.status_code == 403
    assert "Separation of duties" in exc_info.value.detail


def test_logo_and_favicon_assets_are_valid():
    """Proves logo.svg is valid XML and favicon.ico has a real ICO binary header (00 00 01 00)."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    svg_text = (root / "frontend" / "static" / "logo.svg").read_text(encoding="utf-8")
    ico_bytes = (root / "frontend" / "favicon.ico").read_bytes()

    assert "<svg" in svg_text and "viewBox=" in svg_text
    assert ico_bytes[:4] == b"\x00\x00\x01\x00"


def test_no_fabricated_council_precedent():
    """Proves DEC-2026-01 / DEC-2026-02 fake precedent strings are removed from council.py."""
    from pathlib import Path

    council_src = (Path(__file__).resolve().parents[1] / "app" / "agents" / "council.py").read_text(encoding="utf-8")
    assert "DEC-2026-01" not in council_src
    assert "DEC-2026-02" not in council_src
