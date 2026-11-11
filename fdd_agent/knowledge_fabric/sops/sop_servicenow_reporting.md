# SOP-REP-001: Standard Operating Procedure for Enterprise Reporting & BI Enhancements

## 1. Document Control & Purpose
- **Document ID**: SOP-REP-001
- **Domain**: Business Intelligence, ServiceNow Reporting & Analytics
- **Version**: 2.1
- **Status**: Approved Enterprise Standard
- **Purpose**: Defines technical and functional standards for introducing or modifying reports, dashboards, prompt filters, and analytical datasets across enterprise platforms (ServiceNow, PowerBI, Tableau, BigQuery).

---

## 2. Standard Functional Requirements for Report Modifications

### 2.1 Prompt & Filter Standards
1. **Dropdown / Parameter Filters**:
   - Every user-facing report filter must define: source table, lookup field, display value, and default value.
   - Default value rule: Unless the ticket explicitly mandates a single default (e.g. current fiscal month or user's assigned region), reports must default to `All` or `All active`.
   - Multi-select capability: Multi-selection must be supported with an "include all" checkbox where dataset volume allows (< 500,000 rows).
   - Dynamic cascaded filtering: Child prompts (e.g. Sub-region or Cost Center) must automatically filter based on parent prompt selections (e.g. Region or Business Unit).

### 2.2 Role-Based Access Control (RBAC) & Data Security
1. **Security Trimming**:
   - Confidential, PII, and financial metrics must respect existing user entitlements.
   - If user lacks clearance for specific regional or salary data, rows must be excluded or masked as `*** Confidential ***`.
2. **Access Groups**:
   - Reports must be published to ServiceNow user groups or roles (e.g. `report_viewer_regional`, `bi_sales_analyst`), never to individual user profiles.

### 2.3 Export Controls & Data Integrity
1. **Export Formats**:
   - Reports must support CSV, XLSX, and PDF exports.
   - Formatted Excel exports must retain header metadata: Report Title, Extraction Timestamp (UTC), Applied Filter Values, and User Name.
2. **Reconciliation & Integrity**:
   - Aggregated report totals must equal the mathematical sum of the underlying granular line items without discrepancies.
   - Historical records (closed financial periods) must reflect point-in-time snapshot dimensions rather than retroactive organizational changes.

---

## 3. Technical Implementation & Architecture Guidelines

### 3.1 Data Flow & ETL Pipeline
1. **Source of Truth**:
   - Operational reporting runs directly on read-replicas.
   - Analytical reporting spanning >90 days or >50,000 records must query the nightly DW extract (ETL pipeline) to prevent transactional lockouts.
2. **Refresh Frequency**:
   - Standard reports refresh on a nightly schedule (02:00 UTC).
   - Real-time operational queues must refresh with maximum 15-minute cached latency.

### 3.2 Field Mapping & Transformation Standard
- Every added reporting dimension must specify:
  - Source System & Table (e.g. `CRM_Account`, `sys_user`, `alm_asset`)
  - Source Column Name & Data Type
  - Target Dataset Column & Data Type
  - Null-handling Transformation (e.g. `COALESCE(Account.Region, 'Unassigned')`)

---

## 4. Standard UAT & Verification Scenarios
Every reporting FDD must define the following standard verification scenarios:
1. **TS-FILTER-01 (Filter Validation)**: Apply individual prompt values and verify output record set matches filter criteria exactly.
2. **TS-FILTER-02 (Default Value Validation)**: Run report without manual filter input; verify default parameter applies as specified.
3. **TS-RBAC-01 (Access Control)**: Log in as unprivileged user and verify restricted columns or unauthorized regional records are not visible.
4. **TS-EXPORT-01 (Export Integrity)**: Export report to XLSX and CSV; confirm total row counts, column ordering, and header metadata match screen presentation.
5. **TS-RECON-01 (Data Reconciliation)**: Cross-verify line-item sum against upstream source database total for the same time window.
