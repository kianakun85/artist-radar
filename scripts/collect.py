import json
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup

from filters import prefilter_opportunity
from pdf_extract import extract_pdf_text_from_url, is_pdf_url
from storage import (
    COLLECTED_PATH,
    FILTERED_PATH,
    build_filtered_payload,
    load_analysis_cache,
    load_json,
    load_user_state,
    make_opportunity_id,
    merge_collected_items,
    normalize_url,
    save_json_atomic,
    utc_now_iso,
)

ROOT = Path(__file__).resolve().parent.parent

SOURCES = {
    "BBK_BUND": "https://www.bbk-bundesverband.de/ausschreibungen/aktuelle-ausschreibungen",
    "BBK_BERLIN": "https://www.bbk-berlin.de/open-calls?page=0",
    "KUNSTFONDS": "https://www.kunstfonds.de/aktuelles/stipendien-liste#meldungen",
    "KUNSTBUERO_BW": "https://www.kunstbuero-bw.de/de/tag/stipendien/",
}

SKIP_NAV_TERMS = (
    "impressum",
    "datenschutz",
    "datenschutzerklärung",
    "cookie",
    "newsletter",
    "sitemap",
    "kontakt",
    "login",
    "suche",
    "meldeformular",
)

DATE_RE = re.compile(
    r"(\d{1,2}\.\s*[A-Za-zÀ-ÿ]+\s*\d{4}|\d{1,2}\.\d{1,2}\.\d{2,4}|\d{4}-\d{2}-\d{2})"
)


def clean_text(text: str) -> str:
    return " ".join((text or "").split())


def make_session(timeout_sec: int) -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
        }
    )
    session.request = _wrap_timeout(session.request, timeout_sec)  # type: ignore[method-assign]
    return session


def _wrap_timeout(orig_request, timeout_sec: int):
    def wrapped(method, url, **kwargs):
        kwargs.setdefault("timeout", timeout_sec)
        return orig_request(method, url, **kwargs)

    return wrapped


def fetch_html(session: requests.Session, url: str) -> tuple[str, str]:
    res = session.get(url)
    res.raise_for_status()
    return res.text, res.url


def strip_chrome(soup: BeautifulSoup) -> BeautifulSoup:
    for tag in soup.select("header, nav, footer, aside, script, style, noscript"):
        tag.decompose()
    return soup


def with_query_page(url: str, page: int) -> str:
    parts = urlsplit(url)
    q = [(k, v) for k, v in parse_qsl(parts.query) if k.lower() != "page"]
    q.append(("page", str(page)))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(q), ""))


def extract_cards_generic(
    html: str,
    base_url: str,
    source_code: str,
    organization: str,
    path_hints: tuple[str, ...],
) -> list[dict[str, Any]]:
    soup = strip_chrome(BeautifulSoup(html, "html.parser"))
    root = soup.find("main") or soup
    seen_ids: set[str] = set()
    results: list[dict[str, Any]] = []

    candidates = root.select("article, .views-row, .news-item, .frame, li, .card, .item")
    if not candidates:
        candidates = [root]

    for el in candidates:
        heading = el.find(["h1", "h2", "h3", "h4"])
        anchors = el.find_all("a", href=True)
        if not heading and not anchors:
            continue

        title = clean_text(heading.get_text(" ", strip=True)) if heading else ""
        links: list[dict[str, str]] = []
        pdf_url = ""

        for a in anchors:
            href = normalize_url(urljoin(base_url, a["href"].split("#")[0]))
            if not href.startswith(("http://", "https://")):
                continue
            low = href.lower()
            if any(t in low for t in SKIP_NAV_TERMS):
                continue
            if is_pdf_url(href) and not pdf_url:
                pdf_url = href
            label = clean_text(a.get_text(" ", strip=True)) or "원문 보기"
            if href not in {x["url"] for x in links}:
                links.append({"label": label[:40], "url": href})

        source_url = ""
        for lk in links:
            if not is_pdf_url(lk["url"]):
                source_url = lk["url"]
                break
        if not source_url and links:
            source_url = links[0]["url"]

        if not title and links:
            title = links[0]["label"]
        if len(title) < 5 or title.lower() in SKIP_NAV_TERMS:
            continue

        if path_hints and source_url:
            low_url = source_url.lower()
            if not any(h in low_url for h in path_hints) and not pdf_url:
                continue

        body_text = clean_text(el.get_text(" ", strip=True))
        if len(body_text) < 20:
            continue

        opp_id = make_opportunity_id(source_code, source_url or base_url, title)
        if opp_id in seen_ids:
            continue
        seen_ids.add(opp_id)

        date_match = DATE_RE.search(body_text)
        deadline = date_match.group(1) if date_match else "-"

        results.append(
            {
                "id": opp_id,
                "source": source_code,
                "organization": organization,
                "institution": organization,
                "title": title,
                "source_url": source_url or base_url,
                "publication_date": "",
                "deadline": deadline,
                "announcement_text": body_text[:4000],
                "summary_ko": body_text[:240],
                "pdf_url": pdf_url,
                "pdf_text": "",
                "pdf_text_status": "none",
                "pdf_reason": "",
                "match_score": 5,
                "verdict": "review",
                "match_reasons": [f"출처: {source_code}"],
                "links": links[:3] if links else [{"label": "원문 보기", "url": source_url or base_url}],
            }
        )

    return results


