"""
Parishad — Ingestion Webhooks & Events
Receive webhook payloads from GitHub, Slack, Jira, and Google Drive.
Parse, persist as IngestionEvents, and run signal-vs-noise filtering.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.database.connection import get_db
from app.database.models import IngestionEvent, OfficialDoc, PendingApproval
from app.extraction.signal_filter import classify_signal
from app.extraction.fact_extractor import extract_facts
from app.rag.hybrid_search import hybrid_search, DEFAULT_DOCUMENTS
from app.agents.council import run_council
from app.privacy.pii_redactor import redact
from app.ingestion.github_connector import GitHubConnector

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ingestion"])

_github_connector = GitHubConnector()


# ── Schemas ───────────────────────────────────────────────────────────────────

class WebhookResponse(BaseModel):
    status: str = "received"
    event_id: Optional[str] = None
    source_type: str
    message: str = ""


class EventOut(BaseModel):
    id: str
    source_type: str
    source_id: Optional[str] = None
    raw_content: str
    clean_content: Optional[str] = None
    is_signal: bool = False
    signal_type: Optional[str] = None
    created_at: Optional[str] = None


class ProcessResult(BaseModel):
    event_id: str
    is_signal: bool
    signal_type: Optional[str] = None
    confidence: float = 0.0
    check_triggered: bool = False
    message: str = ""


# ── Helpers ───────────────────────────────────────────────────────────────────

async def _save_event(
    db: AsyncSession,
    source_type: str,
    source_id: Optional[str],
    raw_content: str,
    raw_payload: Optional[dict[str, Any]] = None,
) -> IngestionEvent:
    """Persist an ingestion event to the database with mandatory PII redaction."""
    redaction = redact(raw_content)
    clean = redaction.clean_text

    event = IngestionEvent(
        source_type=source_type,
        source_id=source_id,
        raw_content=raw_content,
        clean_content=clean,
        metadata=raw_payload,
        is_signal=False,
        signal_type=None,
        created_at=datetime.now(timezone.utc),
    )
    db.add(event)
    await db.commit()
    await db.refresh(event)
    return event


def _verify_github_signature(payload_body: bytes, signature: Optional[str], secret: str) -> bool:
    """Verify GitHub webhook HMAC-SHA256 signature."""
    if not signature:
        return False
    expected = "sha256=" + hmac.new(secret.encode(), payload_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


# ── Webhook Receivers ─────────────────────────────────────────────────────────

@router.post(
    "/api/v1/webhooks/github",
    response_model=WebhookResponse,
    summary="Receive GitHub webhook",
)
@router.post(
    "/api/v1/ingestion/webhook/github",
    response_model=WebhookResponse,
    summary="Receive GitHub webhook (alias)",
)
async def github_webhook(
    request: Request,
    db: AsyncSession = Depends(get_db),
    x_hub_signature_256: Optional[str] = Header(None),
    x_github_event: Optional[str] = Header(None),
):
    """
    Receive, cryptographically verify, and process a GitHub webhook event.
    Automatically fetches PR diffs, executes governance rules, stages approval
    drafts, and publishes merge-blocking Commit Statuses and Check Runs.
    """
    payload_bytes = await request.body()

    # Cryptographic signature validation via GitHubConnector
    is_valid_sig = await _github_connector.validate_webhook(payload_bytes, dict(request.headers))
    if not is_valid_sig:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid GitHub webhook HMAC-SHA256 signature",
        )

    try:
        payload = json.loads(payload_bytes)
    except json.JSONDecodeError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON body")

    event_type = x_github_event or payload.get("action", "unknown")
    repo = payload.get("repository", {}).get("full_name", "")
    installation_id = payload.get("installation", {}).get("id")

    # Handle Pull Request Governance Intake
    if "pull_request" in payload:
        pr = payload["pull_request"]
        action = payload.get("action", "")
        pr_number = pr.get("number")
        head_sha = pr.get("head", {}).get("sha", "")
        title = pr.get("title", "")
        body = pr.get("body", "")
        source_id = f"pr-{pr_number}"
        summary = f"PR #{pr_number} [{action}]: {title}. {body}"

        # Persist the raw ingestion event
        event = await _save_event(db, "github", source_id, summary, payload)

        # Process PR changes on opened, synchronize (new commits), or reopened
        if action in ("opened", "synchronize", "reopened") and repo and head_sha:
            # 1. Immediate Pending Status
            await _github_connector.set_commit_status(
                repo=repo,
                sha=head_sha,
                state="pending",
                description="Parishad: Verifying diff against official specifications...",
                installation_id=installation_id,
            )

            # 2. Fetch PR diff (falls back to title + body if diff endpoint is unreachable)
            diff_text = await _github_connector.fetch_pr_diff(repo, pr_number, installation_id=installation_id)
            verification_input = diff_text if diff_text else f"{title}\n{body}"

            # 3. Extract Facts & Domain Units
            facts = extract_facts(verification_input)

            # 4. Load Active Specifications
            stmt_docs = select(OfficialDoc).options(selectinload(OfficialDoc.rules)).where(OfficialDoc.is_active == True)
            docs_db = (await db.execute(stmt_docs)).scalars().all()
            docs_payload = [
                {
                    "doc_id": d.doc_id,
                    "title": d.title,
                    "topic": d.topic,
                    "version": d.version,
                    "content": d.content,
                    "rules": [{"label": r.label, "value": r.value, "unit": r.unit} for r in d.rules],
                }
                for d in docs_db
            ] if docs_db else DEFAULT_DOCUMENTS

            # 5. Hybrid Search for Governing Specification
            pref_unit = facts.proposed_fact.unit if facts.proposed_fact else None
            search_res = hybrid_search(verification_input, documents=docs_payload, prefer_unit=pref_unit)
            top_doc = search_res.results[0] if search_res.results else (docs_payload[0] if docs_payload else None)

            # 6. Execute Council Consensus
            council = await run_council(
                source=f"GitHub PR #{pr_number}",
                topic=top_doc.get("topic") if top_doc else "GENERAL",
                message=verification_input,
                facts=facts,
                matched_doc=top_doc,
                all_docs=docs_payload,
            )

            has_conflict = council.opinion.has_conflict if council.opinion else False

            # 7. Apply Merge-Blocking or Approval Gate
            if has_conflict and top_doc and council.opinion:
                draft_id = f"REV-{datetime.now(timezone.utc).strftime('%H%M%S')}"
                prop_val_str = str(council.opinion.proposed_value)
                official_val_str = str(council.opinion.official_value)

                # Stage Pending Approval in SQLite
                draft = PendingApproval(
                    draft_id=draft_id,
                    source=f"GitHub Pull Request (#{pr_number}) [{repo}@{head_sha}]",
                    topic=top_doc.get("topic", "GENERAL"),
                    target_doc_id=top_doc.get("doc_id", "DOC-BMS-402"),
                    parameter_label=council.opinion.parameter_label or "Specification Limit",
                    unit=facts.proposed_fact.unit if facts.proposed_fact else "",
                    old_value=official_val_str,
                    new_value=prop_val_str,
                    numeric_new=getattr(facts.proposed_fact, "value", None) if facts.proposed_fact else None,
                    reason=council.human_summary,
                    old_text=top_doc.get("content", ""),
                    proposed_text=top_doc.get("content", "").replace(official_val_str, prop_val_str),
                    target_doc_version=top_doc.get("version", "v1.0"),
                    status="PENDING",
                    council_opinion=council.opinion.model_dump() if council.opinion else None,
                    council_confidence=council.confidence,
                )
                db.add(draft)
                event.is_signal = True
                event.signal_type = "SPEC_CONFLICT"
                await db.commit()

                # Block Merge via Commit Status Failure
                await _github_connector.set_commit_status(
                    repo=repo,
                    sha=head_sha,
                    state="failure",
                    description=f"BLOCKED: {council.opinion.parameter_label} {prop_val_str} conflicts with {official_val_str}"[:140],
                    target_url="http://localhost:3000/approvals",
                    installation_id=installation_id,
                )

                # Create Failed Check Run
                await _github_connector.create_or_update_check_run(
                    repo=repo,
                    head_sha=head_sha,
                    name="Parishad Governance Gate",
                    status="completed",
                    conclusion="failure",
                    output={
                        "title": "Specification Conflict Detected",
                        "summary": council.human_summary,
                        "text": (
                            f"### 🛑 Parishad Governance Gate\n\n"
                            f"**Parameter:** {council.opinion.parameter_label}\n"
                            f"**Official Specification:** {official_val_str} ({top_doc.get('doc_id')})\n"
                            f"**Proposed Value in PR:** {prop_val_str}\n"
                            f"**Drift:** {council.opinion.delta_pct}%\n\n"
                            f"A human reviewer must sign off in Parishad Safety Gate before this PR can merge."
                        ),
                    },
                    installation_id=installation_id,
                )

                # Post PR Review Comment Requesting Changes
                await _github_connector.post_pr_review_comment(
                    repo=repo,
                    pull_number=pr_number,
                    body=(
                        f"### 🛑 Parishad Governance Gate: Merge Blocked\n\n"
                        f"**Parameter Conflict Detected:**\n> {council.human_summary}\n\n"
                        f"- **Governing Document:** `{top_doc.get('doc_id')}` ({top_doc.get('title')})\n"
                        f"- **Official Limit:** `{official_val_str}`\n"
                        f"- **Proposed Update:** `{prop_val_str}`\n\n"
                        f"Please request a review on the [Parishad Safety Gate](http://localhost:3000/approvals) to approve or revert this change."
                    ),
                    event="REQUEST_CHANGES",
                    installation_id=installation_id,
                )

                return WebhookResponse(
                    status="processed",
                    event_id=event.id,
                    source_type="github",
                    message=f"Conflict detected on PR #{pr_number}. Merge blocked; staged approval {draft_id}.",
                )

            elif facts.has_signal and not has_conflict:
                # Aligned / Verified Compliant
                event.is_signal = True
                event.signal_type = "SPEC_ALIGNED"
                await db.commit()

                await _github_connector.set_commit_status(
                    repo=repo,
                    sha=head_sha,
                    state="success",
                    description=f"Parishad: Verified compliant with {top_doc.get('doc_id') if top_doc else 'specifications'}.",
                    installation_id=installation_id,
                )
                await _github_connector.create_or_update_check_run(
                    repo=repo,
                    head_sha=head_sha,
                    name="Parishad Governance Gate",
                    status="completed",
                    conclusion="success",
                    output={
                        "title": "Verified Compliant",
                        "summary": f"All parameters verified against {top_doc.get('doc_id') if top_doc else 'specifications'}.",
                    },
                    installation_id=installation_id,
                )

                return WebhookResponse(
                    status="processed",
                    event_id=event.id,
                    source_type="github",
                    message=f"PR #{pr_number} verified compliant.",
                )
            else:
                # Neutral / No Specification Rules Altered
                await _github_connector.set_commit_status(
                    repo=repo,
                    sha=head_sha,
                    state="success",
                    description="Parishad: No official specification constraints altered.",
                    installation_id=installation_id,
                )
                await _github_connector.create_or_update_check_run(
                    repo=repo,
                    head_sha=head_sha,
                    name="Parishad Governance Gate",
                    status="completed",
                    conclusion="neutral",
                    output={
                        "title": "Neutral / Unverified",
                        "summary": "No verified numeric specifications altered in this update.",
                    },
                    installation_id=installation_id,
                )
                return WebhookResponse(
                    status="processed",
                    event_id=event.id,
                    source_type="github",
                    message=f"PR #{pr_number} processed with neutral governance verdict.",
                )

        return WebhookResponse(status="received", event_id=event.id, source_type="github", message=summary[:140])

    # Fallback for non-PR events (pushes, issues, etc.)
    source_id = str(payload.get("number") or repo)
    summary = f"[GitHub] {event_type} on {repo}"
    event = await _save_event(db, "github", source_id, summary, payload)
    return WebhookResponse(status="received", event_id=event.id, source_type="github", message=summary[:140])


@router.post(
    "/api/v1/webhooks/slack",
    summary="Receive Slack event",
)
@router.post(
    "/api/v1/ingestion/slack",
    summary="Receive Slack event (alias)",
)
@router.post(
    "/api/v1/ingestion/webhook/slack",
    summary="Receive Slack event (webhook alias)",
)
async def slack_webhook(
    request: Request,
    db: AsyncSession = Depends(get_db),
    x_slack_signature: Optional[str] = Header(None, alias="X-Slack-Signature"),
    x_slack_request_timestamp: Optional[str] = Header(None, alias="X-Slack-Request-Timestamp"),
):
    """Handle Slack Events API payloads including HMAC verification and replay guard."""
    import time
    import os

    raw_body = await request.body()
    settings = get_settings()
    slack_secret = os.getenv("SLACK_SIGNING_SECRET", getattr(settings, "SLACK_SIGNING_SECRET", "slack-secret-parishad"))

    if x_slack_signature or x_slack_request_timestamp or os.getenv("ENV", "development").lower() == "production":
        if not x_slack_request_timestamp or not x_slack_signature:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing Slack signature or timestamp headers.")
        try:
            req_ts = int(x_slack_request_timestamp)
        except ValueError:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid Slack timestamp.")

        if abs(time.time() - req_ts) > 300:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Timestamp out of allowed window (replay attack prevention).")

        sig_basestring = f"v0:{req_ts}:{raw_body.decode('utf-8', errors='ignore')}"
        computed_sig = "v0=" + hmac.new(slack_secret.encode(), sig_basestring.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(computed_sig, x_slack_signature):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid Slack webhook HMAC-SHA256 signature.")

    try:
        payload = json.loads(raw_body)
    except Exception:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON body")

    if payload.get("type") == "url_verification":
        return {"challenge": payload.get("challenge", "")}

    event_data = payload.get("event", {})
    channel = event_data.get("channel", "general")
    user = event_data.get("user", "user")
    text = event_data.get("text", "")
    source_id = f"{channel}:{event_data.get('ts', '')}"

    summary = f"[Slack] #{channel} from @{user}: {text}"
    event = await _save_event(db, "slack", source_id, summary, payload)
    return WebhookResponse(status="received", event_id=event.id, source_type="slack", message=summary[:140])


@router.post(
    "/api/v1/webhooks/jira",
    response_model=WebhookResponse,
    summary="Receive Jira webhook",
)
async def jira_webhook(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Receive and process a Jira issue update or resolution."""
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON body")

    issue = payload.get("issue", {})
    key = issue.get("key", "UNKNOWN")
    summary_text = issue.get("fields", {}).get("summary", "")
    desc = issue.get("fields", {}).get("description", "")
    event_type = payload.get("webhookEvent", "issue_updated")

    summary = f"[Jira {key}] {event_type}: {summary_text}. {desc}"
    event = await _save_event(db, "jira", key, summary, payload)
    return WebhookResponse(status="received", event_id=event.id, source_type="jira", message=summary[:140])


