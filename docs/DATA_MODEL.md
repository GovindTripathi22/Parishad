# Parishad Relational Data Model & Revision Architecture

**Specification Version:** 4.0.0  
**Database Engines:** PostgreSQL 15+ (Production) / SQLite WAL (Testing & Local Development)  

---

## 1. Entity-Relationship Overview

Parishad enforces a **Write-Once-Read-Many (WORM)** revision pattern for all authoritative specifications. The `official_docs` table acts purely as a stable catalog pointer, referencing the active `document_revisions` record.

```
┌─────────────────────────┐           1:N           ┌─────────────────────────┐
│      official_docs      │────────────────────────<│   document_revisions    │
│ (Catalog & Doc Pointer) │                         │  (Immutable Revisions)  │
└─────────────────────────┘                         └────────────┬────────────┘
             │                                                   │
             │ 1:N                                               │ 1:1
             ▼                                                   ▼
┌─────────────────────────┐                         ┌─────────────────────────┐
│        doc_rules        │                         │     decision_ledger     │
│    (Active Criteria)    │                         │  (Cryptographic Chain)  │
└─────────────────────────┘                         └─────────────────────────┘
             ▲                                                   ▲
             │                                                   │
             │                                                   │
┌────────────┴────────────┐                                      │
│    pending_approvals    │──────────────────────────────────────┘
│  (Staged Human Gate)    │
└─────────────────────────┘
```

---

## 2. Table Schemas

### 2.1 `official_docs`
| Column | Type | Constraints | Description |
|---|---|---|---|
| `id` | `VARCHAR(32)` | PRIMARY KEY | Internal unique ID |
| `doc_id` | `VARCHAR(32)` | UNIQUE, NOT NULL, INDEX | Stable identifier (e.g., `DOC-BMS-402`) |
| `topic` | `VARCHAR(64)` | NOT NULL, INDEX | Domain category (e.g., `BMS-48V`) |
| `title` | `VARCHAR(256)` | NOT NULL | Human-readable specification title |
| `version` | `VARCHAR(16)` | NOT NULL, DEFAULT `'v1.0'` | Current active version tag |
| `current_revision_id` | `VARCHAR(32)` | NULLABLE | Foreign key to active `document_revisions.id` |
| `source` | `VARCHAR(64)` | DEFAULT `'manual'` | Document origin (e.g., `github_pr`, `cad`) |
| `created_at` | `TIMESTAMP` | NOT NULL, UTC | Ingestion timestamp |
| `updated_at` | `TIMESTAMP` | NOT NULL, UTC | Last modification timestamp |
| `is_active` | `BOOLEAN` | DEFAULT `TRUE` | Soft-deletion flag |

### 2.2 `document_revisions` (Immutable WORM)
| Column | Type | Constraints | Description |
|---|---|---|---|
| `id` | `VARCHAR(32)` | PRIMARY KEY | Unique revision ID (e.g., `REV-DOC-402-1`) |
| `doc_id` | `VARCHAR(32)` | NOT NULL, FK(`official_docs.doc_id`) | Referenced document |
| `revision_number` | `INTEGER` | NOT NULL | Monotonic revision index (1, 2, 3...) |
| `version_tag` | `VARCHAR(32)` | NOT NULL | Semantic version (e.g., `'v2.5'`) |
| `content` | `TEXT` | NOT NULL | Complete, immutable specification text |
| `rules_snapshot` | `JSON` | NOT NULL | Snapshot of all extracted numerical rules |
| `created_at` | `TIMESTAMP` | NOT NULL, UTC | Creation timestamp |
| `created_by` | `VARCHAR(128)`| NOT NULL | Approving user username/ID |
| `approval_id` | `VARCHAR(32)` | NULLABLE, FK(`pending_approvals.draft_id`) | Sponsoring approval draft |
| `ledger_entry_id`| `VARCHAR(32)`| NULLABLE, FK(`decision_ledger.decision_id`) | Associated cryptographic block |

### 2.3 `doc_rules`
| Column | Type | Constraints | Description |
|---|---|---|---|
| `id` | `VARCHAR(32)` | PRIMARY KEY | Unique rule ID |
| `doc_id` | `VARCHAR(32)` | NOT NULL, FK(`official_docs.doc_id`) | Parent document |
| `label` | `VARCHAR(128)`| NOT NULL | Parameter name (e.g., `Max Voltage Limit`) |
| `value` | `FLOAT` | NOT NULL | Canonical numerical baseline value |
| `unit` | `VARCHAR(32)` | NOT NULL, INDEX | Physical unit of measurement (`V`, `°C`) |
| `min_value` | `FLOAT` | NULLABLE | Lower boundary limit if range |
| `max_value` | `FLOAT` | NULLABLE | Upper boundary limit if range |
| `operator` | `VARCHAR(16)` | DEFAULT `'<='` | Comparison operator (`<=`, `>=`, `==`, `range`) |
| `tolerance` | `FLOAT` | NULLABLE | Permitted tolerance percentage (e.g., `0.02` for 2%) |

