from __future__ import annotations

import base64
import io
import zipfile

from docx import Document
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from pptx import Presentation
from pptx.util import Inches


def test_text_document_ingest_search_and_delete(client: TestClient) -> None:
    text = (
        "Ultron local knowledge ingestion supports selected text files.\n\n"
        "This paragraph contains the special quasar observatory phrase for search.\n\n"
        "The indexed text is stored as local chunks and can be removed by document."
    )
    response = client.post("/api/knowledge/documents", json={
        "filename": "../private/observatory-notes.md",
        "text": text,
    })
    assert response.status_code == 201, response.text
    document = response.json()["document"]
    assert document["filename"] == "observatory-notes.md"
    assert document["chunks"] >= 1

    listing = client.get("/api/knowledge/documents").json()["documents"]
    found = next(item for item in listing if item["id"] == document["id"])
    assert found["filename"] == "observatory-notes.md"
    assert found["chunks"] == document["chunks"]

    recalled = client.get("/api/memories", params={"query": "quasar observatory"}).json()["memories"]
    assert any("quasar observatory" in item["content"] for item in recalled)
    assert all(item["source"].startswith(f"doc:{document['id']}:") for item in recalled)

    deleted = client.delete(f"/api/knowledge/documents/{document['id']}")
    assert deleted.status_code == 200
    assert deleted.json()["chunks"] == document["chunks"]
    assert not any(item["id"] == document["id"] for item in client.get("/api/knowledge/documents").json()["documents"])
    assert not any("quasar observatory" in item["content"] for item in client.get("/api/memories", params={"query": "quasar observatory"}).json()["memories"])


def test_docx_is_extracted_locally_for_search(client: TestClient) -> None:
    buffer = io.BytesIO()
    document = Document()
    document.add_heading("Local DOCX test", level=1)
    document.add_paragraph("The rare heliotrope greenhouse keyword is searchable after ingestion.")
    document.save(buffer)
    response = client.post("/api/knowledge/documents", json={
        "filename": "greenhouse.docx",
        "content_base64": base64.b64encode(buffer.getvalue()).decode("ascii"),
    })
    assert response.status_code == 201, response.text
    document_id = response.json()["document"]["id"]
    matches = client.get("/api/memories", params={"query": "heliotrope greenhouse"}).json()["memories"]
    assert any(item["source"].startswith(f"doc:{document_id}:") for item in matches)
    assert client.delete(f"/api/knowledge/documents/{document_id}").status_code == 200


def test_pdf_text_is_extracted_locally_for_search(client: TestClient) -> None:
    buffer = io.BytesIO()
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font_ref = writer._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    }))
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})
    })
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 72 720 Td (nebula sentinel searchable pdf) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    writer.write(buffer)
    response = client.post("/api/knowledge/documents", json={
        "filename": "report.pdf",
        "content_base64": base64.b64encode(buffer.getvalue()).decode("ascii"),
    })
    assert response.status_code == 201, response.text
    document_id = response.json()["document"]["id"]
    matches = client.get("/api/memories", params={"query": "nebula sentinel"}).json()["memories"]
    assert any(item["source"].startswith(f"doc:{document_id}:") for item in matches)
    assert client.delete(f"/api/knowledge/documents/{document_id}").status_code == 200


def test_pptx_slide_text_is_extracted_locally(client: TestClient) -> None:
    buffer = io.BytesIO()
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    textbox = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(5), Inches(1))
    textbox.text_frame.text = "aurora prism slide indexed locally"
    presentation.save(buffer)
    response = client.post("/api/knowledge/documents", json={
        "filename": "briefing.pptx",
        "content_base64": base64.b64encode(buffer.getvalue()).decode("ascii"),
    })
    assert response.status_code == 201, response.text
    document_id = response.json()["document"]["id"]
    matches = client.get("/api/memories", params={"query": "aurora prism"}).json()["memories"]
    assert any(item["source"].startswith(f"doc:{document_id}:") for item in matches)
    assert client.delete(f"/api/knowledge/documents/{document_id}").status_code == 200


def test_docx_zip_bomb_is_rejected_before_xml_expansion(client: TestClient) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "content types")
        archive.writestr("word/document.xml", "x" * 10_100_000)
    response = client.post("/api/knowledge/documents", json={
        "filename": "compressed.docx",
        "content_base64": base64.b64encode(buffer.getvalue()).decode("ascii"),
    })
    assert response.status_code == 413


def test_binary_ingest_rejects_invalid_base64(client: TestClient) -> None:
    response = client.post("/api/knowledge/documents", json={
        "filename": "bad.pdf", "content_base64": "not-base64!",
    })
    assert response.status_code == 400


def test_document_ingest_rejects_non_text_extensions(client: TestClient) -> None:
    response = client.post("/api/knowledge/documents", json={
        "filename": "payload.exe",
        "text": "not executable, but unsupported as a document type",
    })
    assert response.status_code == 415


def test_document_delete_validates_identifier(client: TestClient) -> None:
    assert client.delete("/api/knowledge/documents/not-a-valid-id").status_code == 400