@router.post(
    "/api/v1/webhooks/gdrive",
    response_model=WebhookResponse,
    summary="Receive Google Drive push notification",
)
async def gdrive_webhook(
    request: Request,
    db: AsyncSession = Depends(get_db),
    x_goog_channel_id: Optional[str] = Header(None),
    x_goog_resource_state: Optional[str] = Header(None),
):
    """Receive Google Drive push notification."""
    try:
        payload_bytes = await request.body()
        payload = json.loads(payload_bytes) if payload_bytes else {}
    except Exception:
        payload = {}

    state = x_goog_resource_state or "change"
    channel = x_goog_channel_id or "gdrive_channel"
    summary = f"[Google Drive] Resource state '{state}' on channel {channel}"

    event = await _save_event(db, "gdrive", channel, summary, payload)
    return WebhookResponse(status="received", event_id=event.id, source_type="gdrive", message=summary)


@router.get(
    "/api/v1/ingestion/events",
    response_model=list[EventOut],
    summary="List recent ingestion events",
)
async def list_events(
    source_type: Optional[str] = Query(None),
    is_signal: Optional[bool] = Query(None),
    limit: int = Query(50, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    """Query recent external events captured from GitHub, Slack, Jira, or GDrive."""
    stmt = select(IngestionEvent).order_by(IngestionEvent.created_at.desc()).limit(limit)
    if source_type:
        stmt = stmt.where(IngestionEvent.source_type == source_type)
    if is_signal is not None:
        stmt = stmt.where(IngestionEvent.is_signal == is_signal)

    rows = (await db.execute(stmt)).scalars().all()
    return [
        EventOut(
            id=r.id,
            source_type=r.source_type,
            source_id=r.source_id,
            raw_content=r.raw_content,
            clean_content=r.clean_content,
            is_signal=r.is_signal,
            signal_type=r.signal_type,
            created_at=r.created_at.isoformat() if r.created_at else None,
        )
        for r in rows
    ]


@router.post(
    "/api/v1/ingestion/process/{event_id}",
    response_model=ProcessResult,
    summary="Run signal filtering on an ingestion event",
)
async def process_event(event_id: str, db: AsyncSession = Depends(get_db)):
    """
    Applies the LLM Signal-vs-Noise filter. If classified as a durable decision,
    standard operating procedure, or architectural change, automatically triggers
    the Parishad check pipeline.
    """
    stmt = select(IngestionEvent).where(IngestionEvent.id == event_id)
    event = (await db.execute(stmt)).scalars().first()
    if not event:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ingestion event not found")

    signal = await classify_signal(event.raw_content, source=event.source_type)

    event.is_signal = signal.is_signal
    event.signal_type = signal.signal_type
    event.processed_at = datetime.now(timezone.utc)

    check_triggered = False
    if signal.is_signal:
        try:
            from app.api.routes_check import CheckRequest, check_update
            req = CheckRequest(
                source=f"{event.source_type.title()} Ingestion",
                topic=signal.signal_type or "AUTO",
                message=event.raw_content,
                enforce_privacy=True,
            )
            await check_update(req, db)
            check_triggered = True
        except Exception as exc:
            logger.warning("Pipeline trigger after ingestion failed: %s", exc)

    await db.commit()

    return ProcessResult(
        event_id=event.id,
        is_signal=signal.is_signal,
        signal_type=signal.signal_type,
        confidence=signal.confidence,
        check_triggered=check_triggered,
        message="Signal verified — check pipeline executed" if check_triggered else "Processed as noise/casual chatter",
    )
