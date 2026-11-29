"""Knowledge Fabric: company documents (SOPs, past FDDs, architecture notes ...) that
ground the agent so the FDD is company specific rather than generic.

Sources (both supported, merged):
  * Local folder  - fdd_agent/knowledge_fabric/<folder>/...   (dev, tests, small sets)
  * GCS bucket    - gs://$KNOWLEDGE_GCS_BUCKET/knowledge_fabric/<folder>/...   (production)

Documents are split into section-sized chunks; only the most relevant chunks are
returned, each tagged with its provenance (folder/file > section) so the FDD can cite
exactly the files that were used. Anything under a `_samples` folder is ignored unless
KNOWLEDGE_INCLUDE_SAMPLES=true.
"""

import logging
import math
import os
import re
from typing import Dict, List, Optional, Tuple

from .. import config
from .extract import extract_text

logger = logging.getLogger(__name__)

SUPPORTED_EXT = (".md", ".txt", ".docx", ".pdf", ".xlsx", ".csv", ".pptx", ".ppt")

GCS_PREFIX = "knowledge_fabric/"
MAX_CHUNK_CHARS = 1800

STOPWORDS = {
    "a", "an", "the", "in", "on", "at", "to", "for", "of", "and", "or", "is", "are",
    "was", "were", "it", "this", "that", "with", "as", "by", "from", "be", "have",
    "has", "had", "do", "does", "did", "need", "please", "task", "number", "sctask",
}
_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$", re.MULTILINE)


def _tokenize(text: str) -> List[str]:
    words = re.findall(r"[a-zA-Z0-9_]{2,}", (text or "").lower())
    return [w for w in words if w not in STOPWORDS]


class Chunk:
    def __init__(self, rel_path: str, doc_title: str, heading: str, text: str) -> None:
        self.rel_path = rel_path          # e.g. "Finance SOPs/Refund process.md"
        self.doc_title = doc_title
        self.heading = heading
        self.text = text
        self.tokens = _tokenize(text)
        self.head_tokens = set(_tokenize(f"{doc_title} {heading} {rel_path}"))

    @property
    def source_tag(self) -> str:
        sec = f" > {self.heading}" if self.heading else ""
        return f"{self.rel_path}{sec}"


class KnowledgeDocument:
    def __init__(self, rel_path: str, location: str, content: str) -> None:
        self.rel_path = rel_path.replace("\\", "/")
        self.location = location                     # local path or gs:// uri
        self.content = content
        self.folder = self.rel_path.rsplit("/", 1)[0] if "/" in self.rel_path else ""
        self.doc_id = os.path.splitext(os.path.basename(self.rel_path))[0]
        m = re.search(r"^#\s+(.+)$", content, re.MULTILINE)
        self.title = m.group(1).strip() if m else os.path.basename(self.rel_path)
        self.chunks = self._chunk()

    def _chunk(self) -> List[Chunk]:
        text = self.content
        marks = list(_HEADING_RE.finditer(text))
        sections: List[Tuple[str, str]] = []
        if not marks:
            sections.append(("", text))
        else:
            if text[: marks[0].start()].strip():
                sections.append(("", text[: marks[0].start()]))
            for i, m in enumerate(marks):
                end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
                sections.append((m.group(2), text[m.start():end]))
        chunks: List[Chunk] = []
        for heading, body in sections:
            body = body.strip()
            if not body:
                continue
            if len(body) <= MAX_CHUNK_CHARS:
                chunks.append(Chunk(self.rel_path, self.title, heading, body))
                continue
            buf = ""
            for para in re.split(r"\n\s*\n", body):
                if buf and len(buf) + len(para) > MAX_CHUNK_CHARS:
                    chunks.append(Chunk(self.rel_path, self.title, heading, buf.strip()))
                    buf = ""
                buf += para + "\n\n"
            if buf.strip():
                chunks.append(Chunk(self.rel_path, self.title, heading, buf.strip()))
        return chunks


