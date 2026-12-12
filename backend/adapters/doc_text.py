"""Text out of a document the operator loads in the control room (problem statement or
change request): PDF through pypdf, anything else as UTF-8 text. The operator checks the
text in the box before sending it, so nothing here is trusted or acted on."""
from __future__ import annotations

import io
import re


class DocTextError(ValueError):
    pass


def extract_text(name: str, data: bytes, max_chars: int) -> str:
    if data[:5] == b"%PDF-" or name.lower().endswith(".pdf"):
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError
        try:
            reader = PdfReader(io.BytesIO(data))
            pages = [(p.extract_text() or "") for p in reader.pages]
        except (PdfReadError, ValueError, KeyError) as e:
            raise DocTextError(f"could not read the PDF: {e}") from e
        text = "\n\n".join(p.strip() for p in pages if p.strip())
        if not text:
            raise DocTextError("the PDF has no text layer (a scan?); paste the text instead")
    else:
        text = data.decode("utf-8", "replace")
    text = re.sub(r"[ \t]+\n", "\n", text.replace("\r\n", "\n"))
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:max_chars]
