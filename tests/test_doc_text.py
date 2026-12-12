"""Loading a problem statement or change request from a file: PDF text via pypdf, text as is."""
from __future__ import annotations

import base64

import pytest

from backend.adapters.doc_text import DocTextError, extract_text
from backend.app import build_context
from tests.conftest import make_settings
from tests.test_m7 import client_for


def make_pdf(lines: list[str]) -> bytes:
    """A minimal one-page PDF with a text layer."""
    ops = "BT /F1 12 Tf 72 720 Td 14 TL " + " ".join(
        f"({ln.replace('(', '[').replace(')', ']')}) Tj T*" for ln in lines) + " ET"
    objs = ["<< /Type /Catalog /Pages 2 0 R >>",
            "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            "/Resources << /Font << /F1 5 0 R >> >> >>",
            f"<< /Length {len(ops)} >>\nstream\n{ops}\nendstream",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def test_pdf_text_is_extracted():
    text = extract_text("cr.pdf", make_pdf(["Change request 1", "Add GET /api/stats"]), 1000)
    assert "Change request 1" in text and "GET /api/stats" in text


def test_text_files_pass_through_and_are_bounded():
    assert extract_text("cr.txt", "line one\r\n\r\n\r\n\r\nline two  \n".encode(), 100) == \
        "line one\n\nline two"
    assert extract_text("a.md", b"x" * 50, 10) == "x" * 10


def test_broken_pdf_is_a_clear_error():
    with pytest.raises(DocTextError):
        extract_text("bad.pdf", b"%PDF-1.4 garbage", 100)


async def test_endpoint_returns_text_and_rejects_bad_input(tmp_path):
    ctx = build_context(make_settings(DOC_MAX_BYTES=5000), tmp_path / ".factory")
    async with client_for(ctx) as c:
        pdf = base64.b64encode(make_pdf(["Feature: subtasks"])).decode()
        r = await c.post("/api/extract-text", json={"name": "ps.pdf", "data_base64": pdf})
        assert r.status_code == 200 and "Feature: subtasks" in r.json()["text"]
        r = await c.post("/api/extract-text", json={"name": "x.pdf", "data_base64": "@@"})
        assert r.status_code == 422
        big = base64.b64encode(b"x" * 6000).decode()
        r = await c.post("/api/extract-text", json={"name": "x.txt", "data_base64": big})
        assert r.status_code == 413
