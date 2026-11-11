"""Unit tests for the Knowledge Fabric engine and Google Drive restricted access handling."""

import os
from unittest.mock import MagicMock, patch

from fdd_agent.tools.google_drive import read_google_drive_file
from fdd_agent.tools.knowledge_fabric import (
    KnowledgeFabric,
    get_knowledge_fabric,
    get_relevant_knowledge_context,
    search_knowledge_fabric,
)


def test_knowledge_fabric_loads_sample_docs():
    fabric = KnowledgeFabric()
    fabric.load_documents()

    assert len(fabric._documents) >= 4
    categories = {doc.category for doc in fabric._documents}
    assert "sop" in categories
    assert "reference_fdd" in categories

    doc_ids = [doc.doc_id for doc in fabric._documents]
    assert any("sop_servicenow_reporting" in d for d in doc_ids)
    assert any("sop_system_integration" in d for d in doc_ids)
    assert any("fdd_reference_sales_reporting" in d for d in doc_ids)
    assert any("fdd_reference_api_data_sync" in d for d in doc_ids)


def test_knowledge_fabric_search_reporting():
    fabric = get_knowledge_fabric()
    results = fabric.search("sales report region dropdown filter", category="all", top_k=2)

    assert len(results) > 0
    top_doc, score = results[0]
    assert score > 0
    # Top results should be reporting SOP or reporting reference FDD
    assert "reporting" in top_doc.doc_id or "sales" in top_doc.doc_id


def test_knowledge_fabric_search_integration():
    fabric = get_knowledge_fabric()
    results = fabric.search("customer account rest sync idempotency", category="all", top_k=2)

    assert len(results) > 0
    top_doc, score = results[0]
    assert score > 0
    assert "integration" in top_doc.doc_id or "api" in top_doc.doc_id


def test_search_knowledge_fabric_tool():
    formatted = search_knowledge_fabric("prompt filter dropdown")
    assert "Knowledge Fabric Search Results" in formatted
    assert "SOP-REP-001" in formatted or "Reporting" in formatted


def test_get_relevant_knowledge_context():
    task_text = "SCTASK0012345 Add region prompt to Sales Report"
    context = get_relevant_knowledge_context(task_text, top_k=2)

    assert "=== KNOWLEDGE FABRIC (STANDARDS & REFERENCE DOCS) ===" in context
    assert "SOP-REP-001" in context or "Sales Reporting" in context


def test_drive_tool_handles_permission_error_gracefully():
    # Mock Google Drive service throwing 403 Forbidden / viewer access permission error
    mock_http = MagicMock()
    with patch.dict("sys.modules", {"googleapiclient": MagicMock(), "googleapiclient.http": mock_http}):
        with patch("fdd_agent.tools.google_drive._service") as mock_service:
            mock_svc = MagicMock()
            mock_svc.files().get().execute.side_effect = Exception("HttpError 403: The caller does not have permission")
            mock_service.return_value = mock_svc

            result = read_google_drive_file("https://drive.google.com/file/d/1234567890abcdef1234567890abcdef/view")
            assert result["status"] == "restricted_access"
            assert "viewer permissions" in result["error_message"].lower()
            assert "knowledge fabric" in result["error_message"].lower()

