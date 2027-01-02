import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"

COLLECTED_PATH = DATA_DIR / "collected.json"
ANALYSIS_PATH = DATA_DIR / "analysis.json"
FILTERED_PATH = DATA_DIR / "filtered.json"
USER_STATE_PATH = DATA_DIR / "user_state.json"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def normalize_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    scheme = (parts.scheme or "https").lower()
    netloc = (parts.netloc or "").lower()
    path = re.sub(r"/+$", "", parts.path or "")
    filtered_q = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if not k.lower().startswith(("utm_", "fbclid", "gclid"))
    ]
    query = urlencode(sorted(filtered_q))
    return urlunsplit((scheme, netloc, path, query, ""))


def make_opportunity_id(source: str, source_url: str, title: str = "") -> str:
    norm_url = normalize_url(source_url)
    clean_title = re.sub(r"\W+", "", (title or "").lower())
    base = norm_url if norm_url else f"{(source or '').strip().lower()}|{clean_title}"
    return hashlib.sha256(base.encode("utf-8")).hexdigest()[:16]


def compute_content_hash(item: dict[str, Any]) -> str:
    payload = {
        "title": (item.get("title") or "").strip(),
        "deadline": (item.get("deadline") or "").strip(),
        "publication_date": (item.get("publication_date") or "").strip(),
        "announcement_text": re.sub(r"\s+", " ", (item.get("announcement_text") or "").strip()),
        "pdf_url": normalize_url(item.get("pdf_url") or ""),
        "pdf_text": re.sub(r"\s+", " ", (item.get("pdf_text") or "").strip()),
        "pdf_text_status": item.get("pdf_text_status") or "",
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def load_user_state() -> dict[str, Any]:
    data = load_json(USER_STATE_PATH, {})
    if not isinstance(data, dict):
        data = {}
    return {
        "saved_ids": list(dict.fromkeys(data.get("saved_ids") or [])),
        "hidden_ids": list(dict.fromkeys(data.get("hidden_ids") or [])),
        "notes": data.get("notes") if isinstance(data.get("notes"), dict) else {},
        "applications": data.get("applications") if isinstance(data.get("applications"), dict) else {},
    }


def load_analysis_cache() -> dict[str, Any]:
    data = load_json(ANALYSIS_PATH, {})
    if not isinstance(data, dict):
        data = {}
    records = data.get("records")
    if not isinstance(records, dict):
        records = {}
    return {"updated_at": data.get("updated_at") or "", "records": records}


def save_analysis_cache(records: dict[str, Any]) -> None:
    save_json_atomic(
        ANALYSIS_PATH,
        {
            "updated_at": utc_now_iso(),
            "records": records,
        },
    )


def merge_collected_items(
    new_items: list[dict[str, Any]],
    previous_payload: Optional[dict[str, Any]] = None,
) -> list[dict[str, Any]]:
    prev_items = previous_payload.get("items") if isinstance(previous_payload, dict) else []
    prev_by_id: dict[str, dict[str, Any]] = {}
    if isinstance(prev_items, list):
        for row in prev_items:
            if isinstance(row, dict) and row.get("id"):
                prev_by_id[str(row["id"])] = row

    now_iso = utc_now_iso()
    merged_by_id: dict[str, dict[str, Any]] = {}

    for raw in new_items:
        item = dict(raw)
        opp_id = str(
            item.get("id")
            or make_opportunity_id(
                item.get("source") or "SRC",
                item.get("source_url") or "",
                item.get("title") or "",
            )
        )
        item["id"] = opp_id
        new_hash = compute_content_hash(item)
        item["content_hash"] = new_hash

        prev = prev_by_id.get(opp_id)
        if prev:
            old_hash = prev.get("content_hash") or ""
            item["first_seen"] = prev.get("first_seen") or now_iso
            item["last_seen"] = now_iso
            item["missing_in_latest_scan"] = False
            if old_hash and old_hash != new_hash:
                item["last_changed"] = now_iso
                item["changed_in_latest_scan"] = True
            else:
                item["last_changed"] = prev.get("last_changed") or item["first_seen"]
                item["changed_in_latest_scan"] = False
        else:
            item["first_seen"] = now_iso
            item["last_seen"] = now_iso
            item["last_changed"] = now_iso
            item["missing_in_latest_scan"] = False
            item["changed_in_latest_scan"] = True

        merged_by_id[opp_id] = item

    today = datetime.now(timezone.utc).date().isoformat()
    for opp_id, prev in prev_by_id.items():
        if opp_id not in merged_by_id:
            # 옛 BBK 중복·뉴스·마감 지난 항목 정리
            if prev.get("source") != "BBK_BUND" or not (prev.get("deadline") or "") >= today:
                continue
            carried = dict(prev)
            carried["missing_in_latest_scan"] = True
            carried["changed_in_latest_scan"] = False
            merged_by_id[opp_id] = carried

    return list(merged_by_id.values())


def build_filtered_payload(
    collected_items: list[dict[str, Any]],
    analysis_records: dict[str, Any],
    user_state: dict[str, Any],
) -> dict[str, Any]:
    saved_set = set(user_state.get("saved_ids") or [])
    hidden_set = set(user_state.get("hidden_ids") or [])
    notes = user_state.get("notes") or {}
    applications = user_state.get("applications") or {}

    today = datetime.now(timezone.utc).date().isoformat()
    out_items: list[dict[str, Any]] = []
    for raw in collected_items:
        if not isinstance(raw, dict):
            continue
        opp_id = str(raw.get("id") or "")
        prefilter = raw.get("prefilter") or {}
        rec = analysis_records.get(opp_id) if isinstance(analysis_records.get(opp_id), dict) else {}

        same_hash = bool(
            rec
            and rec.get("content_hash") == raw.get("content_hash")
            and rec.get("analysis_status") == "ok"
        )
        elig = rec.get("eligibility") if same_hash and isinstance(rec.get("eligibility"), dict) else {}
        art = rec.get("artistic_relevance") if same_hash and isinstance(rec.get("artistic_relevance"), dict) else {}
        strat = rec.get("strategic_value") if same_hash and isinstance(rec.get("strategic_value"), dict) else {}

        # Gemini가 가끔 100점 만점으로 답해 10점 만점으로 맞춤
        art, strat = dict(art), dict(strat)
        for d in (art, strat):
            if d.get("score") is not None and float(d["score"]) > 10:
                d["score"] = round(float(d["score"]) / 10)

        base_score = int(prefilter.get("pre_score", raw.get("match_score", 5)))
        art_score = int(art["score"]) if same_hash and art.get("score") is not None else base_score
        strat_score = int(strat["score"]) if same_hash and strat.get("score") is not None else None

        elig_status = str(elig.get("status") or "insufficient_information") if same_hash else "insufficient_information"
        elig_reason = str(elig.get("reason") or "") if same_hash else ""

        ai_excluded = bool(same_hash and rec.get("excluded"))
        pre_excluded = bool(prefilter.get("stage_verdict") == "excluded")
        deadline = raw.get("deadline") or "-"
        if deadline == "-" and same_hash:
            deadline = rec.get("deadline") or "-"
        expired = bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", deadline)) and deadline < today
        ineligible = elig_status == "ineligible"
        excluded = ai_excluded or pre_excluded or expired or ineligible

        if excluded:
            verdict = "excluded"
        elif same_hash and elig_status == "eligible" and art_score >= 6:
            verdict = "match"
        else:
            verdict = "review"

        # 조각 공모: 회화 언급이 없으면 설치 포함은 검토, 아니면 제외
        title = (raw.get("title") or "").lower()
        blob = f"{title} {raw.get('announcement_text') or ''} {raw.get('pdf_text') or ''}".lower()
        sculpture_out = False
        if re.search(r"bildhauer|skulptur|sculpt", title) and not re.search(r"malerei|painting", blob):
            if "installation" in blob:
                verdict = "review" if verdict == "match" else verdict
                art_score = min(art_score, 4)
            else:
                verdict, excluded, sculpture_out = "excluded", True, True
                art_score = min(art_score, 2)

        reasons = list(prefilter.get("reasons") or raw.get("match_reasons") or [])
        if same_hash and rec.get("recommendation"):
            reasons.insert(0, f"AI: {rec['recommendation']}")

        summary_ko = (rec.get("summary_ko") if same_hash and rec.get("summary_ko") else raw.get("summary_ko")) or ""
        exclusion_reason = (rec.get("exclusion_reason") if ai_excluded else prefilter.get("exclusion_reason")) or ""
        if expired:
            exclusion_reason = "마감 지남"
        elif ineligible and not exclusion_reason:
            exclusion_reason = "지원 자격 미충족"

        if sculpture_out and not exclusion_reason:
            exclusion_reason = "조각 중심 공모"

        out_items.append(
            {
                "id": opp_id,
                "source": raw.get("source") or "",
                "organization": raw.get("organization") or raw.get("institution") or "",
                "title": raw.get("title") or "",
                "source_url": raw.get("source_url") or "",
                "deadline": deadline,
                "summary_ko": summary_ko,
                "match_score": art_score,
                "strategic_value_score": strat_score,
                "verdict": verdict,
                "eligibility_status": elig_status,
                "eligibility_reason": elig_reason,
                "pdf_text_status": raw.get("pdf_text_status") or "none",
                "excluded": excluded,
                "exclusion_reason": exclusion_reason,
                "missing_in_latest_scan": bool(raw.get("missing_in_latest_scan")),
                "match_reasons": reasons[:6],
                "links": raw.get("links") or [],
                "saved": opp_id in saved_set,
                "hidden": opp_id in hidden_set,
                "note": notes.get(opp_id) or "",
                "application": applications.get(opp_id) or {},
            }
        )

    return {
        "generated_at": utc_now_iso(),
        "items": out_items,
    }
