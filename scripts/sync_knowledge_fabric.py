"""Inspect, search, or upload the local Knowledge Fabric.

Usage (from ba_agent/):
    python -m scripts.sync_knowledge_fabric --list
    python -m scripts.sync_knowledge_fabric --search "refund approval"
    python -m scripts.sync_knowledge_fabric --search "refund approval" --samples   # include _samples
    python -m scripts.sync_knowledge_fabric --upload-to-gcs my-knowledge-bucket     # local folder -> bucket
"""

import argparse
import os
import sys

from fdd_agent import config
from fdd_agent.tools.knowledge_fabric import get_knowledge_fabric, search_knowledge_fabric


def list_docs() -> None:
    fabric = get_knowledge_fabric()
    print(f"\nIndexed documents: {len(fabric._documents)} ({len(fabric._chunks)} chunks)")
    print("-" * 75)
    for i, d in enumerate(fabric._documents, 1):
        src = "GCS" if d.location.startswith("gs://") else "local"
        print(f"{i:2d}. [{src}] {d.rel_path}  ({len(d.chunks)} chunks)")
    print()


def upload_to_gcs(bucket_name: str) -> None:
    from google.cloud import storage

    base = config.KNOWLEDGE_BASE_DIR
    bucket = storage.Client().bucket(bucket_name)
    n = 0
    for root, _, files in os.walk(base):
        for fn in files:
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, base).replace("\\", "/")
            parts = rel.split("/")
            if "_samples" in parts and not config.KNOWLEDGE_INCLUDE_SAMPLES:
                continue
            bucket.blob(f"knowledge_fabric/{rel}").upload_from_filename(full)
            print(f"  uploaded {rel}")
            n += 1
    print(f"\nUploaded {n} files to gs://{bucket_name}/knowledge_fabric/")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--list", action="store_true")
    p.add_argument("--search", default="")
    p.add_argument("--category", default="all", help="Folder/file name fragment filter")
    p.add_argument("--samples", action="store_true", help="Include knowledge_fabric/_samples")
    p.add_argument("--upload-to-gcs", default="")
    a = p.parse_args()
    if a.samples:
        config.KNOWLEDGE_INCLUDE_SAMPLES = True
    if a.upload_to_gcs:
        upload_to_gcs(a.upload_to_gcs)
    elif a.search:
        print(search_knowledge_fabric(a.search, category=a.category))
    else:
        list_docs()


if __name__ == "__main__":
    main()
