"""Knowledge Fabric (Knowledge Base) tool and context engine for the BA Agent.

Provides reference knowledge (SOPs, gold-standard reference FDDs, system architecture,
and client documents) to ground the agent when drafting Functional Design Documents.
Works seamlessly in local development (Cloud Shell Editor / local directory) and
production deployment on Google Cloud (Cloud Storage bucket / Vertex AI Search).
"""

import io
import logging
import math
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from .. import config
from .extract import extract_text

logger = logging.getLogger(__name__)

STOPWORDS = {
    "a", "an", "the", "in", "on", "at", "to", "for", "of", "and", "or", "is", "are",
    "was", "were", "it", "this", "that", "with", "as", "by", "from", "be", "have",
    "has", "had", "do", "does", "did", "need", "please", "task", "number", "sctask",
}


def _tokenize(text: str) -> List[str]:
    words = re.findall(r"[a-zA-Z0-9_-]{2,}", (text or "").lower())
    return [w for w in words if w not in STOPWORDS]


class KnowledgeDocument:
    def __init__(
        self,
        doc_id: str,
        title: str,
        category: str,
        file_path: str,
        content: str,
    ) -> None:
        self.doc_id = doc_id
        self.title = title
        self.category = category  # e.g. "sop", "reference_fdd", "general"
        self.file_path = file_path
        self.content = content
        self.tokens = _tokenize(title + " " + title + " " + content)

    def score(self, query_tokens: List[str]) -> float:
        if not query_tokens or not self.tokens:
            return 0.0
        doc_token_counts: Dict[str, int] = {}
        for t in self.tokens:
            doc_token_counts[t] = doc_token_counts.get(t, 0) + 1

        score = 0.0
        title_lower = self.title.lower()
        for q in query_tokens:
            # Title match gives strong boost
            if q in title_lower:
                score += 5.0
            count = doc_token_counts.get(q, 0)
            if count > 0:
                # Sub-linear term frequency
                score += 1.0 + math.log(count)
        return score


class KnowledgeFabric:
    def __init__(self) -> None:
        self._documents: List[KnowledgeDocument] = []
        self._loaded = False

    def load_documents(self) -> None:
        """Loads documents from local knowledge directory and optional GCS bucket."""
        self._documents.clear()
        base_dir = config.KNOWLEDGE_BASE_DIR

        # 1. Load from local directory if present
        if os.path.exists(base_dir):
            for root, _, files in os.walk(base_dir):
                for filename in files:
                    ext = os.path.splitext(filename)[1].lower()
                    if ext not in (".md", ".txt", ".docx", ".pdf"):
                        continue
                    full_path = os.path.join(root, filename)
                    rel_dir = os.path.relpath(root, base_dir).lower()
                    category = "sop" if "sop" in rel_dir else ("reference_fdd" if "reference" in rel_dir or "fdd" in rel_dir else "general")
                    try:
                        with open(full_path, "rb") as f:
                            raw_bytes = f.read()
                        text, status = extract_text(filename, "", raw_bytes)
                        if status == "ok" and text.strip():
                            doc_id = os.path.splitext(filename)[0]
                            # Attempt to extract markdown title if available
                            title_match = re.search(r"^#\s+(.+)$", text, re.MULTILINE)
                            title = title_match.group(1).strip() if title_match else filename
                            self._documents.append(
                                KnowledgeDocument(
                                    doc_id=doc_id,
                                    title=title,
                                    category=category,
                                    file_path=full_path,
                                    content=text[: config.KNOWLEDGE_MAX_CHARS_PER_DOC],
                                )
                            )
                            logger.info("[KnowledgeFabric] Loaded document: %s (%s, %d chars)", filename, category, len(text))
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("[KnowledgeFabric] Failed reading %s: %s", full_path, exc)

        # 2. Optional: Load/sync from Google Cloud Storage if configured
        if config.KNOWLEDGE_GCS_BUCKET:
            try:
                from google.cloud import storage

                client = storage.Client()
                bucket = client.bucket(config.KNOWLEDGE_GCS_BUCKET)
                blobs = bucket.list_blobs(prefix="knowledge_fabric/")
                for blob in blobs:
                    name = os.path.basename(blob.name)
                    if not name or name.startswith("."):
                        continue
                    ext = os.path.splitext(name)[1].lower()
                    if ext in (".md", ".txt", ".docx", ".pdf"):
                        data = blob.download_as_bytes()
                        text, status = extract_text(name, blob.content_type or "", data)
                        if status == "ok" and text.strip():
                            doc_id = f"gcs_{os.path.splitext(name)[0]}"
                            category = "sop" if "sop" in blob.name.lower() else "client_doc"
                            title_match = re.search(r"^#\s+(.+)$", text, re.MULTILINE)
                            title = title_match.group(1).strip() if title_match else name
                            self._documents.append(
                                KnowledgeDocument(
                                    doc_id=doc_id,
                                    title=title,
                                    category=category,
                                    file_path=f"gs://{config.KNOWLEDGE_GCS_BUCKET}/{blob.name}",
                                    content=text[: config.KNOWLEDGE_MAX_CHARS_PER_DOC],
                                )
                            )
                            logger.info("[KnowledgeFabric] Loaded GCS document: %s", blob.name)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[KnowledgeFabric] GCS bucket sync error: %s", exc)

        self._loaded = True
        logger.info("[KnowledgeFabric] Total documents indexed: %d", len(self._documents))

    def search(self, query: str, category: str = "all", top_k: int = 3) -> List[Tuple[KnowledgeDocument, float]]:
        if not self._loaded:
            self.load_documents()

        query_tokens = _tokenize(query)
        if not query_tokens:
            return []

        scored: List[Tuple[KnowledgeDocument, float]] = []
        cat_lower = category.lower().strip()

        for doc in self._documents:
            if cat_lower != "all" and cat_lower not in doc.category.lower():
                continue
            s = doc.score(query_tokens)
            if s > 0:
                scored.append((doc, s))

        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:top_k]

    def format_search_results(self, query: str, category: str = "all", top_k: int = 2) -> str:
        results = self.search(query, category=category, top_k=top_k)
        if not results:
            return f"No matching Knowledge Fabric documents found for '{query}'."

        output_parts = [f"### Knowledge Fabric Search Results for '{query}':\n"]
        for doc, score in results:
            output_parts.append(
                f"**Document**: [{doc.doc_id}] {doc.title} (Category: {doc.category.upper()}, Source: {os.path.basename(doc.file_path)})\n"
                f"**Key Content**:\n{doc.content[:3000]}\n"
                f"---\n"
            )
        return "\n".join(output_parts)


