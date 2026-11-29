"""One-off sync: copy documents from Google Drive folders into the Knowledge Fabric
(local folder and/or GCS bucket).

Runs on YOUR machine / Cloud Shell with YOUR login (you need Viewer access to the folders).
The deployed agent never uses these credentials - at runtime it only reads the local
folder / bucket.

Authenticate once:
    gcloud auth application-default login \
        --scopes=https://www.googleapis.com/auth/drive.readonly,https://www.googleapis.com/auth/cloud-platform

Usage (from ba_agent/):
    # to the local knowledge folder
    python -m scripts.sync_drive_folders --folder-id <DRIVE_FOLDER_ID> [--folder-id <ID2> ...]

    # to the GCS bucket (production)
    python -m scripts.sync_drive_folders --folder-id <ID> --gcs-bucket my-knowledge-bucket

    # both
    python -m scripts.sync_drive_folders --folder-id <ID> --local --gcs-bucket my-knowledge-bucket

Each Drive file becomes `<top folder name>/<sub folders>/<file name>.md` (extracted text with a
small header holding the original Drive link) so the FDD can cite "folder/file > section".
Re-run it whenever the Drive documents change.
"""

import argparse
import io
import os
import re
import sys

from fdd_agent import config
from fdd_agent.tools.extract import extract_text

FOLDER_MIME = "application/vnd.google-apps.folder"
GOOGLE_EXPORTS = {
    "application/vnd.google-apps.document": "text/plain",
    "application/vnd.google-apps.spreadsheet": "text/csv",
    "application/vnd.google-apps.presentation": "text/plain",
}
MAX_BYTES = config.ATTACHMENT_MAX_BYTES


def _service():
    import google.auth
    from googleapiclient.discovery import build

    creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/drive.readonly"])
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def _safe(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*]+', "_", name).strip() or "untitled"


def _list_children(svc, folder_id: str) -> list[dict]:
    items, token = [], None
    while True:
        resp = svc.files().list(
            q=f"'{folder_id}' in parents and trashed=false",
            fields="nextPageToken, files(id,name,mimeType,size,webViewLink)",
            pageSize=200, pageToken=token, supportsAllDrives=True, includeItemsFromAllDrives=True,
        ).execute()
        items += resp.get("files", [])
        token = resp.get("nextPageToken")
        if not token:
            return items


def _read_file(svc, f: dict) -> str | None:
    from googleapiclient.http import MediaIoBaseDownload

    mime = f["mimeType"]
    if mime in GOOGLE_EXPORTS:
        data = svc.files().export(fileId=f["id"], mimeType=GOOGLE_EXPORTS[mime]).execute()
        return data.decode("utf-8", errors="replace") if isinstance(data, bytes) else str(data)
    if int(f.get("size") or 0) > MAX_BYTES:
        print(f"  skip (too large): {f['name']}")
        return None
    buf = io.BytesIO()
    dl = MediaIoBaseDownload(buf, svc.files().get_media(fileId=f["id"], supportsAllDrives=True))
    done = False
    while not done:
        _, done = dl.next_chunk()
    text, status = extract_text(f["name"], mime, buf.getvalue())
    if status != "ok":
        print(f"  skip ({status}): {f['name']}")
        return None
    return text


def _walk(svc, folder_id: str, path: str):
    for f in _list_children(svc, folder_id):
        if f["mimeType"] == FOLDER_MIME:
            yield from _walk(svc, f["id"], f"{path}/{_safe(f['name'])}")
        else:
            yield path, f


def main() -> None:
    p = argparse.ArgumentParser(description="Sync Google Drive folders into the Knowledge Fabric.")
    p.add_argument("--folder-id", action="append", required=True, help="Drive folder ID (repeatable)")
    p.add_argument("--local", action="store_true", help="Write to the local knowledge folder (default if no bucket)")
    p.add_argument("--out", default=config.KNOWLEDGE_BASE_DIR, help="Local output folder")
    p.add_argument("--gcs-bucket", default=config.KNOWLEDGE_GCS_BUCKET, help="Upload to this GCS bucket (no gs://)")
    a = p.parse_args()

    to_local = a.local or not a.gcs_bucket
    bucket = None
    if a.gcs_bucket:
        from google.cloud import storage

        bucket = storage.Client().bucket(a.gcs_bucket)

    svc = _service()
    total = 0
    for fid in a.folder_id:
        root = svc.files().get(fileId=fid, fields="name", supportsAllDrives=True).execute()
        top = _safe(root["name"])
        print(f"\nFolder: {root['name']} ({fid})")
        for path, f in _walk(svc, fid, top):
            try:
                text = _read_file(svc, f)
            except Exception as exc:  # noqa: BLE001
                print(f"  ERROR {f['name']}: {exc}")
                continue
            if not text or not text.strip():
                continue
            rel = f"{path}/{_safe(os.path.splitext(f['name'])[0])}.md"
            body = f"# {os.path.splitext(f['name'])[0]}\n\n> Drive source: {f.get('webViewLink', '')}\n\n{text}"
            if to_local:
                dest = os.path.join(a.out, *rel.split("/"))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "w", encoding="utf-8") as fh:
                    fh.write(body)
            if bucket:
                bucket.blob(f"knowledge_fabric/{rel}").upload_from_string(body.encode("utf-8"), content_type="text/markdown")
            total += 1
            print(f"  synced: {rel}")
    print(f"\nDone. {total} documents synced" + (f" -> local:{a.out}" if to_local else "")
          + (f" -> gs://{a.gcs_bucket}/knowledge_fabric/" if bucket else ""))
    if total == 0:
        sys.exit("No documents were synced - check folder IDs and your Drive access.")


if __name__ == "__main__":
    main()
