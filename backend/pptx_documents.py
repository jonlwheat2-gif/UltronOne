"""Bounded PPTX text extraction using only the Python standard library.

This replaces the narrow python-pptx text/table walk, which pulled Pillow into
the runtime dependency set. It preserves presentation order, direct text shapes,
and table rows without executing relationships or retaining the source binary.
"""
from __future__ import annotations

import posixpath
import zipfile
import xml.etree.ElementTree as ET

MAX_SLIDES = 200
MAX_XML_BYTES = 10_000_000

_PML = "http://schemas.openxmlformats.org/presentationml/2006/main"
_DRAWING = "http://schemas.openxmlformats.org/drawingml/2006/main"
_DOCUMENT_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_NS = {"p": _PML, "a": _DRAWING}
_P_SP = f"{{{_PML}}}sp"
_P_CONNECTION = f"{{{_PML}}}cxnSp"
_P_GRAPHIC_FRAME = f"{{{_PML}}}graphicFrame"
_A_TEXT = f"{{{_DRAWING}}}t"
_A_BREAK = f"{{{_DRAWING}}}br"
_A_TAB = f"{{{_DRAWING}}}tab"


class PresentationLimitError(ValueError):
    """A validated presentation exceeds the route's explicit slide limit."""


def _parts(archive: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    parts: dict[str, zipfile.ZipInfo] = {}
    for info in archive.infolist():
        if info.filename in parts:
            raise ValueError("The presentation contains duplicate package parts.")
        parts[info.filename] = info
    return parts


def _xml(
    archive: zipfile.ZipFile,
    parts: dict[str, zipfile.ZipInfo],
    name: str,
) -> ET.Element:
    info = parts.get(name)
    if info is None or info.file_size > MAX_XML_BYTES:
        raise ValueError("The presentation has a missing or excessive XML part.")
    raw = archive.read(info)
    # OOXML does not need DTDs. Rejecting them avoids entity expansion and makes
    # it explicit that external identifiers are never resolved by this reader.
    if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
        raise ValueError("The presentation contains a forbidden XML declaration.")
    return ET.fromstring(raw)


def _slide_path(target: str) -> str:
    if not target or "\\" in target or "\x00" in target:
        raise ValueError("The presentation has an invalid slide relationship.")
    if target.startswith("/"):
        path = posixpath.normpath(target.lstrip("/"))
    else:
        path = posixpath.normpath(posixpath.join("ppt", target))
    if not path.startswith("ppt/slides/") or not path.endswith(".xml"):
        raise ValueError("The presentation slide relationship is outside the slide parts.")
    return path


def _slide_paths(
    archive: zipfile.ZipFile,
    parts: dict[str, zipfile.ZipInfo],
) -> list[str]:
    presentation = _xml(archive, parts, "ppt/presentation.xml")
    relationships = _xml(archive, parts, "ppt/_rels/presentation.xml.rels")
    targets: dict[str, str] = {}
    for relationship in relationships.findall(f"{{{_PACKAGE_REL}}}Relationship"):
        if not relationship.get("Type", "").endswith("/slide"):
            continue
        identifier = relationship.get("Id") or ""
        target = relationship.get("Target") or ""
        if (
            not identifier
            or not target
            or identifier in targets
            or (relationship.get("TargetMode") or "").lower() == "external"
        ):
            raise ValueError("The presentation has an unsafe slide relationship.")
        targets[identifier] = target

    identifiers = presentation.findall("./p:sldIdLst/p:sldId", _NS)
    if len(identifiers) > MAX_SLIDES:
        raise PresentationLimitError("Presentations are limited to 200 slides.")
    paths: list[str] = []
    seen: set[str] = set()
    for identifier in identifiers:
        relationship_id = identifier.get(f"{{{_DOCUMENT_REL}}}id") or ""
        target = targets.get(relationship_id)
        if target is None:
            raise ValueError("The presentation has an unresolved slide relationship.")
        path = _slide_path(target)
        if path not in parts or path in seen:
            raise ValueError("The presentation has a missing or duplicate slide part.")
        seen.add(path)
        paths.append(path)
    return paths


def _paragraph_text(paragraph: ET.Element) -> str:
    pieces: list[str] = []
    for node in paragraph.iter():
        if node.tag == _A_TEXT:
            pieces.append(node.text or "")
        elif node.tag == _A_BREAK:
            pieces.append("\v")
        elif node.tag == _A_TAB:
            pieces.append("\t")
    return "".join(pieces)


def _text_body(body: ET.Element | None) -> str:
    if body is None:
        return ""
    return "\n".join(
        _paragraph_text(paragraph)
        for paragraph in body.findall("./a:p", _NS)
    )


def _slide_segment(root: ET.Element, slide_index: int) -> str | None:
    tree = root.find("./p:cSld/p:spTree", _NS)
    if tree is None:
        raise ValueError("The presentation slide has no shape tree.")
    text: list[str] = []
    tables: list[str] = []
    for shape in list(tree):
        if shape.tag in {_P_SP, _P_CONNECTION}:
            value = _text_body(shape.find("./p:txBody", _NS))
            if value.strip():
                text.append(value)
        elif shape.tag == _P_GRAPHIC_FRAME:
            table = shape.find("./a:graphic/a:graphicData/a:tbl", _NS)
            if table is None:
                continue
            for row in table.findall("./a:tr", _NS):
                cells = [
                    _text_body(cell.find("./a:txBody", _NS))
                    for cell in row.findall("./a:tc", _NS)
                ]
                tables.append(" | ".join(cells))
    # Match the previous python-pptx walk: direct text shapes first, then tables;
    # grouped shapes are not recursively traversed.
    items = text + tables
    if not items:
        return None
    return f"Slide {slide_index}: " + "\n".join(items)


def extract_pptx_segments(archive: zipfile.ZipFile) -> list[str]:
    """Return display segments from an already size-validated PPTX archive.

    The caller retains the existing whole-package ZIP limits. This function adds
    duplicate-part, per-XML, relationship, DTD, slide-count, and shape bounds.
    No external relationship is followed and no original binary is persisted.
    """
    parts = _parts(archive)
    if "[Content_Types].xml" not in parts:
        raise ValueError("The presentation has no content-type part.")
    segments: list[str] = []
    for slide_index, path in enumerate(_slide_paths(archive, parts), start=1):
        root = _xml(archive, parts, path)
        segment = _slide_segment(root, slide_index)
        if segment is not None:
            segments.append(segment)
    return segments
