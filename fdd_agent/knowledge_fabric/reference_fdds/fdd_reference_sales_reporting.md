# Reference Functional Design Document: Sales Reporting Region Filter Enhancement

## Metadata & Reference Information
- **Document Type**: Reference Functional Design Document (Gold Standard Sample)
- **Domain**: Reporting / BI / ServiceNow SC Task
- **Document Title**: Functional Design Document - Add Region Filter to Monthly Sales Report
- **Reference Identifier**: REF-FDD-001

---

## 1. Document Cover
- **Title**: Functional Design Document - Add Region Filter to Monthly Sales Report
- **Change Request ID**: SCTASK0012345 / RITM0011111
- **Project**: Commercial Reporting Optimization
- **Version**: 0.1 (Draft)
- **Classification**: CONFIDENTIAL

---

## 2. Document Governance
- **Contacts**:
  - Jane Doe | Requestor | Commercial Operations | jane.doe@example.com
  - John Smith | Business Analyst | Enterprise IT | john.smith@example.com
- **Approvals**:
  - Jane Doe | Business Owner | Pending | TBC

---

## 3. Change Description & Scope
- **Change Description**:
  Commercial leadership requires the monthly enterprise Sales Report to support regional filtering so regional directors can analyze team quotas and regional pipeline without exporting full company-wide datasets.
- **Proposed Solution**:
  Introduce a multi-select "Region" prompt filter in the report header, sourcing values from the CRM Account Region master list. Default behavior displays "All Regions".
- **Functional Scope**:
  - Add Region prompt dropdown filter to Sales Report.
  - Dynamically populate dropdown from CRM Account Region dimension.
  - Implement role-based regional data filtering for restricted sales managers.
  - Update Excel/CSV exports to include chosen filter parameter in metadata header.
- **Technical Scope**:
  - ServiceNow Reporting module / PowerBI Sales Dataset.
  - CRM Nightly ETL Extract view `v_account_region`.

---

## 4. Current Process & Deficiencies
- **Current Situation**:
  Users execute the global Sales Report, export the 150,000-row file into Microsoft Excel, and manually apply spreadsheet filters to isolate regional metrics.
- **Deficiencies Identified**:
  - High manual overhead (15-30 minutes per manager monthly).
  - Risk of spreadsheet macro tampering or formula calculation divergence.
  - Security deficiency: full dataset containing confidential cross-territory revenue is downloaded to local client workstations.

---

## 5. Desired Situation & Requirements Traceability Matrix (RTM)

### 5.1 Business Objectives & Outcomes
- Reduce manual Excel processing time from 30 mins to 0 mins.
- Prevent unauthorized cross-regional visibility.

### 5.2 Functional Requirements Matrix
- **FR-01 (Region Parameter Filter)**:
  - *Title*: Region Dropdown Selection Filter
  - *Description*: The Sales Report shall render a dropdown parameter filter at the top of the interface allowing users to filter sales figures by one or more operating regions.
  - *Business Rule*: Default selection is 'All Regions'. When 'All Regions' is chosen, the report renders global consolidated figures. Available options must mirror active regions in `CRM_Account.Region`.
  - *Source Traceability*: SCTASK0012345 Description: "Need region dropdown on monthly sales report"
  - *Linked Test Scenario*: TS-01
- **FR-02 (Data Security Trimming)**:
  - *Title*: Regional Data Access Enforcement
  - *Description*: When a regional manager runs the report, the region dropdown options must be restricted to their assigned geographical territories according to user entitlement table `u_user_region_entitlement`.
  - *Business Rule*: Users with global role `sales_ops_admin` can view all regions. Regional managers only see rows corresponding to their assigned territory.
  - *Source Traceability*: Knowledge Fabric SOP-REP-001 Section 2.2 (RBAC Security Trimming)
  - *Linked Test Scenario*: TS-02
- **FR-03 (Export Header Parameter Retention)**:
  - *Title*: Export Metadata Preservation
  - *Description*: When exported to Excel or PDF, the file header must print the applied filter values, timestamp (UTC), and executing user.
  - *Business Rule*: Adhere to enterprise reporting metadata standard. Header must state: 'Filtered By: [Region Name(s)]'.
  - *Source Traceability*: Knowledge Fabric SOP-REP-001 Section 2.3 (Export Controls)
  - *Linked Test Scenario*: TS-03

---

## 6. Technical & System Changes
- **Configuration Changes**:
  - Add parameter `p_region` to Sales Report definition.
  - Bind parameter to dataset filter clause `WHERE (:p_region = 'ALL' OR account_region IN (:p_region))`.
- **Data Changes**:
  - Ensure CRM nightly extract includes field `Account.Region` and indexes column for query speed.
- **Integration Changes**:
  - Not applicable.

---

## 7. Reporting & Configuration Details
- **Field Mapping**:
  - Source System: CRM
  - Source Field: `Account.Region`
  - Target System: Sales Report Dataset
  - Target Field: `dim_account_region`
  - Transformation: `COALESCE(UPPER(TRIM(Account.Region)), 'UNASSIGNED')`
  - Source Traceability: SCTASK0012345 Work Note 2026-10-30

---

## 8. Testing Strategy (UAT)
- **TS-01 (Dropdown Filter Functionality)**:
  - *Actions*: Open Sales Report, select Region = 'EMEA', click Execute.
  - *Expected Result*: Only records with `account_region == 'EMEA'` are displayed; aggregate total matches sum of EMEA rows.
  - *Linked Requirement*: FR-01
- **TS-02 (Regional Role Entitlement Validation)**:
  - *Actions*: Log in as APAC Regional Manager; open Sales Report.
  - *Expected Result*: Region dropdown only lists 'APAC'. Non-APAC territories are inaccessible.
  - *Linked Requirement*: FR-02
- **TS-03 (Export Metadata Validation)**:
  - *Actions*: Run report filtered by 'Americas'; export to XLSX.
  - *Expected Result*: Downloaded file cell A2 reads 'Filtered By: Americas'.
  - *Linked Requirement*: FR-03

---

## 9. Final Acceptance Criteria
- Regional managers can filter reporting metrics dynamically.
- Zero spreadsheet manipulation required.
- Mathematical total equals source database query result.
