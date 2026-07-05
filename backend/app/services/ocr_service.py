"""
OCR Service — Azure AI Document Intelligence (primary) + local PaddleOCR (fallback)
Uses Azure prebuilt-layout model for high-fidelity text extraction.
"""

import io
import os
import sys
import json
import base64
import subprocess
import tempfile
from pathlib import Path
from dotenv import load_dotenv

# Try three candidate paths in order, fall back to CWD
_p1 = Path(__file__).resolve().parents[3] / ".env"
_p2 = Path(__file__).resolve().parents[2] / ".env"
_p3 = Path.cwd() / ".env"

if _p1.exists():
    load_dotenv(dotenv_path=str(_p1))
elif _p2.exists():
    load_dotenv(dotenv_path=str(_p2))
elif _p3.exists():
    load_dotenv(dotenv_path=str(_p3))
else:
    load_dotenv()

# Dynamically resolve Python executable and site-packages path relative to backend folder
_base_dir = Path(__file__).resolve().parents[2]
_VENV_PYTHON = str(_base_dir / "venv" / "Scripts" / "python.exe")
_VENV_SITE = str(_base_dir / "venv" / "Lib" / "site-packages")

# ── Azure Document Intelligence Config ────────────────────────────────────────
AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT = os.getenv("AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT", "")
AZURE_DOCUMENT_INTELLIGENCE_KEY = os.getenv("AZURE_DOCUMENT_INTELLIGENCE_KEY", "")

# Map application language codes → PaddleOCR 2.x language strings
LANG_TO_PADDLEOCR = {
    "hi": "hi", "ta": "ta", "te": "te", "kn": "kn",
    "ml": "ml", "mr": "mr", "bn": "bn", "gu": "gu",
    "pa": "pa", "ur": "ur", "or": "en",
    "en": "en",
}

# The worker script that runs inside the subprocess (uses PaddleOCR 2.x API)
_WORKER_SCRIPT = r"""
import sys
import json
import base64
import os

venv_site = sys.argv[1]
if venv_site not in sys.path:
    sys.path.insert(0, venv_site)

lang = sys.argv[2]
img_path = sys.argv[3]

import numpy as np
from PIL import Image

img = Image.open(img_path).convert("RGB")
img_np = np.array(img)[:, :, ::-1]  # RGB to BGR

try:
    from paddleocr import PaddleOCR
    ocr = PaddleOCR(use_angle_cls=True, lang=lang, show_log=False)
    results = ocr.ocr(img_np, cls=True)
    page = results[0] if results and isinstance(results[0], list) else (results or [])
    lines = []
    for line in (page or []):
        if not line:
            continue
        try:
            text = line[1][0] if isinstance(line[1], (list, tuple)) else str(line[1])
            if text and str(text).strip():
                lines.append(str(text).strip())
        except (IndexError, TypeError):
            continue
    print(json.dumps({"text": "\n".join(lines), "error": None}))
except Exception as e:
    print(json.dumps({"text": "", "error": str(e)}))
"""


def _pdf_to_images(pdf_bytes: bytes, dpi: int = 200):
    """Convert PDF pages to PIL Images."""
    try:
        import fitz
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        images = []
        mat = fitz.Matrix(dpi / 72.0, dpi / 72.0)
        for page in doc:
            pix = page.get_pixmap(matrix=mat)
            from PIL import Image
            img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            images.append(img)
        doc.close()
        return images
    except ImportError:
        from pdf2image import convert_from_bytes
        return convert_from_bytes(pdf_bytes, dpi=dpi)