_fabric: Optional[KnowledgeFabric] = None


def get_knowledge_fabric() -> KnowledgeFabric:
    global _fabric
    if _fabric is None:
        _fabric = KnowledgeFabric()
        _fabric.load_documents()
    return _fabric


# ============================== ADK TOOL ==============================
def search_knowledge_fabric(query: str, category: str = "all") -> str:
    """Searches the enterprise Knowledge Fabric (Standard Operating Procedures - SOPs,
    gold-standard Reference FDDs, integration and reporting guidelines).

    Use this tool to find standard functional requirements, data mapping rules,
    business validation constraints, or UAT test scenarios when drafting FDDs.

    Args:
        query: Requirement keyword or topic to search (e.g. 'region dropdown filter',
               'REST integration error handling', 'reporting security trimming').
        category: Filter by category: 'sop', 'reference_fdd', or 'all' (default).

    Returns:
        Structured excerpts and citations from the most relevant reference documents.
    """
    if not config.ENABLE_KNOWLEDGE_FABRIC:
        return "Knowledge Fabric is currently disabled in configuration."
    fabric = get_knowledge_fabric()
    return fabric.format_search_results(query, category=category, top_k=2)


def get_relevant_knowledge_context(task_text: str, top_k: int = 2) -> str:
    """Retrieves relevant Knowledge Fabric excerpts based on task information to
    enrich the Context Brief prior to drafting."""
    if not config.ENABLE_KNOWLEDGE_FABRIC:
        return ""
    try:
        fabric = get_knowledge_fabric()
        results = fabric.search(task_text, category="all", top_k=top_k)
        if not results:
            return ""

        parts = ["=== KNOWLEDGE FABRIC (STANDARDS & REFERENCE DOCS) ==="]
        for doc, score in results:
            parts.append(
                f"\n--- REFERENCE DOCUMENT: {doc.title} (ID: {doc.doc_id}) ---"
                f"\nCategory: {doc.category.upper()}"
                f"\nGuidance & Standards:\n{doc.content[:4000]}\n"
            )
        return "\n".join(parts)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[KnowledgeFabric] Context pre-fetch failed: %s", exc)
        return ""
