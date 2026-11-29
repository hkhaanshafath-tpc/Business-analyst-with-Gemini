# SOP-INT-002: Standard Operating Procedure for Enterprise System Integrations

## 1. Document Control & Purpose
- **Document ID**: SOP-INT-002
- **Domain**: System Integration, REST APIs, ETL Pipelines, ServiceNow Data Exchanges
- **Version**: 3.0
- **Status**: Approved Enterprise Standard
- **Purpose**: Defines mandatory architectural, functional, security, and traceability standards for integrating ServiceNow with external enterprise systems (CRM, ERP, Active Directory, HRIS, Data Lakes).

---

## 2. Standard Integration Requirements

### 2.1 Authentication & Transport Security
1. **Protocol & Encryption**:
   - All external communication must use TLS 1.3 (minimum TLS 1.2).
   - Inbound and outbound connections must utilize OAuth 2.0 (Client Credentials grant) or Mutual TLS (mTLS). Basic authentication is strictly prohibited in production.
2. **Secrets & Credential Management**:
   - Credentials, client secrets, and private keys must be stored in Google Cloud Secret Manager or enterprise Key Vault. Hardcoding in scripts, configuration files, or ServiceNow properties is non-compliant.

### 2.2 Error Handling, Resilience & Retry Semantics
1. **Idempotency**:
   - All write endpoints (POST/PUT/PATCH) must enforce idempotency via an `Idempotency-Key` or natural business transaction key (e.g. `change_request_id` or `external_ref_id`).
2. **Retry Protocol**:
   - Transient failures (HTTP 429, 502, 503, 504) must trigger exponential backoff with jitter (initial retry 5s, max 3 retries).
   - Permanent failures (HTTP 400, 401, 404, 422) must not retry automatically; they must generate an alert record in the Integration Exception Queue (`u_integration_error_log`).
3. **Dead Letter Handling**:
   - Failed payload payloads after max retries must be routed to a dead-letter queue (DLQ) with original timestamp and raw error payload retained for 30 days.

### 2.3 Field Mapping, Data Validation & Type Safety
1. **Schema Validation**:
   - Inbound payloads must be validated against a strict schema. Unexpected fields must be rejected or placed in audit overflow.
2. **Mandatory Audit Fields**:
   - Every synchronized record must track:
     - `external_system_id`: Primary key of origin system
     - `last_sync_timestamp`: ISO 8601 UTC timestamp of last successful exchange
     - `sync_status`: `SUCCESS`, `PENDING`, or `FAILED`
     - `sync_error_message`: Concise error description if `sync_status == FAILED`

---

## 3. Standard Acceptance & Testing Scenarios (UAT)
Every integration FDD must include the following test scenarios:
1. **TS-INT-01 (Happy Path Sync)**: Trigger record creation in source system; verify target system receives and processes payload within SLA (< 60 seconds).
2. **TS-INT-02 (Schema / Data Validation)**: Submit payload missing mandatory field or with invalid data type; verify target system returns HTTP 400 with descriptive error and does not corrupt database state.
3. **TS-INT-03 (Idempotency / Duplicate Prevention)**: Transmit identical payload twice with identical transaction key; verify target system executes only once and returns the same successful response code.
4. **TS-INT-04 (Network / Transient Failure Recovery)**: Simulate temporary endpoint unavailability; verify integration retries up to 3 times before routing to exception log.
5. **TS-INT-05 (Audit Trail & Logging)**: Confirm integration logs capture execution timestamp, caller identity, status, and payload checksum without logging raw PII/passwords.
