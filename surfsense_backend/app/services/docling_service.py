#!/usr/bin/env python3
"""
Docling Document Processing Service for SurfSense
SSL-safe implementation with pre-downloaded models
"""

import logging
import os
import re
import ssl
import threading
from typing import Any

logger = logging.getLogger(__name__)


class DoclingService:
    """Docling service for enhanced document processing with SSL fixes."""

    def __init__(self):
        """Initialize Docling service with SSL, model fixes, and GPU acceleration."""
        self.converter = None
        self.use_gpu = False
        self._convert_lock = threading.Lock()
        self._configure_ssl_environment()
        self._check_wsl2_gpu_support()
        self._initialize_docling()

    def _configure_ssl_environment(self):
        """Configure SSL environment for secure model downloads."""
        try:
            # Set SSL context for downloads
            ssl._create_default_https_context = ssl._create_unverified_context

            # Set SSL environment variables if not already set
            if not os.environ.get("SSL_CERT_FILE"):
                try:
                    import certifi

                    os.environ["SSL_CERT_FILE"] = certifi.where()
                    os.environ["REQUESTS_CA_BUNDLE"] = certifi.where()
                except ImportError:
                    pass

            logger.info("SSL environment configured for model downloads")
        except Exception as e:
            logger.warning(f"SSL configuration warning: {e}")

    def _check_wsl2_gpu_support(self):
        """Check and configure GPU support for WSL2 environment."""
        try:
            import torch

            if torch.cuda.is_available():
                gpu_count = torch.cuda.device_count()
                gpu_name = torch.cuda.get_device_name(0) if gpu_count > 0 else "Unknown"
                logger.info(f"WSL2 GPU detected: {gpu_name} ({gpu_count} devices)")
                logger.info(f"CUDA Version: {torch.version.cuda}")
                self.use_gpu = True
            else:
                logger.info("CUDA not available in WSL2, falling back to CPU")
                self.use_gpu = False
        except ImportError:
            logger.info("PyTorch not found, falling back to CPU")
            self.use_gpu = False
        except Exception as e:
            logger.warning(f"GPU detection failed: {e}, falling back to CPU")
            self.use_gpu = False

    def _initialize_docling(self):
        """Initialize Docling with version-safe configuration."""
        try:
            from docling.backend.pypdfium2_backend import PyPdfiumDocumentBackend
            from docling.datamodel.base_models import InputFormat
            from docling.datamodel.pipeline_options import PdfPipelineOptions
            from docling.document_converter import DocumentConverter, PdfFormatOption

            logger.info("Initializing Docling with version-safe configuration...")

            # Create pipeline options with version-safe attribute checking
            pipeline_options = PdfPipelineOptions()

            # Enable OCR so text-in-image (chart axes, ECG annotations,
            # lab tables embedded as images, scanned pages, etc.) is
            # lifted into the main markdown stream. This pairs with the
            # vision-LLM picture-description pass downstream — OCR
            # captures literal text; vision LLM captures the visual
            # content. Together they give a faithful representation of
            # PDFs that mix text and images.
            if hasattr(pipeline_options, "do_ocr"):
                pipeline_options.do_ocr = True
                logger.info("OCR enabled for embedded text-in-image extraction")
            else:
                logger.warning("OCR attribute not available in this Docling version")

            # PDF figures are NOT rendered here: generate_picture_images would
            # render every page at high resolution. app.services.figures
            # renders afterwards only the pages that hold a picture.

            # Enable table structure if available
            if hasattr(pipeline_options, "do_table_structure"):
                pipeline_options.do_table_structure = True
                logger.info("Table structure detection enabled")

            # Configure GPU acceleration for WSL2 if available
            if hasattr(pipeline_options, "accelerator_device"):
                if self.use_gpu:
                    try:
                        pipeline_options.accelerator_device = "cuda"
                        logger.info("GPU acceleration enabled (CUDA)")
                    except Exception as e:
                        logger.warning(f"GPU acceleration failed, using CPU: {e}")
                        pipeline_options.accelerator_device = "cpu"
                else:
                    pipeline_options.accelerator_device = "cpu"
                    logger.info("Using CPU acceleration")
            else:
                logger.info(
                    "Accelerator device attribute not available in this Docling version"
                )

            # Create PDF format option with backend
            pdf_format_option = PdfFormatOption(
                pipeline_options=pipeline_options, backend=PyPdfiumDocumentBackend
            )

            self.converter = DocumentConverter(
                format_options={InputFormat.PDF: pdf_format_option},
            )

            acceleration_type = "GPU (WSL2)" if self.use_gpu else "CPU"
            logger.info(
                f"Docling initialized successfully with {acceleration_type} acceleration"
            )

        except ImportError as e:
            logger.error(f"Docling not installed: {e}")
            raise RuntimeError(f"Docling not available: {e}") from e
        except Exception as e:
            logger.error(f"Docling initialization failed: {e}")
            raise RuntimeError(f"Docling initialization failed: {e}") from e

    async def process_document(
        self, file_path: str, filename: str | None = None
    ) -> dict[str, Any]:
        """Process document with Docling using pre-downloaded models."""

        if self.converter is None:
            raise RuntimeError("Docling converter not initialized")

        try:
            logger.info(f"Processing {filename} with Docling (using local models)...")

            # Process document with local models. The converter is shared
            # across calls, so serialize access in case two run at once.
            with self._convert_lock:
                result = self.converter.convert(file_path)
                # Office files (DOCX/XLSX/PPTX) skip OCR in Docling; read the
                # text inside their images here. PDFs are OCR'd by the pipeline.
                if (
                    getattr(result, "document", None) is not None
                    and _image_ocr_enabled()
                    and not str(file_path).lower().endswith(".pdf")
                ):
                    add_image_text_captions(result.document, filename or file_path)

            # Extract content using version-safe methods
            content = None
            if hasattr(result, "document") and result.document:
                # Try different export methods (version compatibility)
                if hasattr(result.document, "export_to_markdown"):
                    content = result.document.export_to_markdown()
                    logger.info("Used export_to_markdown method")
                elif hasattr(result.document, "to_markdown"):
                    content = result.document.to_markdown()
                    logger.info("Used to_markdown method")
                elif hasattr(result.document, "text"):
                    content = result.document.text
                    logger.info("Used text property")
                elif hasattr(result.document, "__str__"):
                    content = str(result.document)
                    logger.info("Used string conversion")

                if content:
                    from app.services.figures import figures_enabled, insert_figures

                    if figures_enabled():
                        try:
                            content = insert_figures(
                                result.document,
                                content,
                                filename or file_path,
                                source_path=str(file_path),
                            )
                        except Exception as e:
                            # Figures are an extra; never fail the parse.
                            logger.warning(f"Figures skipped for {filename}: {e}")
                    logger.info(
                        f"Docling SUCCESS - {filename}: {len(content)} chars (local models)"
                    )

                    return {
                        "content": content,
                        "full_text": content,
                        "service_used": "docling",
                        "status": "success",
                        "processing_notes": "Processed with Docling using pre-downloaded models",
                    }
                else:
                    raise ValueError("No content could be extracted from document")
            else:
                raise ValueError("No document object returned by Docling")

        except Exception as e:
            logger.error(f"Docling processing failed for {filename}: {e}")
            # Log the full error for debugging
            import traceback

            logger.error(f"Full traceback: {traceback.format_exc()}")
            raise RuntimeError(f"Docling processing failed: {e}") from e


