import hashlib
import json
import re
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
BASE = "https://www.bbk-bundesverband.de/"
URL = BASE + "ausschreibungen/aktuelle-ausschreibungen"
LABELS = {"links": "공식 페이지", "infos": "공고문"}


def clean(el) -> str:
    return " ".join(el.get_text(" ", strip=True).split()) if el else ""


def parse_deadline(text: str, today: date) -> str:
    """YYYY-MM-DD 반환. 날짜가 없으면 빈 문자열."""
    full = re.search(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", text)
    try:
        if full:
            d, m, y = map(int, full.groups())
            return date(y, m, d).isoformat()
        # 정기 공모: "31.01./15.08." -> 다음에 돌아오는 날짜
        days = []
        for d, m in re.findall(r"(\d{1,2})\.(\d{1,2})\.", text):
            x = date(today.year, int(m), int(d))
            days.append(x if x >= today else x.replace(year=today.year + 1))
        return min(days).isoformat() if days else ""
    except ValueError:
        return ""


def parse(html: str, today: date) -> list[dict]:
    items = {}
    for table in BeautifulSoup(html, "html.parser").find_all("table"):
        rows = table.find_all("tr")
        if not rows:
            continue
        cols = [clean(c).lower() for c in rows[0].find_all(["th", "td"])]
        if "titel" not in cols or "organisation" not in cols:
            continue
        for tr in rows[1:]:
            cells = tr.find_all("td", recursive=False)
            if len(cells) != len(cols):
                continue
            row = dict(zip(cols, cells))
            title = clean(row["titel"])
            if not title or title.lower() == "titel":
                continue
            links = [
                {"label": LABELS[c], "url": urljoin(BASE, a["href"])}
                for c in LABELS if c in row
                for a in row[c].find_all("a", href=True)
                if not a["href"].startswith(("mailto:", "#"))
            ]
            url = links[0]["url"] if links else URL
            uid = hashlib.sha1(f"{title}|{url}".encode()).hexdigest()[:16]
            raw = clean(row.get("endet am"))
            turnus = clean(row.get("turnus"))
            recurring = "turnus" in cols
            deadline = parse_deadline(raw, today)
            reported = clean(row.get("gemeldet am"))
            reasons = ["정기·상시" if recurring else "기간 한정"]
            if turnus:
                reasons.append(turnus)
            items[uid] = {
                "id": uid,
                "source": "BBK",
                "organization": clean(row["organisation"]),
                "title": title,
                "deadline": deadline,
                "summary_ko": f"BBK 등록일 {reported}" if reported else "",
                "match_score": 5,
                "verdict": "match",
                "match_reasons": reasons,
                "links": links[:3] or [{"label": "BBK 목록", "url": URL}],
            }
            # 상시 공모, 지난 날짜(사이트 오타 가능)는 직접 확인하도록 '검토'로
            if not deadline:
                items[uid]["verdict"] = "review"
                reasons.append("마감일 없음")
            elif deadline < today.isoformat():
                items[uid]["verdict"] = "review"
                reasons.append("마감일이 지남: 원문 확인")
    return list(items.values())


def apply_rules(items: list[dict], rules: dict) -> list[dict]:
    def words(key):
        return [str(k).lower() for k in rules.get(key, []) if str(k).strip()]

    out = []
    for it in items:
        blob = f"{it['title']} {it['organization']}".lower()
        if any(k in blob for k in words("exclude_keywords")):
            continue
        hits = [k for k in words("include_keywords") if k in blob]
        # 분야가 다른 공고는 지우지 않고 '검토' 탭으로
        other = [k.strip() for k in words("review_keywords") if k in blob]
        out.append({
            **it,
            "verdict": "review" if other else it["verdict"],
            "match_score": min(10, 5 + 2 * len(hits)),
            "match_reasons": it["match_reasons"] + [f"키워드: {k}" for k in hits]
            + [f"다른 분야: {k}" for k in other],
        })
    return out


def apply_eligibility(items: list[dict], table: dict) -> list[dict]:
    """eligibility.json: ok = yes(지원 가능) / no(불가, 목록에서 제외) / check(확인 필요)"""
    out = []
    for it in items:
        title = it["title"].lower()
        e = next((v for k, v in table.items() if k.lower() in title), None)
        if e is None:
            it["match_reasons"].append("자격 미확인")
        elif e["ok"] == "no":
            continue
        else:
            it["match_reasons"].insert(0, "자격 OK" if e["ok"] == "yes" else "자격 확인 필요")
            it["summary_ko"] = e.get("note", "")
            if e["ok"] != "yes":
                it["verdict"] = "review"
        out.append(it)
    return out


def save(name: str, items: list[dict]) -> None:
    payload = {"generated_at": datetime.now(timezone.utc).isoformat(), "items": items}
    (ROOT / "data" / name).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> None:
    res = requests.get(URL, timeout=30, headers={"User-Agent": "Mozilla/5.0 ArtistRadar"})
    res.raise_for_status()
    today = datetime.now(ZoneInfo("Europe/Berlin")).date()
    collected = parse(res.content, today)
    if not collected:
        # 빈 결과로 기존 데이터를 덮어쓰지 않고 Actions를 실패시킴
        raise SystemExit(f"공고 표를 찾지 못했습니다 (HTTP {res.status_code}, {len(res.text)}자)")
    rules_file = ROOT / "rules.json"
    rules = json.loads(rules_file.read_text(encoding="utf-8")) if rules_file.exists() else {}
    filtered = apply_rules(collected, rules)
    elig = ROOT / "eligibility.json"
    if elig.exists():
        filtered = apply_eligibility(filtered, json.loads(elig.read_text(encoding="utf-8")))
    (ROOT / "data").mkdir(exist_ok=True)
    save("collected.json", collected)
    save("filtered.json", filtered)
    print(f"Collected: {len(collected)}, Filtered: {len(filtered)}")


if __name__ == "__main__":
    main()
