from __future__ import annotations

import base64
import io
import zipfile
from xml.sax.saxutils import escape

from docx import Document
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

_PML = "http://schemas.openxmlformats.org/presentationml/2006/main"
_DRAWING = "http://schemas.openxmlformats.org/drawingml/2006/main"
_DOCUMENT_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE_REL = "http://schemas.openxmlformats.org/package/2006/relationships"


def _text_shape(text: str, shape_id: int = 2) -> str:
    paragraphs = "".join(
        f"<a:p><a:r><a:t>{escape(line)}</a:t></a:r></a:p>"
        for line in text.split("\n")
    )
    return (
        f'<p:sp><p:nvSpPr><p:cNvPr id="{shape_id}" name="Text {shape_id}"/>'
        '<p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr><p:spPr/>'
        f'<p:txBody><a:bodyPr/><a:lstStyle/>{paragraphs}</p:txBody></p:sp>'
    )


def _table_shape(rows: list[list[str]]) -> str:
    body: list[str] = []
    for row in rows:
        cells = "".join(
            '<a:tc><a:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r>'
            f'<a:t>{escape(cell)}</a:t></a:r></a:p></a:txBody></a:tc>'
            for cell in row
        )
        body.append(f"<a:tr>{cells}</a:tr>")
    return (
        '<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="90" name="Table"/>'
        '<p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr><p:xfrm/>'
        '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/'
        'drawingml/2006/table"><a:tbl><a:tblPr/><a:tblGrid/>'
        f'{"".join(body)}</a:tbl></a:graphicData></a:graphic></p:graphicFrame>'
    )


def _slide(*shapes: str) -> str:
    return (
        f'<p:sld xmlns:a="{_DRAWING}" xmlns:r="{_DOCUMENT_REL}" xmlns:p="{_PML}">'
        '<p:cSld><p:spTree><p:nvGrpSpPr/><p:grpSpPr/>'
        f'{"".join(shapes)}</p:spTree></p:cSld><p:clrMapOvr><a:overrideClrMapping/>'
        '</p:clrMapOvr></p:sld>'
    )


def _pptx_bytes(
    slides: list[str],
    *,
    order: list[int] | None = None,
    external_slide: bool = False,
) -> bytes:
    order = list(range(len(slides))) if order is None else order
    assert sorted(order) == list(range(len(slides)))
    overrides = "".join(
        f'<Override PartName="/ppt/slides/slide{index + 1}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.'
        'presentationml.slide+xml"/>'
        for index in range(len(slides))
    )
    content_types = (
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/ppt/presentation.xml" ContentType="application/'
        'vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
        f'{overrides}</Types>'
    )
    identifiers = "".join(
        f'<p:sldId id="{256 + position}" r:id="rId{position + 1}"/>'
        for position in range(len(order))
    )
    presentation = (
        f'<p:presentation xmlns:a="{_DRAWING}" xmlns:r="{_DOCUMENT_REL}" '
        f'xmlns:p="{_PML}"><p:sldIdLst>{identifiers}</p:sldIdLst></p:presentation>'
    )
    relationships: list[str] = []
    for position, slide_index in enumerate(order):
        external = external_slide and position == 0
        target = "https://example.invalid/slide.xml" if external else f"slides/slide{slide_index + 1}.xml"
        mode = ' TargetMode="External"' if external else ""
        relationships.append(
            f'<Relationship Id="rId{position + 1}" Type="{_DOCUMENT_REL}/slide" '
            f'Target="{target}"{mode}/>'
        )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr(
            "_rels/.rels",
            f'<Relationships xmlns="{_PACKAGE_REL}"><Relationship Id="rId1" '
            f'Type="{_DOCUMENT_REL}/officeDocument" Target="ppt/presentation.xml"/>'
            '</Relationships>',
        )
        archive.writestr("ppt/presentation.xml", presentation)
        archive.writestr(
            "ppt/_rels/presentation.xml.rels",
            f'<Relationships xmlns="{_PACKAGE_REL}">{"".join(relationships)}</Relationships>',
        )
        for index, slide in enumerate(slides, start=1):
            archive.writestr(f"ppt/slides/slide{index}.xml", slide)
    return buffer.getvalue()


def _ingest_pptx(client: TestClient, raw: bytes, filename: str = "briefing.pptx"):
    return client.post("/api/knowledge/documents", json={
        "filename": filename,
        "content_base64": base64.b64encode(raw).decode("ascii"),
    })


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
    raw = _pptx_bytes([_slide(_text_shape("aurora prism slide indexed locally"))])
    response = _ingest_pptx(client, raw)
    assert response.status_code == 201, response.text
    document_id = response.json()["document"]["id"]
    matches = client.get("/api/memories", params={"query": "aurora prism"}).json()["memories"]
    assert any(item["source"].startswith(f"doc:{document_id}:") for item in matches)
    assert client.delete(f"/api/knowledge/documents/{document_id}").status_code == 200


def test_pptx_preserves_presentation_order_and_extracts_tables(client: TestClient) -> None:
    raw = _pptx_bytes(
        [
            _slide(
                _text_shape("numeric second"),
                _table_shape([["alpha", "beta"], ["gamma", "delta"]]),
            ),
            _slide(_text_shape("presentation first\nwith second paragraph")),
        ],
        order=[1, 0],
    )
    response = _ingest_pptx(client, raw, "ordered.pptx")
    assert response.status_code == 201, response.text
    document_id = response.json()["document"]["id"]
    detail = client.get(f"/api/knowledge/documents/{document_id}")
    assert detail.status_code == 200, detail.text
    content = "\n".join(item["content"] for item in detail.json()["document"]["items"])
    assert "Slide 1: presentation first\nwith second paragraph" in content
    assert "Slide 2: numeric second" in content
    assert "alpha | beta" in content and "gamma | delta" in content
    assert content.index("presentation first") < content.index("numeric second")


def test_pptx_slide_limit_is_enforced_before_slide_parsing(client: TestClient) -> None:
    raw = _pptx_bytes([
        _slide(_text_shape(f"slide {index}", shape_id=index + 2))
        for index in range(201)
    ])
    response = _ingest_pptx(client, raw, "too-many.pptx")
    assert response.status_code == 413, response.text
    assert response.json()["detail"] == "Presentations are limited to 200 slides."


def test_pptx_external_slide_relationship_is_rejected(client: TestClient) -> None:
    raw = _pptx_bytes(
        [_slide(_text_shape("must not be fetched"))],
        external_slide=True,
    )
    response = _ingest_pptx(client, raw, "external.pptx")
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "Could not safely extract text from this document."


def test_pptx_dtd_is_rejected(client: TestClient) -> None:
    slide = _slide(_text_shape("entity test")).replace(
        "<p:sld ",
        '<!DOCTYPE p:sld [<!ENTITY hidden "secret">]><p:sld ',
        1,
    )
    response = _ingest_pptx(client, _pptx_bytes([slide]), "doctype.pptx")
    assert response.status_code == 400, response.text


def test_pptx_zip_bomb_is_rejected_before_xml_expansion(client: TestClient) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "content types")
        archive.writestr("ppt/presentation.xml", "x" * 10_100_000)
    response = _ingest_pptx(client, buffer.getvalue(), "compressed.pptx")
    assert response.status_code == 413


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
