"""Knowledge Fabric: company documents (SOPs, past FDDs, architecture notes, specs ...)
that ground the agent so the FDD is company-specific and developer-ready.

Sources (both supported, merged):
  * Local folder  - fdd_agent/knowledge_fabric/<folder>/...   (dev, tests, small sets)
  * GCS bucket    - gs://$KNOWLEDGE_GCS_BUCKET/knowledge_fabric/<folder>/...   (production)

Capabilities:
  * Structure-aware chunking (headings, page/slide/sheet numbers, table-header repetition).
  * Multi-query targeted retrieval derived from the full Request Item (no 300-char cutoff).
  * Hybrid scoring: BM25 length-normalized TF-IDF + query expansion + exact phrase/identifier
    matching + heading/title weight + implementation-density signals.
  * Deduplication and rich retrieval provenance (source doc, page, section, chunk_id, query, score).
"""

from dataclasses import dataclass, field
import json
import logging
import math
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from .. import config
from .chunking import DocumentChunk, chunk_document
from .extract import extract_document
from .observability import log_stage_metrics

logger = logging.getLogger(__name__)

SUPPORTED_EXT = (".md", ".txt", ".docx", ".pdf", ".xlsx", ".csv", ".pptx", ".ppt")

GCS_PREFIX = "knowledge_fabric/"
MAX_CHUNK_CHARS = config.KNOWLEDGE_CHUNK_SIZE

STOPWORDS = {
    "a", "an", "the", "in", "on", "at", "to", "for", "of", "and", "or", "is", "are",
    "was", "were", "it", "this", "that", "with", "as", "by", "from", "be", "have",
    "has", "had", "do", "does", "did", "need", "please", "task", "number", "sctask",
    "ritm", "req", "request", "item", "will", "should", "must", "can", "into", "new",
}

_TECH_ID_RE = re.compile(r"\b(?:[A-Z]{2,}[A-Z0-9_-]*|[a-z]+_[a-z0-9_]+|[A-Z]{2,}\d+)\b")

# Lightweight domain query expansion (expanded tokens receive lower weight than exact query terms)
_SYNONYM_MAP: dict[str, list[str]] = {
    "bu": ["business", "unit"],
    "org": ["organization"],
    "coa": ["chart", "accounts"],
    "rpt": ["report", "printing"],
    "report": ["reporting", "output", "document"],
    "toller": ["tolling", "subcontracting"],
    "tolling": ["toller", "external"],
    "uat": ["testing", "acceptance", "scenario"],
    "api": ["integration", "interface", "endpoint"],
    "interface": ["integration", "transfer", "sync"],
    "integration": ["interface", "sync", "payload"],
    "config": ["configuration", "setup"],
    "setup": ["configuration", "maintenance"],
    "sfdc": ["salesforce", "crm"],
    "mdm": ["master", "data"],
    "mapping": ["field", "transformation", "source", "target"],
    "challan": ["delivery", "shipping", "dispatch"],
    "alert": ["notification", "e_alert", "trigger"],
    "refund": ["credit", "reimbursement"],
    "approval": ["approver", "workflow", "threshold"],
    "error": ["exception", "failure", "retry"],
    "exception": ["error", "failure", "handling"],
}

