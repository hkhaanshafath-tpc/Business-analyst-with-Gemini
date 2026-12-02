"""Central configuration. Values come from environment variables (.env locally,
Agent Engine env vars / Secret Manager in production)."""

import os

from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))
load_dotenv(".env")



def _bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "y")


# --- Models -----------------------------------------------------------------
# Drafting needs the strongest reasoning; the other steps can use a faster model.
DRAFTER_MODEL = os.getenv("DRAFTER_MODEL", "gemini-2.5-pro")
FAST_MODEL = os.getenv("FAST_MODEL", "gemini-2.5-flash")
MAX_REVIEW_ITERATIONS = int(os.getenv("MAX_REVIEW_ITERATIONS", "3"))
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

# --- ServiceNow -------------------------------------------------------------
SNOW_INSTANCE_URL = os.getenv("SNOW_INSTANCE_URL", "").rstrip("/")  # https://<instance>.service-now.com
SNOW_CLIENT_ID = os.getenv("SNOW_CLIENT_ID", "")
SNOW_CLIENT_SECRET = os.getenv("SNOW_CLIENT_SECRET", "")
SNOW_USERNAME = os.getenv("SNOW_USERNAME", "")
SNOW_PASSWORD = os.getenv("SNOW_PASSWORD", "")
# "oauth"  -> password grant using client_id/secret + username/password
# "basic"  -> username/password only
# "apikey" -> ServiceNow REST API key (sent as x-sn-apikey header) in SNOW_API_KEY
SNOW_AUTH_MODE = os.getenv("SNOW_AUTH_MODE", "oauth").lower()
SNOW_API_KEY = os.getenv("SNOW_API_KEY", "")
SNOW_TASK_TABLE = os.getenv("SNOW_TASK_TABLE", "sc_task")
SNOW_TIMEOUT_SECONDS = int(os.getenv("SNOW_TIMEOUT_SECONDS", "30"))

# Attachment handling
ATTACHMENT_MAX_BYTES = int(os.getenv("ATTACHMENT_MAX_BYTES", str(15 * 1024 * 1024)))
# Complete extraction safety ceiling (explicitly tracked if exceeded; never silently truncated)
ATTACHMENT_MAX_EXTRACTED_CHARS = int(os.getenv("ATTACHMENT_MAX_EXTRACTED_CHARS", "500000"))
# Legacy per-file knob retained for caller compatibility & soft per-attachment share
ATTACHMENT_MAX_CHARS_PER_FILE = int(os.getenv("ATTACHMENT_MAX_CHARS_PER_FILE", "40000"))
# Hard global ceiling on retained attachment characters passed downstream
ATTACHMENT_MAX_TOTAL_CHARS = int(os.getenv("ATTACHMENT_MAX_TOTAL_CHARS", "150000"))
ATTACHMENT_CHUNK_SIZE = int(os.getenv("ATTACHMENT_CHUNK_SIZE", "1800"))

# --- Google Drive (on hold / restricted access handling) --------------------
ENABLE_DRIVE_TOOL = _bool("ENABLE_DRIVE_TOOL", False)

# --- Knowledge Fabric (SOPs, Reference FDDs, Client Knowledge Base) ----------
ENABLE_KNOWLEDGE_FABRIC = _bool("ENABLE_KNOWLEDGE_FABRIC", True)
KNOWLEDGE_BASE_DIR = os.getenv(
    "KNOWLEDGE_BASE_DIR",
    os.path.join(os.path.dirname(__file__), "knowledge_fabric"),
)
# Optional GCP Cloud Storage bucket for knowledge fabric (e.g. "my-knowledge-bucket")
KNOWLEDGE_GCS_BUCKET = os.getenv("KNOWLEDGE_GCS_BUCKET", "knowledge-fabric-for-ba-agent")

# Optional Vertex AI Search Data Store ID or full resource path
VERTEX_SEARCH_DATASTORE_ID = os.getenv("VERTEX_SEARCH_DATASTORE_ID", "")
KNOWLEDGE_CHUNK_SIZE = int(os.getenv("KNOWLEDGE_CHUNK_SIZE", "1800"))
KNOWLEDGE_MAX_CHUNKS = int(os.getenv("KNOWLEDGE_MAX_CHUNKS", "12"))
KNOWLEDGE_MAX_QUERIES = int(os.getenv("KNOWLEDGE_MAX_QUERIES", "6"))
KNOWLEDGE_MAX_CONTEXT_CHARS = int(os.getenv("KNOWLEDGE_MAX_CONTEXT_CHARS", "18000"))
# Sample/demo docs live in knowledge_fabric/_samples and are ignored unless this is true.
KNOWLEDGE_INCLUDE_SAMPLES = _bool("KNOWLEDGE_INCLUDE_SAMPLES", False)

# --- Context & Drafter handoff budgeting ------------------------------------
DRAFTER_MAX_CONTEXT_CHARS = int(os.getenv("DRAFTER_MAX_CONTEXT_CHARS", "45000"))
CONTEXT_SERVICENOW_MAX_CHARS = int(os.getenv("CONTEXT_SERVICENOW_MAX_CHARS", "36000"))

# --- FDD length budget (strict 5-page hard maximum) --------------------------
FDD_MAX_PAGES = int(os.getenv("FDD_MAX_PAGES", "5"))            # hard maximum
FDD_HARD_MAX_PAGES = int(os.getenv("FDD_HARD_MAX_PAGES", "5"))  # strict hard ceiling (never > 5)
FDD_MAX_WORDS = int(os.getenv("FDD_MAX_WORDS", "2200"))


# --- Output -----------------------------------------------------------------
# Optional: if set, the rendered DOCX is also uploaded here and a gs:// URI is returned.
FDD_OUTPUT_BUCKET = os.getenv("FDD_OUTPUT_BUCKET", "")
DOCUMENT_CLASSIFICATION = os.getenv("DOCUMENT_CLASSIFICATION", "CONFIDENTIAL")