class KnowledgeFabric:
    def __init__(self) -> None:
        self._documents: List[KnowledgeDocument] = []
        self._chunks: List[Chunk] = []
        self._df: Dict[str, int] = {}
        self._loaded = False

    # ---------------- loading ----------------
    @staticmethod
    def _skip(rel_path: str) -> bool:
        parts = rel_path.replace("\\", "/").split("/")
        if any(p.startswith(".") for p in parts):
            return True
        return "_samples" in parts and not config.KNOWLEDGE_INCLUDE_SAMPLES

    def _add(self, rel_path: str, location: str, text: str, seen: set) -> None:
        key = rel_path.replace("\\", "/")
        if key in seen or not text.strip():
            return
        seen.add(key)
        self._documents.append(KnowledgeDocument(rel_path, location, text))

    def load_documents(self) -> None:
        """Loads documents from the local folder and (if configured) the GCS bucket."""
        self._documents.clear()
        seen: set = set()
        base_dir = config.KNOWLEDGE_BASE_DIR

        if os.path.isdir(base_dir):
            for root, _, files in os.walk(base_dir):
                for filename in files:
                    if not filename.lower().endswith(SUPPORTED_EXT):
                        continue
                    full = os.path.join(root, filename)
                    rel = os.path.relpath(full, base_dir)
                    if self._skip(rel):
                        continue
                    try:
                        with open(full, "rb") as f:
                            text, status = extract_text(filename, "", f.read())
                        if status == "ok":
                            self._add(rel, full, text, seen)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("[KnowledgeFabric] Failed reading %s: %s", full, exc)

        if config.KNOWLEDGE_GCS_BUCKET:
            try:
                from google.cloud import storage

                bucket = storage.Client().bucket(config.KNOWLEDGE_GCS_BUCKET)
                # Check if files are under knowledge_fabric/ prefix; if not, read from bucket root
                blobs = list(bucket.list_blobs(prefix=GCS_PREFIX))
                prefix_len = len(GCS_PREFIX)
                if not blobs:
                    blobs = list(bucket.list_blobs())
                    prefix_len = 0

                for blob in blobs:
                    rel = blob.name[prefix_len:] if prefix_len else blob.name
                    if not rel or rel.endswith("/") or not rel.lower().endswith(SUPPORTED_EXT) or self._skip(rel):
                        continue
                    text, status = extract_text(os.path.basename(rel), blob.content_type or "", blob.download_as_bytes())
                    if status == "ok":
                        self._add(rel, f"gs://{config.KNOWLEDGE_GCS_BUCKET}/{blob.name}", text, seen)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[KnowledgeFabric] GCS bucket load error: %s", exc)


        self._chunks = [c for d in self._documents for c in d.chunks]
        self._df = {}
        for c in self._chunks:
            for t in set(c.tokens) | c.head_tokens:
                self._df[t] = self._df.get(t, 0) + 1
        self._loaded = True
        logger.info("[KnowledgeFabric] Indexed %d documents / %d chunks", len(self._documents), len(self._chunks))
        if not self._documents:
            logger.warning(
                "[KnowledgeFabric] No documents found (local=%s, bucket=%s). The FDD will rely on the ticket only.",
                base_dir, config.KNOWLEDGE_GCS_BUCKET or "-",
            )

    # ---------------- search ----------------
    def search_chunks(self, query: str, folder: str = "all", top_k: int = 6) -> List[Tuple[Chunk, float]]:
        if not self._loaded:
            self.load_documents()
        q = _tokenize(query)
        if not q or not self._chunks:
            return []
        n = len(self._chunks)
        folder_l = (folder or "all").lower().strip()
        scored: List[Tuple[Chunk, float]] = []
        for c in self._chunks:
            if folder_l != "all" and folder_l not in c.rel_path.lower():
                continue
            counts: Dict[str, int] = {}
            for t in c.tokens:
                counts[t] = counts.get(t, 0) + 1
            s = 0.0
            for t in set(q):
                idf = math.log(1 + n / (1 + self._df.get(t, 0)))
                tf = counts.get(t, 0)
                if tf:
                    s += idf * (1 + math.log(tf))
                if t in c.head_tokens:
                    s += idf * 2.0
            if s > 0:
                scored.append((c, s))
        scored.sort(key=lambda x: x[1], reverse=True)
        if scored:
            cutoff = scored[0][1] * 0.4  # drop weak matches (e.g. only a folder-name overlap)
            scored = [x for x in scored if x[1] >= cutoff]
        return scored[:top_k]


    def format_chunks(self, results: List[Tuple[Chunk, float]], max_chars: int) -> str:
        out, used = [], 0
        for c, _ in results:
            block = f"[SOURCE: {c.source_tag}]\n{c.text}\n"
            if used + len(block) > max_chars and out:
                break
            out.append(block)
            used += len(block)
        return "\n".join(out)


_fabric: Optional[KnowledgeFabric] = None


def get_knowledge_fabric(reload: bool = False) -> KnowledgeFabric:
    global _fabric
    if _fabric is None or reload:
        _fabric = KnowledgeFabric()
        _fabric.load_documents()
    return _fabric


# ============================== ADK TOOL ==============================
def search_knowledge_fabric(query: str, category: str = "all") -> str:
    """Searches the company Knowledge Fabric (SOPs, past FDDs, architecture and
    process documents) and returns the most relevant sections with their source
    file/section. Use it to find company-specific rules, system/table/field names,
    standards and procedures before writing requirements.

    Args:
        query: Topic to search, e.g. 'refund approval workflow', 'customer table fields'.
        category: 'all' (default) or a folder/file name fragment to restrict the search.

    Returns:
        Relevant sections, each prefixed with [SOURCE: folder/file > section].
    """
    if not config.ENABLE_KNOWLEDGE_FABRIC:
        return "Knowledge Fabric is disabled."
    fabric = get_knowledge_fabric()
    results = fabric.search_chunks(query, folder=category, top_k=5)
    if not results:
        return f"No company documents matched '{query}'. Mark unknown details as TBC; do not invent them."
    return fabric.format_chunks(results, max_chars=6000)


def get_relevant_knowledge_context(task_text: str, top_k: Optional[int] = None) -> str:
    """Pre-fetches the most relevant company document sections for a ticket."""
    if not config.ENABLE_KNOWLEDGE_FABRIC:
        return ""
    try:
        fabric = get_knowledge_fabric()
        results = fabric.search_chunks(task_text, top_k=top_k or config.KNOWLEDGE_MAX_CHUNKS)
        if not results:
            return ""
        body = fabric.format_chunks(results, max_chars=config.KNOWLEDGE_MAX_CONTEXT_CHARS)
        return "=== COMPANY KNOWLEDGE (cite using the [SOURCE: ...] tags) ===\n" + body
    except Exception as exc:  # noqa: BLE001
        logger.warning("[KnowledgeFabric] Context pre-fetch failed: %s", exc)
        return ""
