import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Optional

import requests

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from storage import (
    COLLECTED_PATH,
    FILTERED_PATH,
    build_filtered_payload,
    load_analysis_cache,
    load_json,
    load_user_state,
    save_analysis_cache,
    save_json_atomic,
    utc_now_iso,
)

DEFAULT_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"


def load_profile() -> dict[str, Any]:
    raw = os.environ.get("PROFILE_JSON", "").strip()
    return json.loads(raw) if raw else load_json(ROOT / "profile.json", {})


PROMPT_VERSION = "2"  # 기준을 바꾸면 숫자를 올려 전체 재분석


def profile_facts(profile: dict[str, Any]) -> str:
    year = int(utc_now_iso()[:4])
    parts = [f"오늘 날짜: {utc_now_iso()[:10]}"]
    if profile.get("birth_year"):
        age = year - int(profile["birth_year"])
        parts.append(f"{year}년 만 나이: {age - 1}~{age}세")
    years = [int(y) for e in profile.get("education") or [] for y in re.findall(r"(?:19|20)\d{2}", e)]
    if years:
        parts.append(f"마지막 졸업 {max(years)}년, {year}년 기준 졸업 후 {year - max(years)}년")
    return ", ".join(parts)


def build_prompt(item: dict[str, Any], profile: dict[str, Any]) -> str:
    payload = {
        "id": item.get("id", ""),
        "source": item.get("source", ""),
        "organization": item.get("organization") or item.get("institution") or "",
        "title": item.get("title", ""),
        "deadline": item.get("deadline", ""),
        "source_url": item.get("source_url", ""),
        "announcement_text": (item.get("announcement_text") or "")[:3000],
        "pdf_text": (item.get("pdf_text") or "")[:8000],
    }
    return (
        "당신은 시각예술 작가의 공모전/레지던시/그랜트 적합성을 평가하는 분석가입니다.\n"
        "아래 공고 데이터를 읽고 반드시 순수 JSON 객체 하나만 반환하세요.\n"
        "필수 스키마:\n"
        "{\n"
        '  "summary_ko": "한국어 2~3문장 요약",\n'
        '  "deadline": "마감일 문자열 또는 -",\n'
        '  "eligibility": {"status": "eligible|ineligible|insufficient_information", "reason": "근거"},\n'
        '  "artistic_relevance": {"score": 0, "reason": "근거"},\n'
        '  "strategic_value": {"score": 0, "reason": "근거"},\n'
        '  "excluded": false,\n'
        '  "exclusion_reason": "",\n'
        '  "recommendation": "한 줄 행동 권고"\n'
        "}\n\n"
        "모든 score는 0~10 사이의 정수입니다.\n"
        "지원자는 회화(페인팅) 작가이며 설치는 부차적입니다. artistic_relevance 기준: "
        "회화 중심 8~10, 회화를 포함한 전 장르 6~8, 설치 중심(회화 불가) 3~4, "
        "조각 중심 0~2, 회화 제외 0.\n"
        "지역: Berlin, Thüringen, Nordhausen 거주자 대상이거나 international 또는 거주 제한 없음이면 지역 조건 충족. "
        "다른 주·도시 거주자만 대상이면 ineligible. 체류 기간에만 거주하면 되는 레지던시는 거주 제한이 아닙니다.\n"
        "나이·졸업 연차는 아래 계산값을 그대로 쓰세요. 'N년 이내'는 경과 연수가 N 이하이면 충족입니다.\n"
        f"{profile_facts(profile)}\n"
        "eligibility는 지원자 프로필의 나이·거주지·학력·매체를 공고 조건과 대조해 판단하고, "
        "확인할 수 없으면 insufficient_information.\n"
        "결과는 공개되므로 summary_ko, reason, recommendation 등 모든 문장에 지원자 개인정보를 쓰지 마세요.\n"
        f"지원자 프로필:\n{json.dumps(profile, ensure_ascii=False)}\n"
        f"공고 데이터:\n{json.dumps(payload, ensure_ascii=False)}"
    )


