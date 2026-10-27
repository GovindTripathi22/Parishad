# Parishad OpenAPI & API Contract Specification

**API Version:** v1  
**Prefix:** `/api/v1`  
**Security:** Bearer JWT or `X-API-Key`  

---

## 1. Specification Checking & Drift Detection

### `POST /api/v1/check`
Analyzes code diffs or proposed engineering updates against current official specifications.

#### Request Body
```json
{
  "message": "diff --git a/bms.c b/bms.c\n+ #define OVERVOLTAGE_LIMIT 60.0V",
  "topic": "BMS-48V",
  "source": "GitHub PR #418",
  "author": "engineer_jane"
}
```

#### Response (200 OK)
```json
{
  "status": "conflict_detected",
  "verdict": "conflict",
  "drift_detected": true,
  "parameter": "Max Voltage Limit",
  "official_value": "54.0V",
  "proposed_value": "60.0V",
  "target_doc_id": "DOC-BMS-402",
  "pending_approval_id": "REV-102",
  "specialist_report": {
    "summary": "Conflict detected: Overvoltage limit increased to 60.0V exceeds baseline 54.0V.",
    "verdict": "conflict",
    "findings": [
      {
        "id": "FIND-01",
        "category": "electrical_safety",
        "severity": "critical",
        "explanation": "MOSFET breakdown risk at voltages above 54V."
      }
    ]
  }
}
```

---

## 2. Human Safety Gate & Approvals

### `GET /api/v1/approvals`
List pending or historical change drafts.
- **Query Params:** `status` (`PENDING`, `APPROVED`, `DECLINED`)
- **Required Role:** `VIEWER` or higher.

### `POST /api/v1/approvals/{draft_id}/approve`
Signs off on a staged change draft. Atomically creates a new immutable `DocumentRevision`, updates the catalog pointer, and appends to the cryptographic ledger.
- **Required Role:** `REVIEWER` or `ADMIN`.
- **Preconditions:** Submitter cannot be approver (`submitted_by != user.username`). Draft's `target_doc_version` must match current document version (`HTTP 409 Conflict` if stale).

#### Request Body
```json
{
  "note": "Approved based on updated high-voltage MOSFET qualification tests.",
  "proposed_value": "60.0V"
}
```

#### Response (200 OK)
```json
{
  "id": "REV-102",
  "status": "APPROVED",
  "message": "Draft REV-102 approved. Document DOC-BMS-402 updated to v2.5.",
  "doc_id": "DOC-BMS-402",
  "ledger_id": "DEC-2026-03"
}
```

### `POST /api/v1/approvals/{draft_id}/decline`
Declines a change draft. Leaves official document untouched; writes a declined record to the decision ledger.
- **Required Role:** `REVIEWER` or `ADMIN`.

---

## 3. Cryptographic Decision Ledger

### `GET /api/v1/ledger`
Retrieves chronological ledger entries.
- **Query Params:** `limit` (default 50), `offset` (default 0)
- **Response:** Array of ledger blocks with `sequence_num`, `prev_hash`, `canonical_payload`, and `hash`.

### `GET /api/v1/ledger/verify`
Performs end-to-end cryptographic verification of the complete hash chain.

#### Response (200 OK)
```json
{
  "is_valid": true,
  "total_records": 14,
  "verified_records": 14,
  "chain_intact": true,
  "head_hash": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
  "errors": [],
  "verified_at": "2026-10-27T00:50:00Z"
}
```

---

## 4. Ingestion Webhooks

### `POST /api/v1/ingestion/webhook/github`
Handles GitHub `pull_request` and `push` events.
- **Headers Required:** `X-Hub-Signature-256`, `X-GitHub-Event`, `X-GitHub-Delivery`.
- **Responses:**
  - `200 OK`: Evaluated, check run and commit status published.
  - `401 Unauthorized`: Invalid HMAC signature.
  - `409 Conflict`: Duplicate / replayed delivery ID.
