"""
Parishad Ingestion — GitHub Connector.

Handles GitHub webhook signature verification, event parsing for pull
requests, pushes, issues, and issue comments, plus REST API polling.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import time
from pathlib import Path
from typing import Any, Optional

import httpx
import jwt

from app.config import get_settings
from app.ingestion.base_connector import BaseConnector, EventType, IngestionPayload

logger = logging.getLogger(__name__)

_GITHUB_API = "https://api.github.com"


class GitHubConnector(BaseConnector):
    """Connector for GitHub webhooks and the GitHub REST API (GitHub App + PAT)."""

    def __init__(self) -> None:
        settings = get_settings()
        self._webhook_secret: str = settings.GITHUB_WEBHOOK_SECRET
        self._token: str = settings.GITHUB_TOKEN
        self._app_id: str = getattr(settings, "GITHUB_APP_ID", "")
        self._app_private_key_path: str = getattr(settings, "GITHUB_APP_PRIVATE_KEY_PATH", "")
        self._app_private_key: str = getattr(settings, "GITHUB_APP_PRIVATE_KEY", "")
        self._app_installation_id: str = getattr(settings, "GITHUB_APP_INSTALLATION_ID", "")
        self._cached_inst_token: Optional[str] = None
        self._cached_inst_token_expires_at: float = 0.0

    # ── Authentication & Token Resolution ─────────────────────

    def _generate_app_jwt(self) -> str | None:
        """Generate RS256 JWT for GitHub App authentication."""
        settings = get_settings()
        app_id = self._app_id or getattr(settings, "GITHUB_APP_ID", "")
        if not app_id:
            return None

        private_key = self._app_private_key or getattr(settings, "GITHUB_APP_PRIVATE_KEY", "")
        key_path_str = self._app_private_key_path or getattr(settings, "GITHUB_APP_PRIVATE_KEY_PATH", "")
        if not private_key and key_path_str:
            key_path = Path(key_path_str)
            if key_path.exists():
                private_key = key_path.read_text(encoding="utf-8")

        if not private_key:
            return None

        now = int(time.time())
        payload = {
            "iat": now - 60,
            "exp": now + 540,  # 9 minutes
            "iss": str(app_id),
        }
        try:
            return jwt.encode(payload, private_key, algorithm="RS256")
        except Exception as exc:
            logger.error("Failed to generate GitHub App JWT: %s", exc)
            return None

    async def get_installation_token(self, installation_id: str | int | None = None) -> str | None:
        """Exchange GitHub App JWT for an installation access token."""
        settings = get_settings()
        inst_id = installation_id or self._app_installation_id or getattr(settings, "GITHUB_APP_INSTALLATION_ID", "")
        if not inst_id:
            return None

        now = time.time()
        if self._cached_inst_token and (self._cached_inst_token_expires_at - now) > 60:
            return self._cached_inst_token

        jwt_token = self._generate_app_jwt()
        if not jwt_token:
            return None

        url = f"{_GITHUB_API}/app/installations/{inst_id}/access_tokens"
        headers = {
            "Authorization": f"Bearer {jwt_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(url, headers=headers)
                if resp.status_code in (200, 201):
                    data = resp.json()
                    self._cached_inst_token = data.get("token")
                    self._cached_inst_token_expires_at = now + 3000
                    return self._cached_inst_token
                logger.error("Failed to exchange installation token: %s %s", resp.status_code, resp.text)
        except Exception as exc:
            logger.error("Error connecting to GitHub App token service: %s", exc)
        return None

    async def get_effective_token(self, installation_id: str | int | None = None) -> str | None:
        """Return GitHub App installation token if configured, otherwise GITHUB_TOKEN."""
        app_token = await self.get_installation_token(installation_id)
        if app_token:
            return app_token
        settings = get_settings()
        return getattr(settings, "GITHUB_TOKEN", None) or self._token or None

    # ── Webhook Validation ────────────────────────────────────

    async def validate_webhook(
        self,
        request_body: bytes,
        headers: dict[str, str],
    ) -> bool:
        """Validate the GitHub webhook HMAC-SHA256 signature."""
        settings = get_settings()
        secret = getattr(settings, "GITHUB_WEBHOOK_SECRET", None) or self._webhook_secret
        if not secret:
            if settings.DEBUG:
                logger.warning("GITHUB_WEBHOOK_SECRET not configured. Allowing in DEBUG mode.")
                return True
            logger.error("GITHUB_WEBHOOK_SECRET missing in production. Webhook rejected.")
            return False

        lower_headers = {k.lower(): v for k, v in headers.items()}
        signature_header = lower_headers.get("x-hub-signature-256", "")
        if not signature_header.startswith("sha256="):
            logger.warning("Missing or malformed X-Hub-Signature-256 header.")
            return False

        expected = hmac.new(
            secret.encode("utf-8"),
            request_body,
            hashlib.sha256,
        ).hexdigest()

        received = signature_header.removeprefix("sha256=")
        valid = hmac.compare_digest(expected, received)
        if not valid:
            logger.warning("GitHub webhook signature mismatch.")
        return valid

    # ── Event Parsing ─────────────────────────────────────────

    async def parse_event(self, payload: dict[str, Any]) -> IngestionPayload:
        """Parse a GitHub webhook payload into an ``IngestionPayload``.

        Supported event types
        (determined by the ``action`` field + payload shape):
        - ``pull_request`` — merged / opened / closed
        - ``push``
        - ``issues`` — opened / closed
        - ``issue_comment`` — created
        """
        # Determine which GitHub event category we're dealing with.
        if "pull_request" in payload:
            return self._parse_pull_request(payload)
        if "commits" in payload and "ref" in payload:
            return self._parse_push(payload)
        if "issue" in payload and "comment" in payload:
            return self._parse_issue_comment(payload)
        if "issue" in payload:
            return self._parse_issue(payload)

        # Fall-through for unknown shapes.
        logger.info("Unknown GitHub event shape — storing raw payload.")
        return IngestionPayload(
            source_type="github",
            source_id="unknown",
            raw_content=str(payload)[:4000],
            event_type=EventType.UNKNOWN,
            metadata={"raw_keys": list(payload.keys())},
            content_hash=self._compute_content_hash(str(payload)),
        )

    # ── PR ────────────────────────────────────────────────────

    def _parse_pull_request(self, payload: dict[str, Any]) -> IngestionPayload:
        action = payload.get("action", "")
        pr = payload["pull_request"]
        number = pr.get("number", "?")
        title = pr.get("title", "")
        body = (pr.get("body") or "")[:2000]
        author = pr.get("user", {}).get("login", "unknown")
        merged = pr.get("merged", False)
        merge_commit = pr.get("merge_commit_sha", "")[:8]
        changed_files = pr.get("changed_files", 0)

        # Collect changed file names from the payload if available.
        files_list: list[str] = []
        if "files" in payload:
            files_list = [f.get("filename", "") for f in payload.get("files", [])]

        if action == "closed" and merged:
            event_type = EventType.PR_MERGED
            summary = (
                f"PR #{number} merged by @{author}: {title}. "
                f"Changed files ({changed_files}): {files_list or 'see API'}. "
                f"Merge commit: {merge_commit}. "
                f"Description: {body}"
            )
        elif action == "opened":
            event_type = EventType.PR_OPENED
            summary = (
                f"PR #{number} opened by @{author}: {title}. "
                f"Description: {body}"
            )
        elif action == "closed":
            event_type = EventType.PR_CLOSED
            summary = f"PR #{number} closed (not merged) by @{author}: {title}."
        else:
            event_type = EventType.UNKNOWN
            summary = f"PR #{number} action={action} by @{author}: {title}."

        return IngestionPayload(
            source_type="github",
            source_id=f"pr-{number}",
            raw_content=summary,
            event_type=event_type,
            metadata={
                "pr_number": number,
                "author": author,
                "action": action,
                "merged": merged,
                "changed_files": changed_files,
                "files": files_list,
                "merge_commit": merge_commit,
                "title": title,
                "body_preview": body[:500],
            },
            content_hash=self._compute_content_hash(summary),
        )

    # ── Push ──────────────────────────────────────────────────

    def _parse_push(self, payload: dict[str, Any]) -> IngestionPayload:
        ref = payload.get("ref", "")
        pusher = payload.get("pusher", {}).get("name", "unknown")
        commits = payload.get("commits", [])
        commit_msgs = [c.get("message", "")[:200] for c in commits[:10]]
        head_sha = payload.get("after", "")[:8]

        summary = (
            f"Push to {ref} by @{pusher} ({len(commits)} commits). "
            f"Head: {head_sha}. Messages: {commit_msgs}"
        )

        return IngestionPayload(
            source_type="github",
            source_id=f"push-{head_sha}",
            raw_content=summary,
            event_type=EventType.PUSH,
            metadata={
                "ref": ref,
                "pusher": pusher,
                "commit_count": len(commits),
                "head_sha": head_sha,
                "commit_messages": commit_msgs,
            },
            content_hash=self._compute_content_hash(summary),
        )

    # ── Issues ────────────────────────────────────────────────

    def _parse_issue(self, payload: dict[str, Any]) -> IngestionPayload:
        action = payload.get("action", "")
        issue = payload["issue"]
        number = issue.get("number", "?")
        title = issue.get("title", "")
        body = (issue.get("body") or "")[:2000]
        author = issue.get("user", {}).get("login", "unknown")
        labels = [l.get("name", "") for l in issue.get("labels", [])]

        event_type = (
            EventType.ISSUE_OPENED if action == "opened"
            else EventType.ISSUE_CLOSED if action == "closed"
            else EventType.UNKNOWN
        )

        summary = (
            f"Issue #{number} {action} by @{author}: {title}. "
            f"Labels: {labels}. Body: {body}"
        )

        return IngestionPayload(
            source_type="github",
            source_id=f"issue-{number}",
            raw_content=summary,
            event_type=event_type,
            metadata={
                "issue_number": number,
                "author": author,
                "action": action,
                "title": title,
                "labels": labels,
            },
            content_hash=self._compute_content_hash(summary),
        )

    # ── Issue Comment ─────────────────────────────────────────

    def _parse_issue_comment(self, payload: dict[str, Any]) -> IngestionPayload:
        comment = payload["comment"]
        issue = payload["issue"]
        author = comment.get("user", {}).get("login", "unknown")
        body = (comment.get("body") or "")[:2000]
        issue_number = issue.get("number", "?")
        comment_id = comment.get("id", "?")

        summary = (
            f"Comment by @{author} on issue #{issue_number}: {body}"
        )

        return IngestionPayload(
            source_type="github",
            source_id=f"comment-{comment_id}",
            raw_content=summary,
            event_type=EventType.COMMENT,
            metadata={
                "issue_number": issue_number,
                "comment_id": comment_id,
                "author": author,
            },
            content_hash=self._compute_content_hash(summary),
        )

    # ── Polling / API Fetch ───────────────────────────────────

    async def fetch_content(self, source_id: str) -> str | None:
        """Fetch PR details from the GitHub REST API by PR number.

        ``source_id`` should be a raw PR number (e.g. ``"123"``).
        The method extracts the repo from the PR URL if available,
        otherwise expects ``OWNER/REPO`` to be derivable from the
        token's default context.

        Returns a summary string or ``None`` on failure.
        """
        if not self._token:
            logger.warning("GITHUB_TOKEN not configured — cannot fetch content.")
            return None

        pr_number = source_id.replace("pr-", "")

        async with httpx.AsyncClient(timeout=30.0) as client:
            # Search for the PR across all repos accessible to the token.
            search_url = f"{_GITHUB_API}/search/issues"
            params = {"q": f"is:pr {pr_number}", "per_page": 1}
            headers = self._auth_headers()

            resp = await client.get(search_url, headers=headers, params=params)
            self._check_rate_limit(resp)

            if resp.status_code != 200:
                logger.error("GitHub search failed: %s %s", resp.status_code, resp.text[:300])
                return None

            items = resp.json().get("items", [])
            if not items:
                logger.info("No PR found for source_id=%s", source_id)
                return None

            pr_url = items[0].get("pull_request", {}).get("url")
            if not pr_url:
                return items[0].get("title")

            pr_resp = await client.get(pr_url, headers=headers)
            self._check_rate_limit(pr_resp)
            if pr_resp.status_code != 200:
                return None

            pr = pr_resp.json()
            title = pr.get("title", "")
            body = (pr.get("body") or "")[:2000]
            author = pr.get("user", {}).get("login", "unknown")
            merged = pr.get("merged", False)
            state = "merged" if merged else pr.get("state", "unknown")
            changed = pr.get("changed_files", 0)

            return (
                f"PR #{pr_number} ({state}) by @{author}: {title}. "
                f"Changed files: {changed}. Description: {body}"
            )

    # ── Outbound GitHub Actions & Governance Gate ─────────────

    async def fetch_pr_diff(
        self,
        repo: str,
        pull_number: int | str,
        installation_id: str | int | None = None,
    ) -> str | None:
        """Fetch the unified git diff for a GitHub Pull Request."""
        token = await self.get_effective_token(installation_id)
        if not token:
            logger.warning("No GitHub token configured to fetch PR diff.")
            return None

        clean_repo = repo.strip("/")
        url = f"{_GITHUB_API}/repos/{clean_repo}/pulls/{pull_number}"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github.v3.diff",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.get(url, headers=headers)
                self._check_rate_limit(resp)
                if resp.status_code == 200:
                    return resp.text
                logger.error("Failed to fetch PR diff for %s#%s: %s %s", repo, pull_number, resp.status_code, resp.text[:200])
        except Exception as exc:
            logger.error("Network error fetching PR diff: %s", exc)
        return None

    async def create_or_update_check_run(
        self,
        repo: str,
        head_sha: str,
        name: str = "Parishad Governance Gate",
        status: str = "completed",
        conclusion: str = "neutral",
        output: dict[str, Any] | None = None,
        check_run_id: int | None = None,
        installation_id: str | int | None = None,
    ) -> dict[str, Any] | None:
        """
        Create or update a GitHub Check Run.
        Conclusions: 'success', 'failure', 'neutral', 'action_required'.
        """
        token = await self.get_effective_token(installation_id)
        if not token:
            logger.warning("No GitHub token configured for Check Run.")
            return None

        clean_repo = repo.strip("/")
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        payload: dict[str, Any] = {
            "name": name,
            "status": status,
        }
        if status == "completed":
            payload["conclusion"] = conclusion
        if output:
            payload["output"] = output

        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                if check_run_id:
                    url = f"{_GITHUB_API}/repos/{clean_repo}/check-runs/{check_run_id}"
                    resp = await client.patch(url, json=payload, headers=headers)
                else:
                    url = f"{_GITHUB_API}/repos/{clean_repo}/check-runs"
                    payload["head_sha"] = head_sha
                    resp = await client.post(url, json=payload, headers=headers)

                self._check_rate_limit(resp)
                if resp.status_code in (200, 201):
                    return resp.json()
                logger.error("GitHub Check Run failed (%s): %s %s", url, resp.status_code, resp.text[:300])
        except Exception as exc:
            logger.error("Exception during GitHub Check Run: %s", exc)
        return None

    async def set_commit_status(
        self,
        repo: str,
        sha: str,
        state: str,
        description: str,
        context: str = "parishad/governance-gate",
        target_url: str = "",
        installation_id: str | int | None = None,
    ) -> dict[str, Any] | None:
        """
        Set GitHub commit status (state: 'success' | 'failure' | 'pending' | 'error').
        Directly enforces GitHub Required Status Checks and Branch Protection merge blocking.
        """
        token = await self.get_effective_token(installation_id)
        if not token:
            logger.warning("No GitHub token configured for Commit Status.")
            return None

        clean_repo = repo.strip("/")
        url = f"{_GITHUB_API}/repos/{clean_repo}/statuses/{sha}"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        payload = {
            "state": state,
            "description": description[:140],
            "context": context,
            "target_url": target_url or "",
        }
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(url, json=payload, headers=headers)
                self._check_rate_limit(resp)
                if resp.status_code in (200, 201):
                    return resp.json()
                logger.error("GitHub set commit status failed: %s %s", resp.status_code, resp.text[:300])
        except Exception as exc:
            logger.error("Exception setting GitHub commit status: %s", exc)
        return None

    async def post_pr_review_comment(
        self,
        repo: str,
        pull_number: int | str,
        body: str,
        event: str = "COMMENT",
        installation_id: str | int | None = None,
    ) -> dict[str, Any] | None:
        """Post a PR review comment or request changes (event: 'COMMENT' | 'REQUEST_CHANGES' | 'APPROVE')."""
        token = await self.get_effective_token(installation_id)
        if not token:
            logger.warning("No GitHub token configured for PR review comment.")
            return None

        clean_repo = repo.strip("/")
        url = f"{_GITHUB_API}/repos/{clean_repo}/pulls/{pull_number}/reviews"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        payload = {
            "body": body,
            "event": event,
        }
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(url, json=payload, headers=headers)
                self._check_rate_limit(resp)
                if resp.status_code in (200, 201):
                    return resp.json()
                logger.warning("GitHub PR review endpoint returned %s; attempting issue comment fallback...", resp.status_code)
                # Fallback to issue comment if review submission is rejected (e.g. 422 on self-review)
                issue_url = f"{_GITHUB_API}/repos/{clean_repo}/issues/{pull_number}/comments"
                issue_resp = await client.post(issue_url, json={"body": body}, headers=headers)
                if issue_resp.status_code in (200, 201):
                    return issue_resp.json()
                logger.error("GitHub PR issue comment fallback failed: %s %s", issue_resp.status_code, issue_resp.text[:300])
        except Exception as exc:
            logger.error("Exception submitting GitHub PR review: %s", exc)
        return None

    # ── Internal Helpers ──────────────────────────────────────

    def _auth_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    @staticmethod
    def _check_rate_limit(response: httpx.Response) -> None:
        """Log a warning when the GitHub API rate limit is nearly exhausted."""
        remaining = response.headers.get("x-ratelimit-remaining")
        if remaining is not None:
            remaining_int = int(remaining)
            if remaining_int <= 10:
                reset = response.headers.get("x-ratelimit-reset", "?")
                logger.warning(
                    "GitHub API rate limit nearly exhausted: %d remaining. "
                    "Resets at epoch %s.",
                    remaining_int,
                    reset,
                )
