import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"

COLLECTED_PATH = DATA_DIR / "collected.json"
ANALYSIS_PATH = DATA_DIR / "analysis.json"
FILTERED_PATH = DATA_DIR / "filtered.json"
USER_STATE_PATH = DATA_DIR / "user_state.json"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    tmp_path.replace(path)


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


def load_user_state() -> dict[str, Any]:
    state = load_json(
        USER_STATE_PATH,
        {
            "saved_ids": [],
            "hidden_ids": [],
            "notes": {},
            "applications": {},
        },
    )
    if not isinstance(state, dict):
        state = {}
    return {
        "saved_ids": list(dict.fromkeys(state.get("saved_ids") or [])),
        "hidden_ids": list(dict.fromkeys(state.get("hidden_ids") or [])),
        "notes": state.get("notes") if isinstance(state.get("notes"), dict) else {},
        "applications": state.get("applications") if isinstance(state.get("applications"), dict) else {},
    }


def save_user_state(state: dict[str, Any]) -> None:
    clean = {
        "saved_ids": list(dict.fromkeys(state.get("saved_ids") or [])),
        "hidden_ids": list(dict.fromkeys(state.get("hidden_ids") or [])),
        "notes": state.get("notes") if isinstance(state.get("notes"), dict) else {},
        "applications": state.get("applications") if isinstance(state.get("applications"), dict) else {},
    }
    save_json_atomic(USER_STATE_PATH, clean)


def merge_collected_items(new_items: list[dict[str, Any]], previous_payload: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    prev_items = (previous_payload or {}).get("items") or []
    prev_by_id = {str(it.get("id")): it for it in prev_items if isinstance(it, dict) and it.get("id")}

    now = utc_now_iso()
    merged: dict[str, dict[str, Any]] = {}

    for raw in new_items:
        if not isinstance(raw, dict):
            continue
        source_url = normalize_url(raw.get("source_url") or (raw.get("links") or [{}])[0].get("url", ""))
        title = (raw.get("title") or "").strip()
        source = (raw.get("source") or "").strip()
        opp_id = str(raw.get("id") or make_opportunity_id(source, source_url, title))
        prev = prev_by_id.get(opp_id, {})

        item = {
            **prev,
            **raw,
            "id": opp_id,
            "source_url": source_url,
            "first_seen": prev.get("first_seen") or raw.get("first_seen") or now,
            "last_seen": now,
        }
        item["content_hash"] = compute_content_hash(item)
        merged[opp_id] = item

    # 이번 스캔에서 일시 누락된 기존 항목도 기록 보존(필요 시 별도 만료 정책 적용 가능)
    for opp_id, prev in prev_by_id.items():
        if opp_id not in merged:
            preserved = dict(prev)
            preserved["missing_in_latest_scan"] = True
            merged[opp_id] = preserved

    return list(merged.values())


def load_analysis_cache() -> dict[str, Any]:
    payload = load_json(ANALYSIS_PATH, {"updated_at": "", "records": {}})
    if not isinstance(payload, dict):
        return {"updated_at": "", "records": {}}
    records = payload.get("records")
    if not isinstance(records, dict):
        records = {}
    return {"updated_at": payload.get("updated_at") or "", "records": records}


def save_analysis_cache(records: dict[str, Any]) -> None:
    save_json_atomic(
        ANALYSIS_PATH,
        {
            "updated_at": utc_now_iso(),
            "records": records,
        },
    )


def build_filtered_payload(
    collected_items: list[dict[str, Any]],
    analysis_records: dict[str, Any],
    user_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    state = user_state or load_user_state()
    saved_set = set(state.get("saved_ids") or [])
    hidden_set = set(state.get("hidden_ids") or [])
    notes = state.get("notes") or {}
    applications = state.get("applications") or {}

    ui_items: list[dict[str, Any]] = []
    for it in collected_items:
        if it.get("missing_in_latest_scan"):
            continue
        opp_id = str(it.get("id") or "")
        analysis = analysis_records.get(opp_id) if isinstance(analysis_records.get(opp_id), dict) else {}

        eligibility = analysis.get("eligibility") or {}
        art_rel = analysis.get("artistic_relevance") or {}
        strat_val = analysis.get("strategic_value") or {}
        sculpture = analysis.get("sculpture_focus") or {}

        elig_status = eligibility.get("status") or "insufficient_information"
        rel_score = art_rel.get("score")
        score_num = int(rel_score) if isinstance(rel_score, (int, float)) else int(it.get("match_score") or 5)

        if sculpture.get("is_sculpture_focused") and analysis.get("excluded"):
            verdict = "excluded"
        elif elig_status == "eligible" and score_num >= 7:
            verdict = "match"
        else:
            verdict = "review"

        reasons = list(it.get("match_reasons") or [])
        if elig_status:
            reasons.append(f"자격: {elig_status}")
        if it.get("pdf_text_status") == "unavailable":
            reasons.append("PDF 텍스트 없음(수동 확인)")

        source_url = it.get("source_url") or ""
        links = list(it.get("links") or [])
        if source_url and not any(normalize_url(x.get("url", "")) == normalize_url(source_url) for x in links if isinstance(x, dict)):
            links.insert(0, {"label": "원문 보기", "url": source_url})

        ui_items.append(
            {
                "id": opp_id,
                "source": it.get("source") or "",
                "organization": it.get("institution") or it.get("organization") or "",
                "title": it.get("title") or "",
                "deadline": analysis.get("deadline") or it.get("deadline") or "-",
                "summary_ko": analysis.get("summary_ko") or it.get("summary_ko") or "",
                "match_score": score_num,
                "verdict": verdict,
                "match_reasons": reasons[:6],
                "links": links[:3],
                # 확장 필드(기존 UI와 공존)
                "eligibility_status": elig_status,
                "eligibility_reason": eligibility.get("reason") or "",
                "artistic_relevance_score": art_rel.get("score"),
                "strategic_value_score": strat_val.get("score"),
                "pdf_text_status": it.get("pdf_text_status") or "none",
                "excluded": bool(analysis.get("excluded", False)),
                "exclusion_reason": analysis.get("exclusion_reason") or "",
                "user_note": notes.get(opp_id, ""),
                "application_status": applications.get(opp_id, ""),
                "is_saved": opp_id in saved_set,
                "is_hidden": opp_id in hidden_set,
            }
        )

    return {
        "generated_at": utc_now_iso(),
        "items": ui_items,
    }
