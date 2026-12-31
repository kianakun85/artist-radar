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

SKIP_PATH_PARTS = (
    "/service/",
    "/aktuelles/",
    "/kontakt",
    "/newsletter",
    "/sitemap",
    "/impressum",
    "/datenschutz",
    "/meldeformular",
    "/ueber-uns",
    "/verband",
    "/mitglied",
    "/presse",
)


def load_json(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def fetch_bbk() -> list[dict]:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (compatible; ArtistRadarBot/1.0; "
            "+https://github.com/kianakun85/artist-radar)"
        )
    }
    res = requests.get(BBK_URL, headers=headers, timeout=20)
    res.raise_for_status()

    soup = BeautifulSoup(res.text, "html.parser")
    main = soup.find("main") or soup

    seen_urls = set()
    items = []

    for a in main.select("a[href]"):
        href = (a.get("href") or "").strip()
        title = " ".join(a.get_text(" ", strip=True).split())
        if not href or len(title) < 8:
            continue

        full_url = urljoin(BBK_URL, href).split("#")[0].rstrip("/")
        lower_url = full_url.lower()

        if "bbk-bundesverband.de" not in lower_url:
            continue
        if "/ausschreibungen/" not in lower_url:
            continue
        if lower_url.endswith("/ausschreibungen") or lower_url.endswith(
            "/aktuelle-ausschreibungen"
        ):
            continue
        if any(part in lower_url for part in SKIP_PATH_PARTS):
            continue
        if full_url in seen_urls:
            continue
        seen_urls.add(full_url)

        container = a.find_parent(["article", "li", "div"]) or a.parent
        parent_txt = " ".join((container.get_text(" ", strip=True) if container else "").split())
        date_match = re.search(
            r"\b(\d{1,2}\.\d{1,2}\.\d{2,4}|\d{4}-\d{2}-\d{2})\b", parent_txt
        )
        deadline = date_match.group(1) if date_match else "-"

        items.append(
            {
                "id": full_url,
                "source": "BBK",
                "organization": "BBK Bundesverband",
                "title": title,
                "deadline": deadline,
                "summary_ko": "",
                "match_score": 5,
                "verdict": "review",
                "match_reasons": ["BBK 공고 후보"],
                "links": [{"label": "BBK 원문", "url": full_url}],
            }
        )

    return items


def apply_rules(items: list[dict], rules: dict) -> list[dict]:
    exclude_keywords = [
        str(k).lower() for k in (rules.get("exclude_keywords") or []) if str(k).strip()
    ]
    filtered = []
    for it in items:
        blob = f"{it.get('title', '')} {it.get('organization', '')}".lower()
        if any(k in blob for k in exclude_keywords):
            continue
        filtered.append(it)
    return filtered


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    rules = load_json(ROOT / "rules.json", {})

    collected = fetch_bbk()
    collected_payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "items": collected,
    }
    (DATA_DIR / "collected.json").write_text(
        json.dumps(collected_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    filtered = apply_rules(collected, rules)
    filtered_payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "items": filtered,
    }
    (DATA_DIR / "filtered.json").write_text(
        json.dumps(filtered_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(f"Collected: {len(collected)}, Filtered: {len(filtered)}")


if __name__ == "__main__":
    main()
