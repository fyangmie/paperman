"""Local page OCR for ambiguous PDF identity checks (Poppler + Tesseract)."""
import shutil
import subprocess
import tempfile
from pathlib import Path


def available():
    return all(shutil.which(name) for name in ("pdftoppm", "tesseract"))


def front_pages(path):
    if not available():
        raise RuntimeError("OCR requires poppler-utils and tesseract-ocr")
    with tempfile.TemporaryDirectory(prefix="paperman-ocr-") as tmp:
        prefix = Path(tmp) / "page"
        subprocess.run(["pdftoppm", "-f", "1", "-l", "2", "-scale-to", "2200", "-png",
                        str(path), str(prefix)], check=True, capture_output=True, timeout=90)
        return [subprocess.run(["tesseract", str(page), "stdout", "-l", "eng"],
                               check=True, capture_output=True, text=True, timeout=90).stdout
                for page in sorted(Path(tmp).glob("page-*.png"))]