# ── Text inside images of Office files ─────────────────────────────────
# Docling's DOCX/XLSX/PPTX backends keep pictures but never OCR them, so a
# table pasted as an image (e.g. "the 5 moments for hand hygiene") reaches
# the index as a bare "<!-- image -->". Its OCR text is attached as the
# picture's caption, which the markdown export prints right where the image
# sits, so the text stays next to its heading in the chunks.

# Icons, bullets and step photos: no useful text, ~1 s of OCR each.
_OCR_MIN_SIDE_PX = 100
_OCR_MIN_AREA_PX = 60_000
# RapidOCR confidence below this is mostly noise on photos.
_OCR_MIN_SCORE = 0.5
# Less than this many letters/digits in total is not worth indexing.
_OCR_MIN_CHARS = 15
_OCR_CAPTION_PREFIX = "Texto en la imagen:"
_HAS_LATIN_OR_DIGIT = re.compile(r"[0-9A-Za-zÁÉÍÓÚÜÑáéíóúüñ]")

_ocr_engine: Any = None
_ocr_engine_lock = threading.Lock()


def _image_ocr_enabled() -> bool:
    return os.getenv("DOCLING_IMAGE_OCR", "true").strip().lower() != "false"


def _get_ocr_engine() -> Any:
    """Process-wide RapidOCR instance (the engine Docling itself uses for PDFs)."""
    global _ocr_engine
    if _ocr_engine is None:
        with _ocr_engine_lock:
            if _ocr_engine is None:
                from rapidocr import RapidOCR

                # onnxruntime defaults to one thread per core in every worker
                # process, ignoring OMP_NUM_THREADS; cap it to this process's
                # share so parallel indexing leaves CPU for the API.
                threads = int(os.getenv("OMP_NUM_THREADS", "0") or 0)
                params = (
                    {
                        "EngineConfig.onnxruntime.intra_op_num_threads": threads,
                        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
                    }
                    if threads > 0
                    else None
                )
                _ocr_engine = RapidOCR(params=params)
    return _ocr_engine


