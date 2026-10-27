# Parishad Security Architecture & Cryptographic Review

**Classification:** High-Assurance Technical Specification  
**Scope:** Authentication, Authorization, Ledger Cryptography, Trust Boundary, and Ingestion Security  

---

## 1. Threat Profile & Core Defenses

Parishad serves as an authoritative governance checkpoint. If compromised, an adversary could modify safety limits (e.g., maximum battery voltage from 54V to 62V), causing catastrophic physical hardware failure, fire, or regulatory breach.

### 1.1 Strict Authentication (AuthN)
- **Token Verification:** PyJWT with HMAC-SHA256 or RS256 for OIDC enterprise integrations.
- **API Key Handling:** API keys are hashed and evaluated using `secrets.compare_digest` to prevent timing attacks.
- **Fail-Closed Default:** In production mode (`DEBUG=False`), missing credentials return `HTTP 401 Unauthorized`. Development role header overrides (`X-User-Role`) are completely ignored unless running in explicit local debug mode with non-production secrets.

### 1.2 Role-Based Access Control (RBAC) & Separation of Duties
Parishad implements 4 strict roles:
1. `VIEWER`: Read-only access to documents, ledger audit trail, and health metrics.
2. `ENGINEER`: Ability to test checks against current specifications, submit PR diffs for ingestion, and query the Company Brain.
3. `REVIEWER`: Human-in-the-loop sign-off authority. Authorized to approve or decline staged drafts.
4. `ADMIN`: System configuration, user provisioning, and catalog management.

#### Mandatory Separation of Duties:
- **Self-Approval Prevention:** The submitter of a change draft (`submitted_by`) can never be the approver (`approved_by`). Attempts to self-approve return `HTTP 403 Forbidden`.
- **Two-Person Integrity:** Specification updates require at least one authorized reviewer distinct from the code author.

---

## 2. Cryptographic Decision Ledger

The Parishad Decision Ledger provides tamper-evident auditability for every approved or declined specification modification.

### 2.1 Ledger Block Specification
Each ledger block consists of:
- `sequence_num`: Monotonically increasing unsigned 64-bit integer ($1, 2, 3, \dots$).
- `timestamp`: UTC ISO-8601 timestamp at inscription time.
- `prev_hash`: Strict 64-character lowercase SHA-256 hex digest of the previous block.
- `genesis_hash`: For sequence 1, `prev_hash` is strictly set to 64 ASCII zeroes (`0000000000000000000000000000000000000000000000000000000000000000`).
- `canonical_payload`: Deterministic JSON serialization with sorted keys and compact separators: `json.dumps(payload, sort_keys=True, separators=(',', ':'))`.
- `hash`: Lowercase 64-character hex digest of `SHA-256(canonical_payload + prev_hash)`.

### 2.2 Independent Verification Algorithm
```python
def verify_chain(entries: list[DecisionLedgerEntry]) -> bool:
    prev_hash = "0" * 64
    for idx, entry in enumerate(entries, start=1):
        if entry.sequence_num != idx:
            return False  # Sequence discontinuity
        if entry.prev_hash != prev_hash:
            return False  # Broken cryptographic link
        computed = hashlib.sha256((entry.canonical_payload + prev_hash).encode('utf-8')).hexdigest()
        if entry.hash.lower().replace("sha256:", "") != computed:
            return False  # Payload tampering detected
        prev_hash = entry.hash.lower().replace("sha256:", "")
    return True
```

---

## 3. Mandatory Trust Boundary (Security Gateway)

All inbound external payloads (HTTP request bodies, webhook events, file uploads, brain queries) pass through the Trust Boundary Service before reaching downstream parsers or LLMs.

1. **Payload Size Guard:**
   - Maximum text input size: 100 KB.
   - Maximum file upload size: 10 MB.
2. **Unicode Normalization:**
   - Normalization Form KC (NFKC) applied to all text.
   - Null bytes (`\x00`) and bidirectional override characters (`\u202E`, etc.) stripped.
3. **Secret & Credential Scanner:**
   - Scans for AWS access keys, GitHub personal access tokens, private keys (`-----BEGIN PRIVATE KEY-----`), Slack tokens, and high-entropy API secrets.
   - Replaces matches with `[REDACTED_SECRET]` before storage or inference.
4. **PII Redactor:**
   - Regex patterns redact Emails, Phone Numbers, Social Security Numbers, and Credit Card Numbers with deterministic placeholders.
5. **Prompt Injection & Adversarial Defense:**
   - Heuristic and regex analysis blocking delimiter attacks, system prompt leaks, roleplay jailbreaks (e.g., DAN), and eval/exec instruction overrides.

---

## 4. Webhook Ingestion & Anti-Replay Security

Parishad ingests external events from GitHub, Slack, Jira, and Google Drive.

1. **HMAC Signature Verification:**
   - GitHub: Verifies `X-Hub-Signature-256` against `HMAC-SHA256(secret, payload_bytes)` using constant-time comparison (`secrets.compare_digest`).
   - Rejects unsigned or improperly signed requests with `HTTP 401 Unauthorized`.
2. **Replay Protection & Idempotency:**
   - Every webhook delivery includes an external GUID (e.g., `X-GitHub-Delivery`).
   - Deliveries are logged in `ingestion_events` with indexed `source_id`.
   - Deliveries with timestamps older than 300 seconds (5 minutes) or duplicate IDs are immediately rejected.
