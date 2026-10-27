# Parishad Production Readiness Specification & Verification Matrix

**Document Version:** 4.0.0  
**Classification:** Core Governance & Safety Architecture  
**Status:** Authoritative  
**Target Environment:** Production High-Assurance Deployment  

---

## 1. Executive Summary & Verdict

Parishad is an authoritative specification governance and automated compliance platform designed to prevent unsanctioned drifts between engineering pull requests (or CAD/specs) and official company standards.

### Fundamental Principle
> **"AI may analyze, summarize, and recommend. AI must never directly change official specifications. Only an authenticated and authorized human approval workflow may publish a new official revision."**

Prior prototype iterations lacked strict concurrency enforcement, allowed direct mutation of source-of-truth tables without revision history, and contained permissive authentication defaults. This document establishes the production readiness baseline and operational verification gates required for enterprise production deployment.

---

## 2. Production Verification Matrix

| Category | Prototype / Demo State | Production Standard | Verified Implementation |
|---|---|---|---|
| **AuthN & AuthZ** | Substring key matching, permissive role header fallback | Constant-time key comparison, PyJWT Bearer auth, strict RBAC hierarchy, self-approval prevention | `app/auth/security.py` |
| **Document Immutability** | In-place updates to `OfficialDoc.content`, no revision history | Immutable `DocumentRevision` records, doc acting as catalog pointer, forbidden direct mutations | `app/database/models.py`, `app/api/routes_docs.py` |
| **Approval Concurrency** | Logged version mismatch warning and continued | Strict Optimistic Concurrency Control (OCC) raising `HTTP 409 Conflict` on stale version | `app/api/routes_approvals.py` |
| **Ledger Integrity** | Optional prefix `sha256:`, timestamp sorting, non-monotonic IDs | Raw 64-char lowercase SHA-256 hex, monotonic sequence number, strict genesis, canonical JSON | `app/database/models.py`, `app/api/routes_ledger.py` |
| **Unit & Fact Engine** | Fuzzy numeric extraction, cross-domain fallback risks | Strict dimensional unit converter (`V`, `mV`, `A`, `mA`, `W`, `kW`, `°C`), range parsing, unverified decoupling | `app/extraction/unit_engine.py`, `app/extraction/fact_extractor.py` |
| **Webhook Security** | Ad-hoc HMAC check without replay defense | Constant-time HMAC SHA-256 verification, 5-minute replay window, deduplication cache | `app/api/routes_ingestion.py` |
| **Trust Boundary** | Local injection checks only | Unified gateway: payload size limit (10MB/100KB), Unicode NFKC normalization, multi-cloud secret scanning, PII redaction | `app/privacy/trust_boundary.py` |
| **Fail-Closed Startup** | `DEBUG=True` default, dev secrets accepted | `DEBUG=False` default, startup validation failing closed on default secrets in production | `app/config.py`, `app/main.py` |
| **Database & Migrations** | Local SQLite `create_all` only | Multi-engine (PostgreSQL with `asyncpg` / SQLite for tests), Alembic schema migrations | `backend/alembic/`, `app/database/connection.py` |
| **CI/CD & Hardening** | No continuous integration pipeline | GitHub Actions CI (linting, contract tests, security scans), non-root Dockerfile, compose stack | `.github/workflows/ci.yml`, `Dockerfile`, `docker-compose.yml` |

---

## 3. Architecture Overview

```
                      ┌──────────────────────────────────────────────┐
                      │          External Clients & Webhooks         │
                      │       (GitHub, Slack, Jira, Engineers)       │
                      └──────────────────────┬───────────────────────┘
                                             │ HTTPS / HMAC
                                             ▼
                      ┌──────────────────────────────────────────────┐
                      │           Mandatory Trust Boundary           │
                      │  • Size Limiting (100KB text / 10MB file)    │
                      │  • Unicode NFKC Normalization                │
                      │  • Multi-cloud Secret Scanner                │
                      │  • PII Redactor                              │
                      │  • Prompt Injection Guard                    │
                      └──────────────────────┬───────────────────────┘
                                             │ Cleaned Request
                                             ▼
                      ┌──────────────────────────────────────────────┐
                      │          FastAPI Gateway & Security          │
                      │  • PyJWT Bearer Auth & Hashed API Keys       │
                      │  • RBAC (Admin, Reviewer, Engineer, Viewer)  │
                      │  • Request Correlation ID & Audit Tracing    │
                      └──────────────┬────────────────┬──────────────┘
                                     │                │
            ┌────────────────────────┴────┐     ┌─────┴────────────────────────┐
            │       Ingestion & Diff      │     │     Human Safety Gate        │
            │  • Git Unified Diff Parser  │     │  • Draft Review & Diff       │
            │  • Unit & Fact Extraction   │     │  • Separation of Duties      │
            │  • Dimensional Normalization│     │  • Optimistic Concurrency    │
            └──────────────┬──────────────┘     └─────┬────────────────────────┘
                           │                          │
                           │ Staged Findings          │ Approved Decision
                           ▼                          ▼
            ┌─────────────────────────────┐     ┌──────────────────────────────┐
            │       Council of Agents     │     │     Immutable Revisioning    │
            │  • Specialist Advisory      │     │  • DocumentRevision Append   │
            │  • Read-Only Context        │     │  • Rule Snapshots            │
            │  • Zero Decision Authority  │     │  • Monotonic Sequence Ledger │
            └─────────────────────────────┘     └──────────────────────────────┘
```

---

## 4. Operational Runbook Checklist

Before promoting any environment to production, verify:
1. `ENVIRONMENT="production"` is set in deployment environment.
2. `DEBUG=false` is strictly enforced.
3. `SECRET_KEY` is set to an external 32+ byte cryptographically random hex string.
4. `CORS_ORIGINS` is explicitly defined with production domains (no wildcard `*`).
5. `GITHUB_WEBHOOK_SECRET` matches the GitHub App or Webhook configuration.
6. Database runs on PostgreSQL 15+ using SSL connection mode.
7. Alembic migrations are executed: `alembic upgrade head`.
8. The `/readyz` endpoint responds with HTTP 200 OK.