# Dimension triggers for targeted multi-query retrieval
_DIMENSION_SPECS: list[tuple[str, set[str], list[str]]] = [
    (
        "integration",
        {"integration", "interface", "api", "rest", "soap", "sync", "webhook", "payload",
         "imcc", "gcm", "sfdc", "salesforce", "sap", "middleware", "alert", "e_alert", "external"},
        ["integration", "interface", "mapping", "payload", "trigger"],
    ),
    (
        "data_and_mapping",
        {"master", "customer", "supplier", "vendor", "field", "mapping", "table", "column",
         "schema", "coa", "accounts", "attribute", "tax", "lot", "serial", "entity", "data"},
        ["master", "data", "field", "mapping", "table"],
    ),
    (
        "configuration",
        {"setup", "configure", "configuration", "inventory", "organization", "business", "unit",
         "profile", "workflow", "catalog", "role", "permission", "baseline", "site", "fusion", "erp"},
        ["configuration", "setup", "baseline", "organization"],
    ),
    (
        "business_rules",
        {"rule", "approval", "threshold", "limit", "validation", "mandatory", "condition",
         "eligible", "eligibility", "policy", "calculation", "pricing", "discount", "refund", "filter"},
        ["business", "rule", "validation", "approval", "condition"],
    ),
    (
        "reporting_outputs",
        {"report", "reporting", "challan", "print", "printing", "pdf", "dashboard", "extract",
         "document", "notification", "email", "output", "rpt", "otc_rpt_029", "template"},
        ["report", "printing", "output", "document", "template"],
    ),
    (
        "exceptions_dependencies",
        {"error", "exception", "failure", "retry", "fallback", "reject", "dependency",
         "prerequisite", "blocker", "timeout", "rollback"},
        ["exception", "error", "handling", "dependency"],
    ),
    (
        "testing_uat",
        {"uat", "test", "testing", "verify", "acceptance", "scenario", "regression"},
        ["uat", "test", "scenario", "acceptance"],
    ),
]


def _tokenize(text: str) -> List[str]:
    words = re.findall(r"[a-zA-Z0-9_]{2,}", (text or "").lower())
    return [w for w in words if w not in STOPWORDS]


def _bigrams(tokens: List[str]) -> set[str]:
    return {f"{tokens[i]} {tokens[i + 1]}" for i in range(len(tokens) - 1)}


def _extract_tech_ids(text: str) -> set[str]:
    return {m.group(0).lower() for m in _TECH_ID_RE.finditer(text or "") if len(m.group(0)) >= 2}


def _infer_source_type(rel_path: str) -> str:
    low = rel_path.lower()
    if any(k in low for k in ("sop", "policy", "standard", "guideline")):
        return "sop"
    if any(k in low for k in ("fdd", "fs_", "functional", "kdd", "spec", "design")):
        return "specification"
    if any(k in low for k in ("map", "schema", "data", "field")):
        return "mapping"
    if any(k in low for k in ("arch", "integration", "api", "interface")):
        return "architecture"
    return "reference"


class Chunk:
    def __init__(
        self,
        rel_path: str,
        doc_title: str,
        heading: str,
        text: str,
        *,
        chunk_id: str = "",
        source_id: str = "",
        page_number: int | None = None,
        source_type: str = "reference",
        has_table: bool = False,
        has_implementation_signals: bool = False,
    ) -> None:
        self.rel_path = rel_path          # e.g. "Finance SOPs/Refund process.md"
        self.doc_title = doc_title
        self.heading = heading
        self.text = text
        self.chunk_id = chunk_id or f"CHK-{abs(hash((rel_path, heading, text[:64]))) % 1000000:06d}"
        self.source_id = source_id or rel_path
        self.page_number = page_number
        self.source_type = source_type
        self.has_table = has_table
        self.has_implementation_signals = has_implementation_signals
        self.tokens = _tokenize(text)
        self.token_counts: Dict[str, int] = {}
        for t in self.tokens:
            self.token_counts[t] = self.token_counts.get(t, 0) + 1
        self.bigrams = _bigrams(self.tokens)
        self.head_tokens = set(_tokenize(f"{doc_title} {heading} {rel_path}"))
        self.tech_ids = _extract_tech_ids(f"{rel_path} {heading} {text}")

    @property
    def source_tag(self) -> str:
        parts = [self.rel_path]
        if self.page_number is not None and not re.search(
            rf"\b(?:page|slide)\s+{self.page_number}\b", self.heading or "", re.IGNORECASE
        ):
            parts.append(f"Page {self.page_number}")
        if self.heading:
            parts.append(self.heading)
        return " > ".join(parts)

    def to_metadata(self, *, score: float = 0.0, retrieval_query: str = "", dimension: str = "") -> dict[str, Any]:
        return {
            "chunk_id": self.chunk_id,
            "source_document": self.rel_path,
            "source_id": self.source_id,
            "source_type": self.source_type,
            "page_number": self.page_number,
            "section_heading": self.heading,
            "source_tag": self.source_tag,
            "retrieval_query": retrieval_query,
            "retrieval_dimension": dimension,
            "retrieval_score": round(score, 4),
            "has_table": self.has_table,
            "has_implementation_signals": self.has_implementation_signals,
            "char_count": len(self.text),
            "text": self.text,
        }


