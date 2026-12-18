"""Pure OCR image geometry helpers for the P3 engine (plans/P3.md §4.9).

Covers orientation (rot90), deskew, photo quadrilateral warp, illumination normalisation and
the closed OCR post-correction map for unit and flag tokens. Called from ocr_service.py.
"""
