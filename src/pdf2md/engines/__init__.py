"""Silniki konwersji PDF → Markdown.

Faza 1: pymupdf4llm, marker-pdf, docling, MinerU.
Faza 2 (VLM-OCR): VLM Endpoint (klient serwera zgodnego z OpenAI; PaddleOCR-VL to jego alias
z ustawieniami ``paddleocr-vl``), Surya (lokalnie, GPU).
Opcjonalny CLI: LiteParse (``lit`` z OCR OCRia-nano, CPU) — rejestrowany za istniejącymi, żeby
domyślny wybór „pierwszy dostępny” nigdy go nie preferował.
Faza 2 (meta): Scan Pipeline (premium) — pełny przepływ skanu książki do EPUB.
"""

from pdf2md.core.registry import engine_registry
from pdf2md.engines.docling_engine import DoclingEngine
from pdf2md.engines.liteparse_engine import LiteParseEngine
from pdf2md.engines.marker_engine import MarkerEngine
from pdf2md.engines.mineru_engine import MinerUEngine
from pdf2md.engines.paddleocr_vl_engine import PaddleOCRVLEngine
from pdf2md.engines.pymupdf4llm_engine import PyMuPDF4LLMEngine
from pdf2md.engines.scan_pipeline_engine import ScanPipelineEngine
from pdf2md.engines.surya_engine import SuryaEngine
from pdf2md.engines.vlm_endpoint_engine import VLMEndpointEngine

# Faza 1 — silniki CPU/opcjonalne GPU
engine_registry.register(PyMuPDF4LLMEngine())
engine_registry.register(MarkerEngine())
engine_registry.register(DoclingEngine())
engine_registry.register(MinerUEngine())

# Faza 2 — silniki VLM-OCR
engine_registry.register(VLMEndpointEngine())  # pusty vlm_endpoint_url = wyłączony, bez połączeń
engine_registry.register(PaddleOCRVLEngine())  # alias vlm-endpoint (stare klucze paddleocr_vl_*)
engine_registry.register(SuryaEngine())

# Opcjonalny CLI (E10) — tylko na jawny wybór (--engine, profil, silnik domyślny)
engine_registry.register(LiteParseEngine())

# Faza 2 — meta-pipeline (skan książki → EPUB)
engine_registry.register(ScanPipelineEngine())

__all__ = [
    "DoclingEngine",
    "LiteParseEngine",
    "MarkerEngine",
    "MinerUEngine",
    "PaddleOCRVLEngine",
    "PyMuPDF4LLMEngine",
    "ScanPipelineEngine",
    "SuryaEngine",
    "VLMEndpointEngine",
]
