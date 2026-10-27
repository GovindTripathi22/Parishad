"""
Tests for Git Diff Fact Extraction, Domain Unit Inference, and False-Compliant Prevention.
"""
from __future__ import annotations

import pytest
from httpx import AsyncClient, ASGITransport

from app.main import app
from app.extraction.fact_extractor import extract_facts, extract_facts_from_diff, is_git_diff


SAMPLE_C_DIFF = """diff --git a/firmware/bms/sensor.c b/firmware/bms/sensor.c
index 9a8b7c6..1d2e3f4 100644
--- a/firmware/bms/sensor.c
+++ b/firmware/bms/sensor.c
@@ -45,4 +45,4 @@
-#define OVERVOLTAGE_LIMIT 54.0
+#define OVERVOLTAGE_LIMIT 60.0
"""

SAMPLE_CAN_DIFF = """diff --git a/drivers/radar/can_cfg.h b/drivers/radar/can_cfg.h
--- a/drivers/radar/can_cfg.h
+++ b/drivers/radar/can_cfg.h
@@ -12,3 +12,3 @@
-const float CAN_FD_DATA_SPEED = 2.0;
+const float CAN_FD_DATA_SPEED = 5.0;
"""

SAMPLE_UNMAPPED_DIFF = """diff --git a/ui/theme.css b/ui/theme.css
--- a/ui/theme.css
+++ b/ui/theme.css
@@ -1,3 +1,3 @@
-.button { padding: 12px; }
+.button { padding: 24px; }
"""


def test_is_git_diff_detection():
    assert is_git_diff(SAMPLE_C_DIFF) is True
    assert is_git_diff(SAMPLE_CAN_DIFF) is True
    assert is_git_diff("Plain english note: raise voltage to 60V") is False


def test_diff_extraction_with_domain_units():
    result = extract_facts_from_diff(SAMPLE_C_DIFF)
    assert result.has_signal is True
    assert result.change_detected is True
    assert result.old_fact is not None
    assert result.new_fact is not None
    assert result.old_fact.value == 54.0
    assert result.new_fact.value == 60.0
    assert result.new_fact.unit == "V"


@pytest.mark.asyncio
async def test_diff_conflict_detection_via_check_api():
    """Unified git diff with 54V -> 60V must trigger a conflict against DOC-BMS-402."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        res = await ac.post("/api/v1/check", json={
            "diff_text": SAMPLE_C_DIFF,
            "source": "GitHub Pull Request (#418)",
        })
        assert res.status_code == 200
        data = res.json()
        assert data["verdict"] == "conflict"
        assert "54" in str(data["official_value"])
        assert "60" in str(data["proposed_value"])
        assert data["rule_id"] == "DOC-BMS-402"


@pytest.mark.asyncio
async def test_unmapped_parameter_never_falsely_compliant():
    """Unmapped parameter must return unverified rather than false-aligned 'Verified Compliant'."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        # A change that cannot be verified against any official specification
        res = await ac.post("/api/v1/check", json={
            "message": "Adjust internal oscillator jitter tolerance to 15.0 ppm",
            "source": "Firmware Commit",
        })
        assert res.status_code == 200
        data = res.json()
        assert data["verdict"] != "aligned"
        assert data["verdict"] in ("unverified", "low_signal")
