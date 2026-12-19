"""Session-wide test setup.

Import every SQLAlchemy model before any test runs. Several models use
string-referenced relationships (e.g. Patient -> "Claim") that SQLAlchemy
only resolves the first time any mapper in the shared registry is
configured — which happens lazily, on first real use, in whichever test
module happens to touch an ORM model first. In the real app this is a
non-issue because app/main.py imports app.db.base (which imports every
model) at boot, before any request is served. Without that same import
here, whichever test file runs first "wins" and silently leaves the
other models unconfigured for the rest of the process — a previously
passing test file can start failing purely because of import order.
"""
import app.db.base  # noqa: F401


import pytest  # noqa: E402


@pytest.fixture
def p3_offline(monkeypatch):
    """Native-page, offline reading for the P3 reproductions: OCR finds no boxes (PyMuPDF's text layer is used),
    no model, RAG or network call is possible."""
    import app.pipeline as pipeline
    from app.services import clinical_ner_service, ocr_service

    def _no_groq(*a, **k):
        raise RuntimeError("no network in tests")

    monkeypatch.setattr(ocr_service, "ocr_image", lambda image: [])
    monkeypatch.setattr(clinical_ner_service, "_call_groq", _no_groq)
    monkeypatch.setattr(pipeline, "_rag_service", lambda: None)