### 2.4 `pending_approvals`
| Column | Type | Constraints | Description |
|---|---|---|---|
| `id` | `VARCHAR(32)` | PRIMARY KEY | Internal ID |
| `draft_id` | `VARCHAR(32)` | UNIQUE, NOT NULL, INDEX | Human reference ID (e.g., `REV-101`) |
| `source` | `VARCHAR(128)`| NOT NULL | Origin (e.g., `GitHub PR #418 [main@a3f8]`) |
| `topic` | `VARCHAR(64)` | NOT NULL | Affected subsystem |
| `target_doc_id` | `VARCHAR(32)` | NOT NULL, FK(`official_docs.doc_id`) | Document targeted for mutation |
| `target_rule_id`| `VARCHAR(32)` | NULLABLE | Exact foreign key to `doc_rules.id` |
| `parameter_label`| `VARCHAR(128)`| NOT NULL | Parameter name |
| `unit` | `VARCHAR(32)` | NOT NULL | Parameter physical unit |
| `old_value` | `VARCHAR(64)` | NOT NULL | Baseline specification value |
| `new_value` | `VARCHAR(64)` | NOT NULL | Proposed drift value |
| `numeric_new` | `FLOAT` | NULLABLE | Parsed numerical proposed value |
| `reason` | `TEXT` | NOT NULL | Council explanation / PR commit description |
| `old_text` | `TEXT` | NOT NULL | Pre-drift document excerpt |
| `proposed_text`| `TEXT` | NOT NULL | Post-drift proposed document excerpt |
| `target_doc_version` | `VARCHAR(32)` | NOT NULL | Expected base doc version for OCC |
| `base_revision_id` | `VARCHAR(32)` | NULLABLE | Base revision ID at draft creation |
| `submitted_by` | `VARCHAR(128)`| DEFAULT `'engineer'` | Submitting author identity |
| `approved_by` | `VARCHAR(128)` | NULLABLE | Sign-off reviewer identity |
| `status` | `VARCHAR(16)` | DEFAULT `'PENDING'`, INDEX | `PENDING`, `APPROVED`, `DECLINED` |
| `reviewed_at` | `TIMESTAMP` | NULLABLE | Decision timestamp |
| `review_note` | `TEXT` | NULLABLE | Human reviewer rationale |
| `council_opinion` | `JSON` | NULLABLE | Council synthesis assessment |
| `council_confidence`| `FLOAT` | NULLABLE | Council agreement confidence score |

### 2.5 `decision_ledger`
| Column | Type | Constraints | Description |
|---|---|---|---|
| `id` | `VARCHAR(32)` | PRIMARY KEY | Internal ID |
| `decision_id` | `VARCHAR(32)` | UNIQUE, NOT NULL, INDEX | Block reference (e.g., `DEC-2026-01`) |
| `sequence_num` | `INTEGER` | NOT NULL, UNIQUE, INDEX | Monotonic block sequence ($1, 2, 3...$) |
| `timestamp` | `TIMESTAMP` | NOT NULL, UTC | Inscription timestamp |
| `topic` | `VARCHAR(64)` | NOT NULL | Subsystem topic |
| `parameter` | `VARCHAR(128)`| NOT NULL | Parameter name |
| `old_value` | `VARCHAR(128)`| NOT NULL | Value before decision |
| `new_value` | `VARCHAR(128)`| NOT NULL | Value after decision |
| `status` | `VARCHAR(16)` | NOT NULL | `APPROVED` or `DECLINED` |
| `doc_id` | `VARCHAR(32)` | NOT NULL | Target specification |
| `doc_version` | `VARCHAR(32)` | NOT NULL | Specification version after decision |
| `note` | `TEXT` | NULLABLE | Inscribed human decision note |
| `prev_hash` | `CHAR(64)` | NOT NULL | Previous block's 64-char SHA-256 digest |
| `canonical_payload`| `TEXT`| NOT NULL | Compact, sorted JSON payload string |
| `hash` | `CHAR(64)` | NOT NULL | 64-character lowercase SHA-256 hex digest |
| `source_draft_id` | `VARCHAR(32)` | NULLABLE | Originating draft ID |
| `reviewed_by` | `VARCHAR(128)`| DEFAULT `'admin'` | Authenticated reviewer identity |