def _ocr_lines(image: Any) -> list[str]:
    """OCR one PIL image; keep confident lines that contain real characters."""
    import numpy as np

    output = _get_ocr_engine()(np.array(image.convert("RGB")))
    texts = list(getattr(output, "txts", None) or [])
    scores = list(getattr(output, "scores", None) or [1.0] * len(texts))
    return [
        text.strip()
        for text, score in zip(texts, scores, strict=False)
        if score >= _OCR_MIN_SCORE and _HAS_LATIN_OR_DIGIT.search(text or "")
    ]


def add_image_text_captions(document: Any, filename: str) -> int:
    """Attach OCR'd image text to each picture as a caption.

    Best-effort: a picture that fails to load or OCR is left as it was.
    Returns how many pictures got text.
    """
    from docling_core.types.doc import DocItemLabel, PictureItem

    pictures = [
        item
        for item, _level in document.iterate_items()
        if isinstance(item, PictureItem)
    ]
    added = 0
    for picture in pictures:
        try:
            image = picture.get_image(document)
            if image is None:
                continue
            width, height = image.size
            if (
                min(width, height) < _OCR_MIN_SIDE_PX
                or width * height < _OCR_MIN_AREA_PX
            ):
                continue
            lines = _ocr_lines(image)
            if len(_HAS_LATIN_OR_DIGIT.findall(" ".join(lines))) < _OCR_MIN_CHARS:
                continue
            caption = document.add_text(
                label=DocItemLabel.CAPTION,
                text=f"{_OCR_CAPTION_PREFIX}\n" + "\n".join(lines),
                parent=picture,
            )
            picture.captions.append(caption.get_ref())
            added += 1
        except Exception as e:
            logger.warning(f"Image OCR skipped for a picture in {filename}: {e}")
    if added:
        logger.info(f"Image OCR: text from {added} image(s) in {filename}")
    return added


_docling_service: DoclingService | None = None
_docling_service_lock = threading.Lock()


def create_docling_service() -> DoclingService:
    """Return the process-wide Docling service, building it on first use.

    Building a DocumentConverter is costly (pipeline setup, model loading), so
    one instance is reused for every file this worker process parses instead of
    rebuilding it per document.
    """
    global _docling_service
    if _docling_service is None:
        with _docling_service_lock:
            if _docling_service is None:
                _docling_service = DoclingService()
    return _docling_service
