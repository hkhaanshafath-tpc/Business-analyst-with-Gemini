"""Tests for the Knowledge Fabric (chunked retrieval, local + GCS folders) and Drive handling."""

import os
from unittest.mock import MagicMock, patch

import pytest

from fdd_agent import config
from fdd_agent.tools import knowledge_fabric as kf
from fdd_agent.tools.google_drive import read_google_drive_file


@pytest.fixture()
def company_docs(tmp_path, monkeypatch):
    """A tiny 'company' knowledge folder shaped like a synced Drive folder."""
    folder = tmp_path / "Finance SOPs"
    folder.mkdir()
    (folder / "Refund process.md").write_text(
        "# Refund process\n\n## Approval limits\nRefunds above 5000 EUR need Finance Director approval "
        "in table u_refund_request, field u_approval_level.\n\n## Posting\nPost refunds to SAP via the "
        "REFUND_POST integration.\n",
        encoding="utf-8",
    )
    (folder / "Onboarding guide.md").write_text(
        "# Onboarding guide\n\n## Laptop request\nNew joiners get a laptop through catalog item LAPTOP_STD.\n",
        encoding="utf-8",
    )
    samples = tmp_path / "_samples"
    samples.mkdir()
    (samples / "demo.md").write_text("# Demo\n\nrefund demo sample text about approval limits\n", encoding="utf-8")

    monkeypatch.setattr(config, "KNOWLEDGE_BASE_DIR", str(tmp_path))
    monkeypatch.setattr(config, "KNOWLEDGE_GCS_BUCKET", "")
    monkeypatch.setattr(config, "KNOWLEDGE_INCLUDE_SAMPLES", False)
    monkeypatch.setattr(kf, "_fabric", None)
    yield tmp_path
    monkeypatch.setattr(kf, "_fabric", None)


def test_loads_company_docs_and_ignores_samples(company_docs):
    fabric = kf.get_knowledge_fabric(reload=True)
    paths = sorted(d.rel_path for d in fabric._documents)
    assert paths == ["Finance SOPs/Onboarding guide.md", "Finance SOPs/Refund process.md"]


def test_samples_included_only_when_enabled(company_docs, monkeypatch):
    monkeypatch.setattr(config, "KNOWLEDGE_INCLUDE_SAMPLES", True)
    fabric = kf.get_knowledge_fabric(reload=True)
    assert any(d.rel_path.startswith("_samples/") for d in fabric._documents)


def test_search_returns_relevant_section_with_provenance(company_docs):
    out = kf.search_knowledge_fabric("refund approval limit Finance Director")
    assert "[SOURCE: Finance SOPs/Refund process.md > Approval limits]" in out
    assert "u_approval_level" in out
    assert "LAPTOP_STD" not in out


def test_context_prefetch_is_tagged_and_empty_when_no_match(company_docs):
    ctx = kf.get_relevant_knowledge_context("refund approval over 5000 EUR")
    assert "[SOURCE:" in ctx and "Refund process.md" in ctx
    assert kf.get_relevant_knowledge_context("zzzz qqqq") == ""


def test_folder_filter(company_docs):
    out = kf.search_knowledge_fabric("laptop", category="Onboarding")
    assert "LAPTOP_STD" in out
    assert "No company documents" in kf.search_knowledge_fabric("laptop", category="Refund")


def test_gcs_documents_are_merged(company_docs, monkeypatch):
    monkeypatch.setattr(config, "KNOWLEDGE_GCS_BUCKET", "my-bucket")
    blob = MagicMock()
    blob.name = "knowledge_fabric/Architecture/CRM overview.md"
    blob.content_type = "text/markdown"
    blob.download_as_bytes.return_value = b"# CRM overview\n\n## Accounts\nAccount.Region is stored in table crm_account.\n"
    fake_bucket = MagicMock()
    fake_bucket.list_blobs.return_value = [blob]
    fake_storage = MagicMock()
    fake_storage.Client.return_value.bucket.return_value = fake_bucket
    with patch.dict("sys.modules", {"google.cloud": MagicMock(storage=fake_storage),
                                    "google.cloud.storage": fake_storage}):
        fabric = kf.get_knowledge_fabric(reload=True)
    paths = [d.rel_path for d in fabric._documents]
    assert "Architecture/CRM overview.md" in paths
    assert "Finance SOPs/Refund process.md" in paths


def test_drive_tool_handles_permission_error_gracefully():
    mock_http = MagicMock()
    with patch.dict("sys.modules", {"googleapiclient": MagicMock(), "googleapiclient.http": mock_http}):
        with patch("fdd_agent.tools.google_drive._service") as mock_service:
            mock_svc = MagicMock()
            mock_svc.files().get().execute.side_effect = Exception("HttpError 403: The caller does not have permission")
            mock_service.return_value = mock_svc
            result = read_google_drive_file("https://drive.google.com/file/d/1234567890abcdef1234567890abcdef/view")
            assert result["status"] == "restricted_access"
            assert "viewer permissions" in result["error_message"].lower()


def test_extract_text_from_pptx():
    import io
    import zipfile
    from fdd_agent.tools.extract import extract_text

    # Build a minimal synthetic PPTX zip archive in-memory
    slide_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        '<p:cSld><p:spTree>'
        '<p:sp><p:txBody>'
        '<a:p><a:r><a:t>Enterprise Architecture Roadmap</a:t></a:r></a:p>'
        '<a:p><a:r><a:t>System sync via REST integration</a:t></a:r></a:p>'
        '</p:txBody></p:sp>'
        '</p:spTree></p:cSld></p:sld>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("ppt/slides/slide1.xml", slide_xml)

    text, status = extract_text("roadmap.pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation", buf.getvalue())
    assert status == "ok"
    assert "Enterprise Architecture Roadmap" in text
    assert "System sync via REST integration" in text

