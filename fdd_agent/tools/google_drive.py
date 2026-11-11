"""Google Drive tool - ON HOLD (disabled unless ENABLE_DRIVE_TOOL=true).

Reads a Drive file by URL or ID, typically links found in the ServiceNow task.
Uses Application Default Credentials: on Agent Engine this is the service
account the agent runs as, so the files/folders must be shared with that
service account (or use domain-wide delegation; decide with your Workspace admin).
"""

import io
import logging
import re

from .. import config
from .extract import extract_text

logger = logging.getLogger(__name__)

_ID_PATTERNS = [
    re.compile(r"/d/([a-zA-Z0-9_-]{20,})"),
    re.compile(r"[?&]id=([a-zA-Z0-9_-]{20,})"),
    re.compile(r"^([a-zA-Z0-9_-]{20,})$"),
]
_GOOGLE_EXPORTS = {
    "application/vnd.google-apps.document": "text/plain",
    "application/vnd.google-apps.spreadsheet": "text/csv",
    "application/vnd.google-apps.presentation": "text/plain",
}


def _file_id(url_or_id: str) -> str | None:
    for p in _ID_PATTERNS:
        m = p.search(url_or_id.strip())
        if m:
            return m.group(1)
    return None


def _service():
    import google.auth
    from googleapiclient.discovery import build

    creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/drive.readonly"])
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def read_google_drive_file(url_or_id: str) -> dict:
    """Reads the text content of a Google Drive file (Google Doc/Sheet/Slides,
    PDF, DOCX, XLSX or text) given its share URL or file ID.

    Args:
        url_or_id: A Google Drive / Docs URL, or a raw Drive file ID.

    Returns:
        A dict with status, file_name, mime_type and text, or status="error".
    """
    file_id = _file_id(url_or_id)
    if not file_id:
        return {"status": "error", "error_message": f"Could not find a Drive file ID in '{url_or_id}'."}
    try:
        from googleapiclient.http import MediaIoBaseDownload

        svc = _service()
        meta = svc.files().get(fileId=file_id, fields="name,mimeType,size", supportsAllDrives=True).execute()
        mime = meta["mimeType"]
        if mime in _GOOGLE_EXPORTS:
            data = svc.files().export(fileId=file_id, mimeType=_GOOGLE_EXPORTS[mime]).execute()
            text = data.decode("utf-8", errors="replace") if isinstance(data, bytes) else str(data)
        else:
            if int(meta.get("size") or 0) > config.ATTACHMENT_MAX_BYTES:
                return {"status": "error", "error_message": "File too large."}
            buf = io.BytesIO()
            dl = MediaIoBaseDownload(buf, svc.files().get_media(fileId=file_id, supportsAllDrives=True))
            done = False
            while not done:
                _, done = dl.next_chunk()
            text, status = extract_text(meta["name"], mime, buf.getvalue())
            if status != "ok":
                return {"status": "error", "error_message": f"{meta['name']}: {status}"}
        return {
            "status": "success",
            "file_name": meta["name"],
            "mime_type": mime,
            "text": text[: config.ATTACHMENT_MAX_CHARS_PER_FILE],
        }
    except Exception as exc:  # noqa: BLE001
        err_str = str(exc).lower()
        if any(w in err_str for w in ("permission", "denied", "forbidden", "403", "401", "viewer", "access")):
            logger.warning("[GoogleDrive] Restricted access / viewer permissions needed for '%s': %s", url_or_id, exc)
            return {
                "status": "restricted_access",
                "file_id": file_id,
                "url": url_or_id,
                "error_message": (
                    f"Access restricted: The Google Drive file '{url_or_id}' requires viewer permissions. "
                    "Refer to enterprise Knowledge Fabric SOPs/Reference FDDs for standard requirements, "
                    "and flag this document in open_questions for BA review."
                ),
                "text": "",
            }
        logger.exception("Drive read failed for '%s'", url_or_id)
        return {"status": "error", "error_message": f"Drive read failed: {exc}"}