@dataclass
class RetrievedChunk:
    chunk: Chunk
    score: float
    retrieval_query: str
    retrieval_dimension: str = "general"
    matched_queries: list[str] = field(default_factory=list)


@dataclass
class RetrievalResult:
    queries: list[dict[str, str]]
    retrieved_raw_count: int
    chunks: list[RetrievedChunk]
    formatted_context: str
    warnings: list[str] = field(default_factory=list)

    def to_telemetry(self) -> dict[str, Any]:
        docs = sorted({rc.chunk.rel_path for rc in self.chunks})
        return {
            "query_count": len(self.queries),
            "queries": [f"[{q['dimension']}] {q['query'][:120]}" for q in self.queries],
            "chunks_retrieved_raw": self.retrieved_raw_count,
            "unique_chunks_retained": len(self.chunks),
            "documents_represented_count": len(docs),
            "documents_represented": docs,
            "top_scores": [round(rc.score, 3) for rc in self.chunks[:5]],
            "context_chars": len(self.formatted_context),
            "warnings": list(self.warnings),
        }


class KnowledgeDocument:
    def __init__(self, rel_path: str, location: str, content: str, *, extracted_pages: int | None = None) -> None:
        self.rel_path = rel_path.replace("\\", "/")
        self.location = location                     # local path or gs:// uri
        self.content = content
        self.extracted_pages = extracted_pages
        self.folder = self.rel_path.rsplit("/", 1)[0] if "/" in self.rel_path else ""
        self.doc_id = os.path.splitext(os.path.basename(self.rel_path))[0]
        self.source_type = _infer_source_type(self.rel_path)
        m = re.search(r"^#\s+(.+)$", content, re.MULTILINE)
        self.title = m.group(1).strip() if m else os.path.basename(self.rel_path)
        self.chunks = self._chunk()

    def _chunk(self) -> List[Chunk]:
        doc_chunks: list[DocumentChunk] = chunk_document(
            self.content,
            source_name=self.rel_path,
            source_id=self.location,
            source_type="knowledge_fabric",
            doc_title=self.title,
            max_chunk_chars=config.KNOWLEDGE_CHUNK_SIZE,
        )
        return [
            Chunk(
                rel_path=self.rel_path,
                doc_title=self.title,
                heading=dc.section_heading,
                text=dc.text,
                chunk_id=dc.chunk_id,
                source_id=self.location,
                page_number=dc.page_number,
                source_type=self.source_type,
                has_table=dc.has_table,
                has_implementation_signals=dc.has_implementation_signals,
            )
            for dc in doc_chunks
        ]


