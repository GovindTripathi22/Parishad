"""
Tests for GitHub App / PAT Integration, Webhook Signature Verification,
Automated PR Diff Analysis, and Merge Blocking Status Enforcement.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import pytest
import respx
from httpx import AsyncClient, ASGITransport, Response

from app.main import app
from app.config import get_settings
from app.database.connection import async_session_factory
from app.database.models import PendingApproval, DecisionLedgerEntry
from sqlalchemy import select


def _make_signature(body: bytes, secret: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


SAMPLE_DIFF = """diff --git a/bms.c b/bms.c
index a1b2c3d..e4f5g6h 100644
--- a/bms.c
+++ b/bms.c
@@ -10,3 +10,3 @@
-#define OVERVOLTAGE_LIMIT 54.0
+#define OVERVOLTAGE_LIMIT 60.0
"""


@pytest.mark.asyncio
async def test_webhook_signature_rejection_on_invalid_hmac():
    """Confirms invalid HMAC signature raises 401 Unauthorized."""
    settings = get_settings()
    original_secret = settings.GITHUB_WEBHOOK_SECRET
    settings.GITHUB_WEBHOOK_SECRET = "production-webhook-secret-999"

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            payload = json.dumps({"action": "opened", "number": 1}).encode("utf-8")
            res = await ac.post(
                "/api/v1/webhooks/github",
                content=payload,
                headers={
                    "Content-Type": "application/json",
                    "X-Hub-Signature-256": "sha256=badbadbadbadbadbadbadbadbadbadbadbadbadbadbadbadbadbadbadbadbadb",
                },
            )
            assert res.status_code == 401
            err_detail = res.json().get("detail") or res.json().get("error") or ""
            assert "Invalid" in err_detail
    finally:
        settings.GITHUB_WEBHOOK_SECRET = original_secret


@pytest.mark.asyncio
@respx.mock
async def test_pr_webhook_automated_conflict_and_merge_blocking():
    """
    Simulates receiving a GitHub PR webhook for a 54V -> 60V diff:
    1. Fetches PR diff from GitHub REST API
    2. Flags conflict against DOC-BMS-402
    3. Stages draft in pending_approvals
    4. Posts failure check run and failure commit status (blocking merge)
    5. Submits PR review comment requesting changes
    6. Approves staged draft and asserts PR merge is unblocked with success commit status
    """
    settings = get_settings()
    settings.GITHUB_WEBHOOK_SECRET = "test-secret-123"
    settings.GITHUB_TOKEN = "ghp_mock_token_for_tests"

    repo = "acme-corp/power-systems"
    pr_number = 777
    head_sha = "a1b2c3d4e5f67890abcdef1234567890abcdef12"

    # Mock Outbound GitHub REST calls
    diff_route = respx.get(f"https://api.github.com/repos/{repo}/pulls/{pr_number}").mock(
        return_value=Response(200, text=SAMPLE_DIFF)
    )
    status_route = respx.post(f"https://api.github.com/repos/{repo}/statuses/{head_sha}").mock(
        return_value=Response(201, json={"state": "acknowledged"})
    )
    check_run_route = respx.post(f"https://api.github.com/repos/{repo}/check-runs").mock(
        return_value=Response(201, json={"id": 9901, "status": "completed"})
    )
    review_route = respx.post(f"https://api.github.com/repos/{repo}/pulls/{pr_number}/reviews").mock(
        return_value=Response(201, json={"id": 8801})
    )

    webhook_payload = {
        "action": "opened",
        "repository": {"full_name": repo},
        "pull_request": {
            "number": pr_number,
            "title": "Bumping battery transient limit for cold-crank braking",
            "body": "PR updates firmware limit constants.",
            "head": {"sha": head_sha},
        },
    }
    payload_bytes = json.dumps(webhook_payload).encode("utf-8")
    signature = _make_signature(payload_bytes, "test-secret-123")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        res = await ac.post(
            "/api/v1/webhooks/github",
            content=payload_bytes,
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature-256": signature,
                "X-GitHub-Event": "pull_request",
            },
        )
        assert res.status_code == 200
        data = res.json()
        assert data["status"] == "processed"
        assert f"Conflict detected on PR #{pr_number}" in data["message"]

    # Verify Outbound GitHub calls were triggered
    assert diff_route.called
    assert status_route.called
    assert check_run_route.called
    assert review_route.called

    # Status call 1 was pending, status call 2 was failure (blocking merge)
    failure_status_call = status_route.calls[-1]
    status_body = json.loads(failure_status_call.request.content)
    assert status_body["state"] == "failure"
    assert "conflicts" in status_body["description"] or "BLOCKED" in status_body["description"]

    # Verify check run failure conclusion
    check_run_body = json.loads(check_run_route.calls[-1].request.content)
    assert check_run_body["conclusion"] == "failure"

    # Verify review event requested changes
    review_body = json.loads(review_route.calls[-1].request.content)
    assert review_body["event"] == "REQUEST_CHANGES"

    # Verify staged approval in SQLite
    async with async_session_factory() as session:
        stmt = select(PendingApproval).where(PendingApproval.source.like(f"%#{pr_number}%"))
        draft = (await session.execute(stmt)).scalars().first()
        assert draft is not None
        assert draft.status == "PENDING"
        assert draft.target_doc_id == "DOC-BMS-402"
        assert draft.numeric_new == 60.0

        staged_draft_id = draft.draft_id

    # Now reviewer approves the staged draft
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        appr_res = await ac.post(
            f"/api/v1/approvals/{staged_draft_id}/approve",
            json={"note": "Approved after hardware validation on dyno test bench."},
            headers={"X-API-Key": "reviewer-key"},
        )
        assert appr_res.status_code == 200
        appr_data = appr_res.json()
        assert appr_data["status"] == "APPROVED"

    # Verify commit status was updated to success (unblocking PR merge)
    latest_status_body = json.loads(status_route.calls.last.request.content)
    assert latest_status_body["state"] == "success"
    assert "Approved" in latest_status_body["description"]

    # Verify check run updated to success
    latest_check_body = json.loads(check_run_route.calls.last.request.content)
    assert latest_check_body["conclusion"] == "success"

    # Verify approval review was submitted
    latest_review_body = json.loads(review_route.calls.last.request.content)
    assert latest_review_body["event"] == "APPROVE"

    # Reset DOC-BMS-402 baseline for subsequent test isolation
    from app.database.models import OfficialDoc, DocRule
    async with async_session_factory() as s:
        d_row = (await s.execute(select(OfficialDoc).where(OfficialDoc.doc_id == "DOC-BMS-402"))).scalars().first()
        if d_row:
            d_row.version = "v2.4"
            d_row.content = "Nominal operating voltage is 48.0V. Maximum transient overvoltage threshold is strictly 54.0V to prevent MOSFET breakdown. Thermal shutdown limit is 125°C."
        rules = (await s.execute(select(DocRule).where(DocRule.doc_id == "DOC-BMS-402"))).scalars().all()
        for r in rules:
            if r.unit.lower() == "v":
                r.value = 54.0
        await s.commit()
