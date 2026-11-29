# BA Agent - Functional Design Document generator (Google ADK)

Given a ServiceNow **SC Task** number (and optionally attached files), the agent
produces a compact (max ~5 pages), company-specific Functional Design Document with developer steps, as both **DOCX and PDF**.

```
ba_agent/
├── fdd_agent/                  # ADK agent package (adk web / adk deploy point here)
│   ├── agent.py                # root_agent: retrieval -> context -> pipeline
│   ├── config.py               # env-driven settings
│   ├── prompts.py              # ALL instructions + BA_STYLE_GUIDE (BA edits this)
│   ├── callbacks.py            # state init, context gate, attachment conversion
│   ├── schemas/fdd.py          # Pydantic schema with Requirements Traceability Matrix (RTM)
│   ├── sub_agents/
│   │   ├── retrieval_agent.py  # (Zero LLM) Deterministically pulls ticket & attachments via REST
│   │   ├── context_agent.py    # (Gemini) Analyzes ticket + docs, outputs CONTEXT BRIEF
│   │   ├── drafter_agent.py    # (Gemini) CONTEXT BRIEF -> structured FDD JSON
│   │   ├── review_loop.py      # reviewer (code checks + LLM) <-> refiner loop
│   │   └── renderer_agent.py   # (Zero LLM) JSON -> DOCX + PDF, saves artifacts & GCS
│   ├── tools/
│   │   ├── servicenow.py       # OAuth / Basic / API-Key Table & Attachment API client
│   │   ├── google_drive.py     # ON HOLD (ENABLE_DRIVE_TOOL=false)
│   │   ├── extract.py          # PDF/DOCX/XLSX/text parser
│   │   ├── fdd_checks.py       # Automated RTM validation & quality gates
│   │   └── fdd_renderer.py     # Letterhead preservation & headless LibreOffice PDF converter
│   ├── knowledge_fabric/       # Company docs (per Drive folder); _samples/ ignored by default
│   ├── templates/              # Place company letterhead template as fdd_base.docx
│   └── .env.example
├── scripts/
│   ├── sync_drive_folders.py   # Copy Drive folders -> local folder / GCS bucket (run with your login)
│   ├── sync_knowledge_fabric.py# List, search, upload knowledge documents
│   ├── test_servicenow.py      # Check ServiceNow connectivity without the LLM
│   └── diagnose_servicenow.py  # Step-by-step diagnostic tool for SNOW admin

├── tests/test_fdd_offline.py   # Schema/traceability/render tests, writes output/sample_fdd.docx
├── deployment/deploy.py        # Agent Engine deployment with Secret Manager
├── deployment/call_agent.py    # How the agent router calls it (with attachments)
└── requirements.txt
```

## 1. Setup (Cloud Shell Editor)

```bash
cd ba_agent
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp fdd_agent/.env.example fdd_agent/.env   # fill in your values
gcloud auth application-default login
gcloud services enable aiplatform.googleapis.com

# Optional (recommended): Install LibreOffice for automatic DOCX -> PDF generation
sudo apt-get update && sudo apt-get install -y libreoffice
```

## 2. Letterhead & Branding

Place your company's blank Word template in `fdd_agent/templates/fdd_base.docx`.
* **What is preserved:** Company logo images, header letterhead, footer disclaimer/page numbers, corporate typography, and page margins.
* **What is replaced:** Only sample body text is cleared; all 9 sections are generated dynamically.
* If no template is provided, a standard clean corporate layout is generated.

## 3. PDF Generation

* The renderer generates `FDD_<task>_<timestamp>.docx`.
* If LibreOffice is installed on the system, it automatically converts the file to `FDD_<task>_<timestamp>.pdf` with exact letterhead fidelity.
* Both files are saved as conversation artifacts and uploaded to `FDD_OUTPUT_BUCKET` (if configured).

## 4. Knowledge Fabric (company documents)

The FDD is grounded in **company documents** (SOPs, past FDDs, architecture/process notes) so it is company
specific, not generic. Documents are split into sections; only the relevant sections are given to the model and
the FDD's "Sources Referenced" table lists only the files actually used.

Two places are read and merged (use either or both):
- **Local folder** `fdd_agent/knowledge_fabric/<folder>/...` (dev/small sets; bundled on deploy)
- **GCS bucket** `gs://$KNOWLEDGE_GCS_BUCKET/knowledge_fabric/<folder>/...` (production; update without redeploying)

Demo docs live in `knowledge_fabric/_samples/` and are ignored unless `KNOWLEDGE_INCLUDE_SAMPLES=true`.

### Getting the Drive folders in (run by you, with your own Drive access)
```bash
gcloud auth application-default login \
  --scopes=https://www.googleapis.com/auth/drive.readonly,https://www.googleapis.com/auth/cloud-platform

python -m scripts.sync_drive_folders --folder-id <FOLDER_ID> --gcs-bucket MY_KNOWLEDGE_BUCKET   # to bucket
python -m scripts.sync_drive_folders --folder-id <FOLDER_ID>                                    # to local folder
```
Or download the folders manually and upload them to the bucket / drop them in the local folder.
The deployed agent never uses your credentials; it only needs Storage Object Viewer on the bucket.

### Inspect & search
```bash
python -m scripts.sync_knowledge_fabric --list
python -m scripts.sync_knowledge_fabric --search "refund approval"
python -m scripts.sync_knowledge_fabric --upload-to-gcs MY_KNOWLEDGE_BUCKET   # local folder -> bucket
```

## FDD format
Compact (target 5 pages, max 6): page 1 = cover, contacts, version history, approval. Then Change Description,
Current vs Desired, Functional Requirements (RTM), **Developer Implementation Steps**, Technical Details,
Testing Strategy (UAT), Open Questions, Sources Referenced. Sections with no content are omitted.

## 5. Test in this order

```bash
python -m pytest tests/test_knowledge_fabric.py -v    # verify knowledge fabric indexing and search
python -m pytest tests/test_fdd_offline.py -q         # offline schema/traceability check; outputs sample_fdd.docx
python -m scripts.diagnose_servicenow SCTASK0012345   # diagnostic for your ServiceNow admin
adk web                                               # test end-to-end in browser UI (port 8000)
```

In `adk web`, select `fdd_agent` and type: `Generate the FDD for SCTASK0012345`.
The DOCX and PDF appear under the Artifacts tab.

## 6. Deploy to Agent Engine on Google Cloud

Deploy the agent to Vertex AI Agent Engine with Cloud Storage bucket integration:

```bash
python -m deployment.deploy --project MY_PROJECT --region us-central1 \
    --bucket MY_STAGING_BUCKET --snow-url https://xxx.service-now.com \
    --output-bucket MY_FDD_BUCKET \
    --knowledge-bucket MY_KNOWLEDGE_BUCKET
```

When client documents arrive, upload them to `gs://MY_KNOWLEDGE_BUCKET/knowledge_fabric/` or index them into Vertex AI Search.