def build_retrieval_queries(snow_data: dict[str, Any] | str, max_queries: int | None = None) -> list[dict[str, str]]:
    """Build multiple targeted retrieval queries from complete Request Item context.

    Covers only dimensions relevant to the specific Request Item (never emits irrelevant queries).
    """
    cap = max(1, max_queries or config.KNOWLEDGE_MAX_QUERIES)
    if isinstance(snow_data, str):
        try:
            data = json.loads(snow_data)
        except Exception:  # noqa: BLE001
            text = snow_data.strip()
            return [{"dimension": "core_request", "query": text[:600]}] if text else []
    else:
        data = snow_data or {}

    task = data.get("task") or {}
    ritm = data.get("requested_item") or {}
    variables = data.get("ritm_variables") or []
    journal = data.get("journal") or []
    attachments = data.get("attachments") or []

    # Combine complete Request Item information (no 300-char cutoff)
    core_segments: list[str] = []
    for src in (task, ritm):
        for k in ("short_description", "description", "business_service", "cmdb_ci", "u_project", "cat_item"):
            val = (src.get(k) or "").strip()
            if val and val not in core_segments:
                core_segments.append(val)

    var_segments: list[str] = []
    for v in variables:
        q = (v.get("question") or "").strip()
        a = (v.get("answer") or "").strip()
        if q or a:
            var_segments.append(f"{q} {a}".strip())

    journal_segments: list[str] = []
    for j in journal[-10:]:
        t = (j.get("text") or "").strip()
        if t:
            journal_segments.append(t[:500])

    att_names = [os.path.splitext(a.get("file_name") or "")[0] for a in attachments if a.get("file_name")]

    full_text = "\n".join(core_segments + var_segments + journal_segments + att_names)
    if not full_text.strip():
        return []

    full_tokens = _tokenize(full_text)
    full_token_set = set(full_tokens)
    tech_ids = sorted(_extract_tech_ids(full_text))

    # Build top salient terms (frequency weighted, prioritizing title + variables + tech IDs)
    title_text = " ".join(
        str(x)
        for x in (
            task.get("short_description") or "",
            ritm.get("short_description") or "",
            task.get("u_project") or "",
            task.get("business_service") or "",
        )
        if x
    ).strip()

    # Anchor terms = top distinct tokens from title + technical IDs
    anchor_terms: list[str] = []
    for t in _tokenize(title_text) + tech_ids:
        if t not in anchor_terms:
            anchor_terms.append(t)
        if len(anchor_terms) >= 12:
            break

    # 1. Core business process & functional change query
    core_terms: list[str] = list(anchor_terms)
    for t in _tokenize(" ".join(core_segments[:4] + var_segments[:8])):
        if t not in core_terms:
            core_terms.append(t)
        if len(core_terms) >= 24:
            break
    queries: list[dict[str, str]] = [{"dimension": "core_request", "query": " ".join(core_terms)}]

    # 2. Targeted dimension queries ONLY for dimensions actually mentioned in the Request Item
    anchor_prefix = " ".join(anchor_terms[:8])
    for dim_name, trigger_words, dim_boosters in _DIMENSION_SPECS:
        if len(queries) >= cap:
            break
        matched = sorted(full_token_set & trigger_words)
        if not matched:
            continue
        # Extract local context tokens around matched triggers plus anchors
        q_parts = [anchor_prefix] if anchor_prefix else []
        q_parts.extend(matched[:10])
        for b in dim_boosters:
            if b not in matched:
                q_parts.append(b)
        q_str = " ".join(dict.fromkeys(" ".join(q_parts).split()))
        if q_str and all(existing["query"] != q_str for existing in queries):
            queries.append({"dimension": dim_name, "query": q_str})

    # 3. If technical identifiers or attachment names exist and room remains, add a targeted identifier query
    if len(queries) < cap and (tech_ids or att_names):
        id_parts = tech_ids[:10] + _tokenize(" ".join(att_names[:5]))[:8]
        id_query = " ".join(dict.fromkeys(id_parts))
        if id_query and all(existing["query"] != id_query for existing in queries):
            queries.append({"dimension": "identifiers_and_references", "query": id_query})

    return queries[:cap]


