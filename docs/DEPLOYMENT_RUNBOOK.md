# Parishad Production Deployment & Operational Runbook

**Environment:** Docker / Kubernetes / Cloud VM  
**Target Release:** v4.0.0  

---

## 1. Prerequisites & Environment Variables

All variables marked `REQUIRED` must be configured in production. The service will **fail startup immediately** if any required secret is missing or set to a known development default.

| Variable | Required | Default / Example | Purpose |
|---|---|---|---|
| `ENVIRONMENT` | Yes | `production` | Enables strict security & disables debug routes |
| `DEBUG` | No | `False` | Disables verbose exception tracebacks and overrides |
| `SECRET_KEY` | **Yes** | *Cryptographic 64-char hex* | Session signing and internal HMAC |
| `DATABASE_URL` | **Yes** | `postgresql+asyncpg://usr:pwd@pg:5432/parishad` | Primary persistent datastore |
| `CORS_ORIGINS` | **Yes** | `https://parishad.internal,https://admin.parishad.internal` | Whitelisted browser origins |
| `ADMIN_API_KEY` | **Yes** | *Cryptographic 32-char key* | Administrative service credentials |
| `REVIEWER_API_KEY`| **Yes** | *Cryptographic 32-char key* | Gate reviewer credentials |
| `ENGINEER_API_KEY`| **Yes** | *Cryptographic 32-char key* | CI and ingestion credentials |
| `GITHUB_WEBHOOK_SECRET` | Yes | *Shared secret with GitHub* | HMAC payload authentication |
| `GITHUB_TOKEN` | Optional | `ghp_...` | GitHub API access for commit statuses |

---

## 2. Docker Deployment

### 2.1 Multi-Stage Dockerfile Verification
The container runs as an unprivileged user (`appuser`, UID 10001) with root privileges dropped.

```bash
# Build the production image
docker build -t parishad:latest -f Dockerfile .

# Launch using docker-compose
docker compose up -d
```

### 2.2 Health & Readiness Probes
Configure Kubernetes or Docker swarm health probes:
- **Liveness Probe:** `GET /healthz` (Interval: 15s, Timeout: 3s). Confirms FastAPI worker is responsive.
- **Readiness Probe:** `GET /readyz` (Interval: 10s, Timeout: 5s). Confirms active PostgreSQL connection and schema migration status.

---

## 3. Database Migration Runbook (Alembic)

1. **Before Application Boot:** Run schema migrations:
   ```bash
   alembic upgrade head
   ```
2. **Rollback Scenario:** If a migration fails:
   ```bash
   alembic downgrade -1
   ```
3. **Zero-Downtime Rule:** All migrations must be backwards-compatible (expand before contract).

---

## 4. Incident Response & Ledger Integrity Auditing

If an unauthorized drift or database anomaly is suspected:

1. **Trigger Ledger Verification:**
   ```bash
   curl -s -H "X-API-Key: $ADMIN_API_KEY" https://parishad.internal/api/v1/ledger/verify | jq .
   ```
2. **Evaluate Output:**
   - If `is_valid: true` and `chain_intact: true`: All approved decisions are cryptographically uncorrupted.
   - If `is_valid: false`: Review `errors` field for exact broken block and sequence number. Quarantine the database immediately.