def _ocr_image_bytes_local(img_bytes: bytes, lang: str) -> str:
    """Run local PaddleOCR in a subprocess on raw image bytes. Returns extracted text."""
    paddle_lang = LANG_TO_PADDLEOCR.get(lang, "en")

    with tempfile.TemporaryDirectory() as tmpdir:
        img_path = os.path.join(tmpdir, "img.png")
        with open(img_path, "wb") as f:
            f.write(img_bytes)

        script_path = os.path.join(tmpdir, "worker.py")
        with open(script_path, "w") as f:
            f.write(_WORKER_SCRIPT)

        try:
            result = subprocess.run(
                [_VENV_PYTHON, script_path, _VENV_SITE, paddle_lang, img_path],
                capture_output=True,
                text=True,
                timeout=120,
            )
            for line in result.stdout.strip().splitlines():
                line = line.strip()
                if line.startswith("{"):
                    data = json.loads(line)
                    if data.get("error"):
                        print(f"[OCR-WORKER] Error: {data['error']}")
                    return data.get("text", "")
            if result.returncode != 0:
                print(f"[OCR-WORKER] stderr: {result.stderr[-500:]}")
            return ""
        except subprocess.TimeoutExpired:
            print("[OCR-WORKER] Timeout after 120s")
            return ""
        except Exception as e:
            print(f"[OCR-WORKER] Failed to run: {e}")
            return ""


class OCRService:
    def __init__(self):
        self._use_azure = False
        self._client = None
        self._load()

    def _load(self):
        if AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT and AZURE_DOCUMENT_INTELLIGENCE_KEY:
            try:
                from azure.core.credentials import AzureKeyCredential
                from azure.ai.documentintelligence import DocumentIntelligenceClient
                
                self._client = DocumentIntelligenceClient(
                    endpoint=AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT,
                    credential=AzureKeyCredential(AZURE_DOCUMENT_INTELLIGENCE_KEY)
                )
                self._use_azure = True
                print(f"[OCR] Azure AI Document Intelligence initialized: {AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT}")
            except Exception as e:
                print(f"[OCR] Azure AI Document Intelligence initialization failed: {e}")

    def _ocr_azure(self, file_bytes: bytes) -> str:
        """Call Azure AI Document Intelligence prebuilt-layout model."""
        try:
            poller = self._client.begin_analyze_document(
                "prebuilt-layout",
                body=file_bytes
            )
            result = poller.result()
            
            pages_text = []
            if result.pages:
                for page in result.pages:
                    lines = []
                    if page.lines:
                        for line in page.lines:
                            if line.content:
                                lines.append(line.content)
                    page_text = "\n".join(lines)
                    pages_text.append(f"[Page {page.page_number}]\n{page_text}")
            return "\n\n".join(pages_text)
        except Exception as e:
            print(f"[OCR] Azure analyze_document error: {e}")
            return ""

    def extract_text(self, image_bytes: bytes, lang: str = "en") -> str:
        """OCR image bytes → clean text."""
        if self._use_azure:
            text = self._ocr_azure(image_bytes)
            if text:
                print(f"[OCR] Azure Extracted {len(text)} chars from image")
                return text
        
        # Fallback to local PaddleOCR
        text = _ocr_image_bytes_local(image_bytes, lang)
        print(f"[OCR] Local Extracted {len(text)} chars from image (lang={lang})")
        return text

    def extract_from_pdf(self, pdf_bytes: bytes, lang: str = "en") -> str:
        """OCR a PDF: render each page, OCR via subprocess/Azure, join results."""
        if self._use_azure:
            text = self._ocr_azure(pdf_bytes)
            if text:
                print(f"[OCR] Azure Extracted {len(text)} chars from PDF")
                return text

        # Fallback to local PaddleOCR
        try:
            images = _pdf_to_images(pdf_bytes)
            all_text = []

            for i, img in enumerate(images):
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                img_bytes = buf.getvalue()

                page_text = _ocr_image_bytes_local(img_bytes, lang)
                if page_text:
                    all_text.append(f"[Page {i + 1}]\n{page_text}")
                print(f"[OCR] Local Page {i + 1}: {len(page_text)} chars")

            return "\n\n".join(all_text)
        except Exception as e:
            print(f"[OCR] extract_from_pdf error: {e}")
            return ""

    def extract(self, file_bytes: bytes, filename: str, lang: str = "en") -> str:
        """Auto-detect file type and route to the correct extractor."""
        ext = os.path.splitext(filename.lower())[1] if filename else ""
        if ext == ".pdf":
            return self.extract_from_pdf(file_bytes, lang)
        return self.extract_text(file_bytes, lang)
