"""Utility script to inspect local Knowledge Fabric documents and optionally sync them
to Google Cloud Storage (GCS) or list indexed documents.

Usage:
    # 1. List and inspect indexed local knowledge documents:
    python -m scripts.sync_knowledge_fabric --list

    # 2. Test search against the Knowledge Fabric:
    python -m scripts.sync_knowledge_fabric --search "sales reporting region filter"

    # 3. Upload local Knowledge Fabric files to a GCS bucket:
    python -m scripts.sync_knowledge_fabric --upload-to-gcs my-knowledge-bucket
"""

import argparse
import os
import sys

from fdd_agent.tools.knowledge_fabric import get_knowledge_fabric, search_knowledge_fabric


def list_docs() -> None:
    fabric = get_knowledge_fabric()
    print(f"\nIndexed Knowledge Fabric Documents ({len(fabric._documents)} total):")
    print("-" * 75)
    for i, doc in enumerate(fabric._documents, 1):
        print(f"{i:2d}. [{doc.category.upper()}] {doc.title}")
        print(f"    ID:       {doc.doc_id}")
        print(f"    Location: {doc.file_path}")
        print(f"    Size:     {len(doc.content)} chars")
        print()


def search_docs(query: str, category: str) -> None:
    print(f"\nSearching Knowledge Fabric for: '{query}' (category: {category})")
    print("=" * 75)
    result = search_knowledge_fabric(query, category=category)
    print(result)


def upload_to_gcs(bucket_name: str) -> None:
    try:
        from google.cloud import storage
    except ImportError:
        sys.exit("google-cloud-storage is required for GCS upload: pip install google-cloud-storage")

    fabric = get_knowledge_fabric()
    client = storage.Client()
    bucket = client.bucket(bucket_name)

    print(f"\nSyncing {len(fabric._documents)} Knowledge Fabric documents to gs://{bucket_name}/knowledge_fabric/...")
    uploaded = 0
    for doc in fabric._documents:
        if doc.file_path.startswith("gs://"):
            continue
        rel_name = os.path.basename(doc.file_path)
        sub_folder = doc.category if doc.category in ("sops", "reference_fdds") else f"{doc.category}s"
        blob_path = f"knowledge_fabric/{sub_folder}/{rel_name}"
        blob = bucket.blob(blob_path)
        with open(doc.file_path, "rb") as f:
            data = f.read()
        blob.upload_from_string(data, content_type="text/markdown" if rel_name.endswith(".md") else "application/octet-stream")
        print(f"  Uploaded: {rel_name} -> gs://{bucket_name}/{blob_path}")
        uploaded += 1
    print(f"\nComplete! Uploaded {uploaded} documents to gs://{bucket_name}/knowledge_fabric/\n")


def main() -> None:
    p = argparse.ArgumentParser(description="Inspect or sync Knowledge Fabric documents.")
    p.add_argument("--list", action="store_true", help="List all indexed Knowledge Fabric documents")
    p.add_argument("--search", type=str, default="", help="Query to search within the Knowledge Fabric")
    p.add_argument("--category", type=str, default="all", help="Category filter: sop, reference_fdd, or all")
    p.add_argument("--upload-to-gcs", type=str, default="", help="Upload local knowledge documents to specified GCS bucket")
    args = p.parse_args()

    if args.upload_to_gcs:
        upload_to_gcs(args.upload_to_gcs)
    elif args.search:
        search_docs(args.search, args.category)
    else:
        list_docs()


if __name__ == "__main__":
    main()
