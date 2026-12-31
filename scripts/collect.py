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

SKIP_URL_PARTS = (
    "/service/kontakt",
    "/service/sitemap",
    "/service/impressum",
    "/service/datenschutzerklaerung",
    "/service/suche",
    "/service/login",
    "/aktuelles/newsletter",
    "/meldeformular-fuer-ausschreibungen",
)

SKIP_EXACT_TITLES = {
    "über uns",
    "aktuelles",
    "beruf kunst",
    "ausschreibungen",
    "projekte",
    "publikationen",
    "suche",
    "login",
    "kontakt",
    "newsletter",
    "sitemap",
    "impressum",
    "datenschutzerklärung",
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


def remove_layout_noise(soup: BeautifulSoup) -> None:
    for tag in soup.select("header, nav, footer, aside, script, style, noscript"):
        tag.decompose()


def fetch_bbk() -> list[dict]:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
    }
    res = requests.get(BBK_URL, headers=headers, timeout=25)
    res.raise_for_status()

    soup = BeautifulSoup(res.text, "html.parser")
    remove_layout_noise(soup)
    root = soup.find("main") or soup

    items = []
    seen = set()

    # 1차: 본문 내 제목(h2/h3/h4) 기준 주변 블록에서 공고 추출
    for heading in root.find_all(["h2", "h3", "h4"]):
        title = clean_text(heading.get_text(" ", strip=True))
        if len(title) < 4 or title.lower() in SKIP_EXACT_TITLES:
            continue

        parent = heading.find_parent(["article", "section", "div", "li"]) or heading.parent
        block_text = clean_text(parent.get_text(" ", strip=True) if parent else title)

        links = []
        search_scope = parent or heading
        for a in search_scope.find_all("a", href=True):
            href = urljoin(BBK_URL, a["href"]).split("#")[0].strip()
            low = href.lower()
            if not href.startswith("http"):
                continue
            if any(p in low for p in SKIP_URL_PARTS):
                continue
            if low.rstrip("/") == BBK_URL.rstrip("/").lower():
                continue
            label = clean_text(a.get_text(" ", strip=True)) or "BBK 원문"
            if href not in {x["url"] for x in links}:
                links.append({"label": label[:40], "url": href})

        primary_url = links[0]["url"] if links else BBK_URL
        key = (title.lower(), primary_url.lower())
        if key in seen:
            continue
        seen.add(key)

        date_match = DATE_RE.search(block_text)
        deadline = date_match.group(1) if date_match else "-"

        uid = hashlib.sha1(f"{title}|{primary_url}".encode("utf-8")).hexdigest()[:16]
        items.append(
            {
                "id": uid,
                "source": "BBK",
                "organization": "BBK Bundesverband",
                "title": title,
                "deadline": deadline,
                "summary_ko": block_text[:240],
                "match_score": 6,
                "verdict": "review",
                "match_reasons": ["BBK 주간 수집"],
                "links": links[:3] if links else [{"label": "BBK 목록", "url": BBK_URL}],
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

    collected = fetch_bbk()
    filtered = apply_rules(collected, rules)

    now_iso = datetime.now(timezone.utc).isoformat()
    (DATA_DIR / "collected.json").write_text(
        json.dumps({"generated_at": now_iso, "items": collected}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (DATA_DIR / "filtered.json").write_text(
        json.dumps({"generated_at": now_iso, "items": filtered}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(f"Collected: {len(collected)}, Filtered: {len(filtered)}")


if __name__ == "__main__":
    main()
