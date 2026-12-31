import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
BBK_URL = "https://www.bbk-bundesverband.de/ausschreibungen/aktuelle-ausschreibungen"

SKIP_URLS = {
    "https://www.bbk-bundesverband.de",
    "https://www.bbk-bundesverband.de/ueber-uns",
    "https://www.bbk-bundesverband.de/aktuelles",
    "https://www.bbk-bundesverband.de/beruf-kunst",
    "https://www.bbk-bundesverband.de/ausschreibungen",
    "https://www.bbk-bundesverband.de/ausschreibungen/aktuelle-ausschreibungen",
    "https://www.bbk-bundesverband.de/projekte",
    "https://www.bbk-bundesverband.de/publikationen",
    "https://www.bbk-bundesverband.de/ausschreibungen/meldeformular-fuer-ausschreibungen",
    "https://www.bbk-bundesverband.de/ausschreibungen/service/suche",
    "https://www.bbk-bundesverband.de/ausschreibungen/service/login",
    "https://www.bbk-bundesverband.de/ausschreibungen/service/kontakt",
    "https://www.bbk-bundesverband.de/ausschreibungen/service/sitemap",
    "https://www.bbk-bundesverband.de/ausschreibungen/service/impressum",
    "https://www.bbk-bundesverband.de/ausschreibungen/service/datenschutzerklaerung",
    "https://www.bbk-bundesverband.de/aktuelles/newsletter",
}

DATE_RE = re.compile(
    r"(\d{1,2}\.\s*[A-Za-zÀ-ÿ]+\s*\d{4}|\d{1,2}\.\d{1,2}\.\d{2,4}|\d{4}-\d{2}-\d{2})"
)


def load_json(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def clean_text(text: str) -> str:
    return " ".join((text or "").split())


def is_in_chrome(el) -> bool:
    for parent in el.parents:
        name = (parent.name or "").lower()
        if name in ("header", "nav", "footer", "aside"):
            return True
        cls = " ".join(parent.get("class") or []).lower()
        if any(k in cls for k in ("nav", "menu", "header", "footer", "breadcrumb", "cookie")):
            return True
    return False


def fetch_bbk_only() -> list[dict]:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
    }
    res = requests.get(BBK_URL, headers=headers, timeout=20)
    res.raise_for_status()

    soup = BeautifulSoup(res.text, "html.parser")
    main = soup.find("main") or soup

    items = []
    seen_keys = set()

    # 1차: 본문 내 카드/아티클/테이블 행 단위 추출 (메뉴·헤더·푸터 제외)
    for blk in main.select("article, .ce-textpic, .news-item, tr"):
        if is_in_chrome(blk):
            continue
        a = blk.find("a", href=True)
        if not a or is_in_chrome(a):
            continue

        href = urljoin(BBK_URL, a["href"]).split("#")[0].rstrip("/")
        if not href.startswith("http") or href in SKIP_URLS:
            continue

        heading = blk.find(["h1", "h2", "h3", "h4"])
        raw_title = heading.get_text(" ", strip=True) if heading else a.get_text(" ", strip=True)
        title = clean_text(raw_title)
        if len(title) < 4:
            continue

        txt = clean_text(blk.get_text(" ", strip=True))
        date_match = DATE_RE.search(txt)
        deadline = date_match.group(1) if date_match else "-"

        key = (title.lower(), href)
        if key in seen_keys:
            continue
        seen_keys.add(key)

        uid = hashlib.sha1(f"{title}|{href}".encode("utf-8")).hexdigest()[:16]
        items.append(
            {
                "id": uid,
                "source": "BBK",
                "organization": "BBK Bundesverband",
                "title": title,
                "deadline": deadline,
                "summary_ko": txt[:240],
                "match_score": 6,
                "verdict": "review",
                "match_reasons": ["BBK 본문 카드 수집"],
                "links": [{"label": "BBK 원문", "url": href}],
            }
        )

    # 2차: 카드 블록이 없으면 본문 내 /ausschreibungen/ 상세 링크만 추출
    if not items:
        for a in main.select("a[href]"):
            if is_in_chrome(a):
                continue
            href = urljoin(BBK_URL, a["href"]).split("#")[0].rstrip("/")
            if "bbk-bundesverband.de" not in href or "/ausschreibungen/" not in href:
                continue
            if href in SKIP_URLS:
                continue
            title = clean_text(a.get_text(" ", strip=True))
            if len(title) < 6:
                continue

            key = (title.lower(), href)
            if key in seen_keys:
                continue
            seen_keys.add(key)

            parent = a.find_parent(["article", "div", "section"]) or a.parent
            parent_txt = clean_text(parent.get_text(" ", strip=True) if parent else title)
            date_match = DATE_RE.search(parent_txt)
            deadline = date_match.group(1) if date_match else "-"

            uid = hashlib.sha1(f"{title}|{href}".encode("utf-8")).hexdigest()[:16]
            items.append(
                {
                    "id": uid,
                    "source": "BBK",
                    "organization": "BBK Bundesverband",
                    "title": title,
                    "deadline": deadline,
                    "summary_ko": parent_txt[:240],
                    "match_score": 5,
                    "verdict": "review",
                    "match_reasons": ["BBK 본문 링크 수집"],
                    "links": [{"label": "BBK 원문", "url": href}],
                }
            )

    return items


def apply_rules(items: list[dict], rules: dict) -> list[dict]:
    exclude_keywords = [
        str(k).lower() for k in (rules.get("exclude_keywords") or []) if str(k).strip()
    ]
    out = []
    for it in items:
        blob = f"{it.get('title', '')} {it.get('summary_ko', '')}".lower()
        if any(k in blob for k in exclude_keywords):
            continue
        out.append(it)
    return out


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    rules = load_json(ROOT / "rules.json", {})

    collected = fetch_bbk_only()
    filtered = apply_rules(collected, rules)

    now_iso = datetime.now(timezone.utc).isoformat()
    payload = {"generated_at": now_iso, "items": collected}
    (DATA_DIR / "collected.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    filtered_payload = {"generated_at": now_iso, "items": filtered}
    (DATA_DIR / "filtered.json").write_text(
        json.dumps(filtered_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(f"Collected: {len(collected)}, Filtered: {len(filtered)}")


if __name__ == "__main__":
    main()