def parse_bbk_table(html, base_url):
    out = []
    for table in BeautifulSoup(html, "html.parser").find_all("table"):
        head = []
        for tr in table.find_all("tr"):
            cells = tr.find_all(["th", "td"])
            texts = [clean_text(c.get_text(" ", strip=True)) for c in cells]
            if "Titel" in texts:
                head = texts
                continue
            if not head or len(cells) != len(head):
                continue
            col = dict(zip(head, cells))
            txt = dict(zip(head, texts))
            m = re.fullmatch(r"(\d{2})\.(\d{2})\.(\d{4})", txt.get("endet am", ""))
            deadline = f"{m[3]}-{m[2]}-{m[1]}" if m else "-"
            def href(name):
                a = col[name].find("a", href=True) if name in col else None
                return urljoin(base_url, a["href"]) if a else ""
            url, info = href("Links"), href("Infos")
            title, org = txt.get("Titel", ""), txt.get("Organisation", "")
            if not title:
                continue
            links = [{"label": l, "url": u} for l, u in (("공식 페이지", url), ("공고 PDF", info)) if u]
            out.append({
                "id": make_opportunity_id("BBK_BUND", "", f"{title} {org}"),
                "source": "BBK_BUND", "organization": org, "institution": org,
                "title": title, "source_url": url or base_url, "publication_date": "",
                "deadline": deadline, "announcement_text": " | ".join(texts),
                "summary_ko": f"{org} · {title}", "links": links,
                "pdf_url": info if is_pdf_url(info) else (url if is_pdf_url(url) else ""),
            })
    return out


def collect_bbk_bund(session: requests.Session, pages: int, sleep_sec: float) -> list[dict[str, Any]]:
    html, final_url = fetch_html(session, SOURCES["BBK_BUND"])
    rows = parse_bbk_table(html, final_url)
    if not rows:
        raise RuntimeError("BBK 표 파싱 0건")
    return rows


def collect_bbk_berlin(session: requests.Session, sleep_sec: float) -> list[dict[str, Any]]:
    start_url = SOURCES["BBK_BERLIN"]
    collected: list[dict[str, Any]] = []
    visited_pages: set[str] = set()

    for page_idx in range(0, 5):
        url = start_url if page_idx == 0 else with_query_page(start_url, page_idx)
        if url in visited_pages:
            break
        visited_pages.add(url)
        html, final_url = fetch_html(session, url)
        rows = extract_cards_generic(
            html=html,
            base_url=final_url,
            source_code="BBK_BERLIN",
            organization="BBK Berlin",
            path_hints=("open-call", "ausschreibung", "stipend", "residenz", "pdf"),
        )
        if not rows and page_idx > 0:
            break
        collected.extend(rows)
        time.sleep(sleep_sec)
    return collected


def collect_kunstfonds(session: requests.Session) -> list[dict[str, Any]]:
    url = SOURCES["KUNSTFONDS"]
    html, final_url = fetch_html(session, url)
    return extract_cards_generic(
        html=html,
        base_url=final_url,
        source_code="KUNSTFONDS",
        organization="Kunstfonds",
        path_hints=("stipend", "aktuelles", "foerder", "ausschreibung", "pdf"),
    )