def call_gemini_rest(prompt: str, api_key: str, model: str = DEFAULT_MODEL, timeout: int = 60) -> dict[str, Any]:
    url = f"{API_BASE}/{model}:generateContent"
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
        },
    }
    resp = requests.post(
        url,
        headers={"x-goog-api-key": api_key},
        json=body,
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json()

    candidates = data.get("candidates") or []
    if not candidates:
        raise RuntimeError(f"Empty candidates from Gemini API: {data}")

    parts = ((candidates[0].get("content") or {}).get("parts")) or []
    raw_text = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)).strip()
    if not raw_text:
        raise RuntimeError(f"Empty text response from Gemini API: {data}")

    cleaned = raw_text
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()

    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise RuntimeError("Gemini response JSON is not an object")
    return parsed


def analyze_items(
    limit: Optional[int] = None,
    force: bool = False,
    model: str = DEFAULT_MODEL,
) -> dict[str, int]:
    api_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY 환경변수가 설정되어 있지 않습니다.")

    collected_payload = load_json(COLLECTED_PATH, {"items": []})
    items = collected_payload.get("items") if isinstance(collected_payload, dict) else []
    if not isinstance(items, list):
        items = []

    cache = load_analysis_cache()
    records: dict[str, Any] = dict(cache.get("records") or {})
    user_state = load_user_state()

    profile = load_profile()
    if not profile:
        raise RuntimeError("프로필 없음: PROFILE_JSON 확인")
    phash = hashlib.sha256((PROMPT_VERSION + json.dumps(profile, sort_keys=True)).encode()).hexdigest()[:12]

    analyzed = 0
    skipped = 0
    errors = 0

    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("missing_in_latest_scan"):
            continue

        opp_id = str(item.get("id") or "")
        content_hash = str(item.get("content_hash") or "")
        prev = records.get(opp_id) if isinstance(records.get(opp_id), dict) else {}

        if (
            not force
            and prev.get("analysis_status") == "ok"
            and prev.get("content_hash") == content_hash
            and prev.get("profile_hash") == phash
        ):
            skipped += 1
            continue

        if limit is not None and analyzed + errors >= limit:
            break
        time.sleep(5)  # 무료 한도 초과 완화

        try:
            parsed = call_gemini_rest(build_prompt(item, profile), api_key=api_key, model=model)
            records[opp_id] = {
                "content_hash": content_hash,
                "analysis_status": "ok",
                "profile_hash": phash,
                "model": model,
                "analyzed_at": utc_now_iso(),
                "summary_ko": parsed.get("summary_ko") or "",
                "deadline": parsed.get("deadline") or item.get("deadline") or "-",
                "eligibility": parsed.get("eligibility") if isinstance(parsed.get("eligibility"), dict) else {},
                "artistic_relevance": parsed.get("artistic_relevance") if isinstance(parsed.get("artistic_relevance"), dict) else {},
                "strategic_value": parsed.get("strategic_value") if isinstance(parsed.get("strategic_value"), dict) else {},
                "excluded": bool(parsed.get("excluded")),
                "exclusion_reason": parsed.get("exclusion_reason") or "",
                "recommendation": parsed.get("recommendation") or "",
            }
            analyzed += 1
            save_analysis_cache(records)
        except Exception as exc:
            errors += 1
            print(f"[gemini] {opp_id}: {str(exc)[:300]}")
            records[opp_id] = {
                "content_hash": content_hash,
                "analysis_status": "error",
                "model": model,
                "analyzed_at": utc_now_iso(),
                "error": str(exc)[:500],
            }
            save_analysis_cache(records)

    filtered_payload = build_filtered_payload(items, records, user_state)
    save_json_atomic(FILTERED_PATH, filtered_payload)

    return {"analyzed": analyzed, "skipped": skipped, "errors": errors}


def main() -> None:
    limit_env = os.environ.get("ANALYZE_LIMIT")
    limit = int(limit_env) if limit_env and limit_env.isdigit() else None
    force = os.environ.get("ANALYZE_FORCE", "").lower() in ("1", "true", "yes")
    stats = analyze_items(limit=limit, force=force, model=DEFAULT_MODEL)
    print(f"Done. analyzed={stats['analyzed']}, skipped={stats['skipped']}, errors={stats['errors']}")
    if stats["errors"] and not stats["analyzed"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