class KnowledgeFabric:
    def __init__(self) -> None:
        self._documents: List[KnowledgeDocument] = []
        self._chunks: List[Chunk] = []
        self._df: Dict[str, int] = {}
        self._avg_len: float = 1.0
        self._load_warnings: List[str] = []
        self._loaded = False

    # ---------------- loading ----------------
    @staticmethod
    def _skip(rel_path: str) -> bool:
        parts = rel_path.replace("\\", "/").split("/")
        if any(p.startswith(".") for p in parts):
            return True
        return "_samples" in parts and not config.KNOWLEDGE_INCLUDE_SAMPLES

    def _add(
        self,
        rel_path: str,
        location: str,
        text: str,
        seen: set,
        *,
        extracted_pages: int | None = None,
    ) -> None:
        key = rel_path.replace("\\", "/")
        if key in seen or not text.strip():
            return
        seen.add(key)
        self._documents.append(KnowledgeDocument(rel_path, location, text, extracted_pages=extracted_pages))

    def load_documents(self) -> None:
        """Loads documents from the local folder and (if configured) the GCS bucket."""
        self._documents.clear()
        self._load_warnings.clear()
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
                            ext = extract_document(filename, "", f.read())
                        if ext.status in ("extracted", "partial") and ext.text.strip():
                            self._add(rel, full, ext.text, seen, extracted_pages=ext.extracted_pages)
                        for w in ext.warnings:
                            self._load_warnings.append(f"[KB:{rel}] {w}")
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("[KnowledgeFabric] Failed reading %s: %s", full, exc)
                        self._load_warnings.append(f"[KB:{rel}] Read error: {exc}")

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
                    ext = extract_document(os.path.basename(rel), blob.content_type or "", blob.download_as_bytes())
                    if ext.status in ("extracted", "partial") and ext.text.strip():
                        self._add(
                            rel,
                            f"gs://{config.KNOWLEDGE_GCS_BUCKET}/{blob.name}",
                            ext.text,
                            seen,
                            extracted_pages=ext.extracted_pages,
                        )
                    for w in ext.warnings:
                        self._load_warnings.append(f"[KB:gcs/{rel}] {w}")
            except Exception as exc:  # noqa: BLE001
                logger.warning("[KnowledgeFabric] GCS bucket load error: %s", exc)
                self._load_warnings.append(f"[KB:gcs] Bucket load error: {exc}")

        self._chunks = [c for d in self._documents for c in d.chunks]
        self._df = {}
        total_len = 0
        for c in self._chunks:
            total_len += len(c.tokens)
            for t in set(c.tokens) | c.head_tokens:
                self._df[t] = self._df.get(t, 0) + 1
        self._avg_len = total_len / max(1, len(self._chunks))
        self._loaded = True
        logger.info("[KnowledgeFabric] Indexed %d documents / %d chunks", len(self._documents), len(self._chunks))
        if not self._documents:
            logger.warning(
                "[KnowledgeFabric] No documents found (local=%s, bucket=%s). The FDD will rely on the ticket only.",
                base_dir, config.KNOWLEDGE_GCS_BUCKET or "-",
            )

    # ---------------- search & scoring ----------------
    @staticmethod
    def _expand_query(tokens: List[str]) -> Dict[str, float]:
        """Return weighted query term map (exact tokens = 1.0, domain expansions = 0.55)."""
        weights: Dict[str, float] = {}
        for t in tokens:
            weights[t] = 1.0
        for t in list(tokens):
            for syn in _SYNONYM_MAP.get(t, ()):
                if syn not in weights:
                    weights[syn] = 0.55
        return weights

    def search_chunks(self, query: str, folder: str = "all", top_k: int = 6) -> List[Tuple[Chunk, float]]:
        if not self._loaded:
            self.load_documents()
        q_tokens = _tokenize(query)
        if not q_tokens or not self._chunks:
            return []

        weighted_q = self._expand_query(q_tokens)
        q_bigrams = _bigrams(q_tokens)
        q_tech_ids = _extract_tech_ids(query)
        n = len(self._chunks)
        k1, b = 1.2, 0.75
        folder_l = (folder or "all").lower().strip()
        source_type_boost = {"specification": 1.08, "mapping": 1.1, "sop": 1.06, "architecture": 1.06, "reference": 1.0}

        scored: List[Tuple[Chunk, float]] = []
        for c in self._chunks:
            if folder_l != "all" and folder_l not in c.rel_path.lower():
                continue

            dl = len(c.tokens) or 1
            lexical = 0.0
            exact_hits = 0

            for term, q_weight in weighted_q.items():
                df = self._df.get(term, 0)
                idf = math.log(1.0 + (n - df + 0.5) / (df + 0.5))
                tf = c.token_counts.get(term, 0)
                if tf:
                    bm25 = idf * ((tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * dl / max(1.0, self._avg_len))))
                    lexical += bm25 * q_weight
                    if q_weight >= 1.0:
                        exact_hits += 1
                if term in c.head_tokens:
                    lexical += idf * 2.0 * q_weight
                    if q_weight >= 1.0:
                        exact_hits += 1

            # Technical identifier exact match bonus (e.g. OTC_RPT_029, u_approval_level, IMCC)
            tech_hits = len(c.tech_ids & q_tech_ids)
            if tech_hits:
                lexical += tech_hits * 3.5

            if lexical <= 0:
                continue

            # Exact adjacent phrase / bigram match bonus
            phrase_hits = len(c.bigrams & q_bigrams)
            score = lexical + phrase_hits * 1.4

            # Implementation-density signal (only added after genuine lexical relevance)
            if c.has_table:
                score += 0.9
            if c.has_implementation_signals:
                score += 0.45

            # Mild preference for chunks matching multiple distinct query terms
            if exact_hits >= 2:
                score *= 1.0 + min(0.35, (exact_hits - 1) * 0.08)

            score *= source_type_boost.get(c.source_type, 1.0)
            scored.append((c, round(score, 4)))

        scored.sort(key=lambda x: x[1], reverse=True)
        if scored:
            cutoff = scored[0][1] * 0.4  # drop weak matches (e.g. only a single noisy token overlap)
            scored = [x for x in scored if x[1] >= cutoff]
        return scored[:top_k]

    def search_multi_query(
        self,
        queries: list[dict[str, str]],
        *,
        folder: str = "all",
        top_k: int | None = None,
        max_chars: int | None = None,
    ) -> RetrievalResult:
        """Run multiple targeted queries, fuse and deduplicate chunks, preserve provenance."""
        if not self._loaded:
            self.load_documents()
        limit_k = top_k or config.KNOWLEDGE_MAX_CHUNKS
        limit_chars = max_chars or config.KNOWLEDGE_MAX_CONTEXT_CHARS

        if not queries or not self._chunks:
            return RetrievalResult(
                queries=queries,
                retrieved_raw_count=0,
                chunks=[],
                formatted_context="",
                warnings=list(self._load_warnings),
            )

        per_query_k = max(4, min(8, limit_k))
        raw_count = 0
        # Deduplicate by chunk_id while fusing Reciprocal Rank + best normalized score
        fused: Dict[str, dict[str, Any]] = {}

        for qobj in queries:
            dim = qobj.get("dimension") or "general"
            qstr = qobj.get("query") or ""
            hits = self.search_chunks(qstr, folder=folder, top_k=per_query_k)
            raw_count += len(hits)
            if not hits:
                continue
            top_score = hits[0][1] or 1.0
            for rank, (chunk, score) in enumerate(hits, 1):
                norm_score = score / top_score
                rrf = 1.0 / (25.0 + rank)
                entry = fused.get(chunk.chunk_id)
                if entry is None:
                    fused[chunk.chunk_id] = {
                        "chunk": chunk,
                        "best_score": score,
                        "rrf_sum": rrf,
                        "norm_sum": norm_score,
                        "best_query": qstr,
                        "best_dim": dim,
                        "matched_queries": [f"[{dim}] {qstr}"],
                    }
                else:
                    entry["rrf_sum"] += rrf
                    entry["norm_sum"] += norm_score
                    entry["matched_queries"].append(f"[{dim}] {qstr}")
                    if score > entry["best_score"]:
                        entry["best_score"] = score
                        entry["best_query"] = qstr
                        entry["best_dim"] = dim

        ranked: list[RetrievedChunk] = []
        for entry in fused.values():
            # Combined relevance: raw BM25 strength + multi-dimension consensus
            multi_hit_bonus = 1.0 + 0.15 * (len(entry["matched_queries"]) - 1)
            combined = (entry["best_score"] * 0.75 + entry["norm_sum"] * 2.5 + entry["rrf_sum"] * 20.0) * multi_hit_bonus
            ranked.append(
                RetrievedChunk(
                    chunk=entry["chunk"],
                    score=round(combined, 4),
                    retrieval_query=entry["best_query"],
                    retrieval_dimension=entry["best_dim"],
                    matched_queries=entry["matched_queries"],
                )
            )

        ranked.sort(key=lambda rc: rc.score, reverse=True)
        selected = ranked[:limit_k]

        # Format within character budget and retain only chunks that actually fit
        formatted_blocks: list[str] = []
        retained_chunks: list[RetrievedChunk] = []
        used = 0
        for rc in selected:
            block = self.format_single_chunk(rc.chunk, score=rc.score, dimension=rc.retrieval_dimension)
            if used + len(block) > limit_chars and formatted_blocks:
                break
            formatted_blocks.append(block)
            retained_chunks.append(rc)
            used += len(block)

        warnings = list(self._load_warnings)
        if len(retained_chunks) < len(selected):
            warnings.append(
                f"Knowledge Fabric context budget ({limit_chars} chars) capped retained chunks "
                f"at {len(retained_chunks)}/{len(selected)}."
            )

        formatted = "\n".join(formatted_blocks)
        if formatted:
            formatted = "=== COMPANY KNOWLEDGE (cite using the [SOURCE: ...] tags) ===\n" + formatted

        return RetrievalResult(
            queries=queries,
            retrieved_raw_count=raw_count,
            chunks=retained_chunks,
            formatted_context=formatted,
            warnings=warnings,
        )

    @staticmethod
    def format_single_chunk(c: Chunk, *, score: float | None = None, dimension: str = "") -> str:
        meta_parts = [f"Chunk: {c.chunk_id}"]
        if c.page_number is not None:
            meta_parts.append(f"Page: {c.page_number}")
        if dimension:
            meta_parts.append(f"Dim: {dimension}")
        if score is not None:
            meta_parts.append(f"Score: {score:.2f}")
        meta_str = " | ".join(meta_parts)
        return f"[SOURCE: {c.source_tag}] [{meta_str}]\n{c.text}\n"

    def format_chunks(self, results: List[Tuple[Chunk, float]], max_chars: int) -> str:
        out, used = [], 0
        for c, score in results:
            block = self.format_single_chunk(c, score=score)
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
    file/section, page number, and chunk ID. Use it to find company-specific rules,
    system/table/field names, mappings, standards and procedures.

    Args:
        query: Topic to search, e.g. 'refund approval workflow', 'customer table fields'.
        category: 'all' (default) or a folder/file name fragment to restrict the search.

    Returns:
        Relevant sections, each prefixed with [SOURCE: folder/file > section].
    """
    if not config.ENABLE_KNOWLEDGE_FABRIC:
        return "Knowledge Fabric is disabled."
    fabric = get_knowledge_fabric()
    results = fabric.search_chunks(query, folder=category, top_k=6)
    if not results:
        return f"No company documents matched '{query}'. Mark unknown details as TBC; do not invent them."
    return fabric.format_chunks(results, max_chars=7500)


def get_relevant_knowledge_context(task_text: str, top_k: Optional[int] = None) -> str:
    """Pre-fetches the most relevant company document sections for a plain text query."""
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


def retrieve_knowledge_for_ticket(
    snow_data: dict[str, Any] | str,
    *,
    top_k: Optional[int] = None,
    max_chars: Optional[int] = None,
    task_number: str = "",
) -> RetrievalResult:
    """Multi-query targeted Knowledge Fabric retrieval for a complete ServiceNow ticket."""
    if not config.ENABLE_KNOWLEDGE_FABRIC:
        return RetrievalResult(queries=[], retrieved_raw_count=0, chunks=[], formatted_context="")
    try:
        fabric = get_knowledge_fabric()
        queries = build_retrieval_queries(snow_data)
        res = fabric.search_multi_query(queries, top_k=top_k, max_chars=max_chars)
        log_stage_metrics(
            logger,
            "KnowledgeFabric",
            {"task_number": task_number, **res.to_telemetry()},
        )
        return res
    except Exception as exc:  # noqa: BLE001
        logger.warning("[KnowledgeFabric] Multi-query retrieval failed: %s", exc)
        return RetrievalResult(
            queries=[],
            retrieved_raw_count=0,
            chunks=[],
            formatted_context="",
            warnings=[f"Knowledge Fabric retrieval error: {exc}"],
        )