def collect_kunstbuero_bw(session: requests.Session) -> list[dict[str, Any]]:
    url = SOURCES["KUNSTBUERO_BW"]
    html, final_url = fetch_html(session, url)
    return extract_cards_generic(
        html=html,
        base_url=final_url,
        source_code="KUNSTBUERO_BW",
        organization="Kunstbüro Baden-Württemberg",
        path_hints=("stipend", "tag", "ausschreibung", "residenz", "pdf"),
    )


def enrich_pdfs(items: list[dict[str, Any]], config: dict[str, Any]) -> None:
    max_mb = float(config.get("max_pdf_mb", 8))
    timeout_sec = int(config.get("timeout_sec", 20))
    sleep_sec = float(config.get("sleep_sec", 1.0))

    for it in items:
        pdf_url = (it.get("pdf_url") or "").strip()
        if not pdf_url:
            it["pdf_text_status"] = "none"
            continue
        info = extract_pdf_text_from_url(
            pdf_url=pdf_url,
            referer_url=it.get("source_url") or "",
            max_mb=max_mb,
            timeout_sec=timeout_sec,
        )
        it["pdf_text"] = info.get("pdf_text", "")
        it["pdf_text_status"] = info.get("pdf_text_status", "unavailable")
        it["pdf_reason"] = info.get("pdf_reason", "")
        if info.get("pdf_text"):
            it["summary_ko"] = clean_text(f"{it.get('summary_ko', '')} | PDF: {info['pdf_text'][:180]}")[:360]
        time.sleep(min(sleep_sec, 0.5))


def main() -> None:
    config = load_json(ROOT / "config.json", {})
    rules = load_json(ROOT / "rules.json", {})

    timeout_sec = int(config.get("timeout_sec", 20))
    sleep_sec = float(config.get("sleep_sec", 1.0))
    bbk_pages = int(config.get("bbk_pages", 2))

    session = make_session(timeout_sec)
    errors: dict[str, str] = {}
    raw_items: list[dict[str, Any]] = []

    collectors = [
        ("BBK_BUND", lambda: collect_bbk_bund(session, bbk_pages, sleep_sec)),
    ]

    for code, fn in collectors:
        try:
            rows = fn()
            print(f"[{code}] collected {len(rows)} items")
            raw_items.extend(rows)
        except Exception as exc:
            msg = f"{type(exc).__name__}: {exc}"
            errors[code] = msg
            print(f"[{code}] ERROR -> {msg}")

    if not raw_items:
        raise SystemExit(f"수집 0건: {errors}")

    # 직접 찾은 공고(manual.json) 추가
    for m in load_json(ROOT / "manual.json", []):
        url = m.get("source_url") or ""
        raw_items.append(
            {
                "id": make_opportunity_id("MANUAL", url, m["title"]),
                "source": "MANUAL",
                "organization": m.get("organization", ""),
                "institution": m.get("organization", ""),
                "title": m["title"],
                "source_url": url,
                "deadline": m.get("deadline", "-"),
                "announcement_text": m.get("text", ""),
                "summary_ko": m.get("summary_ko", ""),
                "pdf_url": m.get("pdf_url", ""),
                "links": [{"label": "공식 페이지", "url": url}],
            }
        )

    enrich_pdfs(raw_items, config)

    prev_collected = load_json(COLLECTED_PATH, {"items": []})
    merged_items = merge_collected_items(raw_items, prev_collected)

    for it in merged_items:
        pf = prefilter_opportunity(it, rules)
        it["prefilter"] = pf
        it["match_score"] = pf["pre_score"]
        it["verdict"] = pf["stage_verdict"]
        it["match_reasons"] = pf["reasons"]
        it["excluded"] = pf["stage_verdict"] == "excluded"
        it["exclusion_reason"] = pf["exclusion_reason"]

    now_iso = utc_now_iso()
    save_json_atomic(
        COLLECTED_PATH,
        {
            "generated_at": now_iso,
            "errors": errors,
            "items": merged_items,
        },
    )

    analysis_cache = load_analysis_cache()
    user_state = load_user_state()
    filtered_payload = build_filtered_payload(
        collected_items=merged_items,
        analysis_records=analysis_cache.get("records") or {},
        user_state=user_state,
    )
    filtered_payload["errors"] = errors
    save_json_atomic(FILTERED_PATH, filtered_payload)

    print(f"Done. Merged collected: {len(merged_items)}, Filtered UI: {len(filtered_payload['items'])}, Errors: {len(errors)}")


if __name__ == "__main__":
    main()
