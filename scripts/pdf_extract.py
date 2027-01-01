from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import requests
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
}


def is_pdf_url(url: str) -> bool:
    low = (url or "").lower().split("?")[0]
    return low.endswith(".pdf")


def extract_pdf_text_from_url(
    pdf_url: str,
    referer_url: str = "",
    max_mb: float = 8.0,
    timeout_sec: int = 20,
    max_chars: int = 12000,
) -> dict[str, Any]:
    resolved_url = urljoin(referer_url, pdf_url) if referer_url else pdf_url
    if not resolved_url.lower().startswith(("http://", "https://")):
        return {
            "pdf_url": resolved_url,
            "pdf_text": "",
            "pdf_text_status": "unavailable",
            "pdf_reason": "Invalid PDF URL",
            "pdf_pages": 0,
        }

    headers = dict(DEFAULT_HEADERS)
    if referer_url:
        headers["Referer"] = referer_url

    try:
        with requests.get(resolved_url, headers=headers, timeout=timeout_sec, stream=True) as res:
            res.raise_for_status()
            content_type = (res.headers.get("Content-Type") or "").lower()
            max_bytes = int(max_mb * 1024 * 1024)

            buf = BytesIO()
            total = 0
            for chunk in res.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    return {
                        "pdf_url": resolved_url,
                        "pdf_text": "",
                        "pdf_text_status": "unavailable",
                        "pdf_reason": f"PDF exceeds size limit ({max_mb} MB)",
                        "pdf_pages": 0,
                    }
                buf.write(chunk)

            raw_bytes = buf.getvalue()
            if "pdf" not in content_type and not raw_bytes.startswith(b"%PDF"):
                return {
                    "pdf_url": resolved_url,
                    "pdf_text": "",
                    "pdf_text_status": "unavailable",
                    "pdf_reason": f"Response is not a PDF ({content_type or 'unknown'})",
                    "pdf_pages": 0,
                }

            reader = PdfReader(BytesIO(raw_bytes))
            page_count = len(reader.pages)
            chunks: list[str] = []
            for idx, page in enumerate(reader.pages):
                txt = " ".join((page.extract_text() or "").split())
                if txt:
                    chunks.append(f"[p.{idx + 1}] {txt}")
                if sum(len(c) for c in chunks) >= max_chars:
                    break

            joined = "\n".join(chunks)[:max_chars].strip()
            if len(joined) < 30:
                return {
                    "pdf_url": resolved_url,
                    "pdf_text": "",
                    "pdf_text_status": "unavailable",
                    "pdf_reason": "Scanned PDF or no extractable text; OCR disabled",
                    "pdf_pages": page_count,
                }

            return {
                "pdf_url": resolved_url,
                "pdf_text": joined,
                "pdf_text_status": "extracted",
                "pdf_reason": "",
                "pdf_pages": page_count,
            }
    except Exception as exc:
        return {
            "pdf_url": resolved_url,
            "pdf_text": "",
            "pdf_text_status": "unavailable",
            "pdf_reason": f"PDF fetch/parse error: {type(exc).__name__}",
            "pdf_pages": 0,
        }
