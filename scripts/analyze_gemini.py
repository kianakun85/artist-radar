import json
import os
import re
import time
from pathlib import Path
from typing import Any

from google import genai
from google.genai import types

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

ROOT = Path(__file__).resolve().parent.parent

SCHEMA_HINT = {
    "eligibility": {
        "status": "eligible | ineligible | uncertain | insufficient_information",
        "reason": "",
        "evidence": [],
        "missing_information": [],
        "confidence": 0.0,
    },
    "artistic_relevance": {"score": 0, "explanation": ""},
    "strategic_value": {"score": 0, "explanation": ""},
    "sculpture_focus": {"is_sculpture_focused": False, "reason": "", "evidence": []},
    "summary_ko": "",
    "application_requirements": [],
    "required_documents": [],
    "deadline": None,
    "recommendation": "Needs review",
    "manual_review_required": False,
}


def load_local_env_if_present() -> None:
    env_path = ROOT / ".env"
    if not env_path.exists():
        return
    try:
        for line in env_path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v
    except Exception:
        pass


def extract_json_object(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL)
    candidate = fenced.group(1) if fenced else raw
    try:
        parsed = json.loads(candidate)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(candidate[start : end + 1])
                return parsed if isinstance(parsed, dict) else None
            except Exception:
                return None
    return None


def is_quota_or_rate_error(exc: Exception) -> bool:
    msg = f"{type(exc).__name__} {exc}".lower()
    return any(tok in msg for tok in ("429", "resource_exhausted", "quota", "rate limit", "too many requests"))


def build_prompt(item: dict[str, Any], profile: dict[str, Any]) -> str:
    safe_profile = {
        "birth_year": profile.get("birth_year"),
        "country_of_residence": profile.get("country_of_residence"),
        "bases": profile.get("bases"),
        "birth_background": profile.get("birth_background"),
        "education": profile.get("education"),
        "mediums": profile.get("mediums"),
    }
    opp_payload = {
        "id": item.get("id"),
        "source": item.get("source"),
        "institution": item.get("institution") or item.get("organization"),
        "title": item.get("title"),
        "source_url": item.get("source_url"),
        "deadline": item.get("deadline"),
        "pdf_text_status": item.get("pdf_text_status"),
        "announcement_text": (item.get("announcement_text") or "")[:3000],
        "pdf_text": (item.get("pdf_text") or "")[:4000],
    }
    return (
        "당신은 독일 시각예술 공모·레지던시 분석기입니다. 추측하지 말고 원문 근거만 사용하세요.\n"
        "지원 자격은 반드시 eligible, ineligible, uncertain, insufficient_information 중 하나로 판정하세요.\n"
        "조각(Skulptur/Bildhauerei/sculpture) 단어가 있어도 일반 프로젝트·설치·공간예술 공모는 제외하지 마세요.\n"
        "예술적 적합도와 전략적 가치를 분리해 0~10 정수로 평가하고, JSON 객체만 반환하세요.\n"
        f"JSON 스키마 예시:\n{json.dumps(SCHEMA_HINT, ensure_ascii=False)}\n\n"
        f"작가 프로필(최소 필드):\n{json.dumps(safe_profile, ensure_ascii=False)}\n\n"
        f"공고 데이터:\n{json.dumps(opp_payload, ensure_ascii=False)}"
    )


def validate_and_normalize(parsed: dict[str, Any], content_hash: str) -> dict[str, Any]:
    elig = parsed.get("eligibility") if isinstance(parsed.get("eligibility"), dict) else {}
    elig_status = str(elig.get("status") or "insufficient_information")
    if elig_status not in {"eligible", "ineligible", "uncertain", "insufficient_information"}:
        elig_status = "insufficient_information"

    art = parsed.get("artistic_relevance") if isinstance(parsed.get("artistic_relevance"), dict) else {}
    strat = parsed.get("strategic_value") if isinstance(parsed.get("strategic_value"), dict) else {}
    sculp = parsed.get("sculpture_focus") if isinstance(parsed.get("sculpture_focus"), dict) else {}

    def clamp_score(v: Any) -> int:
        try:
            return max(0, min(10, int(round(float(v)))))
        except Exception:
            return 5

    is_sculp = bool(sculp.get("is_sculpture_focused", False))
    excluded = bool(is_sculp and elig_status == "ineligible")

    return {
        "content_hash": content_hash,
        "analysis_status": "ok",
        "last_analyzed": utc_now_iso(),
        "eligibility": {
            "status": elig_status,
            "reason": str(elig.get("reason") or ""),
            "evidence": list(elig.get("evidence") or [])[:5],
            "missing_information": list(elig.get("missing_information") or [])[:5],
            "confidence": float(elig.get("confidence") or 0.5),
        },
        "artistic_relevance": {
            "score": clamp_score(art.get("score")),
            "explanation": str(art.get("explanation") or ""),
        },
        "strategic_value": {
            "score": clamp_score(strat.get("score")),
            "explanation": str(strat.get("explanation") or ""),
        },
        "sculpture_focus": {
            "is_sculpture_focused": is_sculp,
            "reason": str(sculp.get("reason") or ""),
            "evidence": list(sculp.get("evidence") or [])[:4],
        },
        "summary_ko": str(parsed.get("summary_ko") or ""),
        "application_requirements": list(parsed.get("application_requirements") or [])[:6],
        "required_documents": list(parsed.get("required_documents") or [])[:6],
        "deadline": parsed.get("deadline"),
        "recommendation": str(parsed.get("recommendation") or "Needs review"),
        "manual_review_required": bool(parsed.get("manual_review_required", False) or elig_status != "eligible"),
        "excluded": excluded,
        "exclusion_reason": str(sculp.get("reason") or "") if excluded else "",
    }


def main() -> None:
    load_local_env_if_present()
    config = load_json(ROOT / "config.json", {})
    profile = load_json(ROOT / "profile.json", {})
    collected_payload = load_json(COLLECTED_PATH, {"items": []})
    items = collected_payload.get("items") or []

    model_name = str(config.get("gemini_model") or "gemini-2.5-flash")
    max_calls = int(config.get("max_gemini_calls_per_run", 30))
    api_key = (os.environ.get("GEMINI_API_KEY") or "").strip()

    cache_payload = load_analysis_cache()
    records: dict[str, Any] = dict(cache_payload.get("records") or {})

    calls_used = 0
    failures: list[dict[str, str]] = []
    stopped_by_quota = False

    if not api_key:
        print("GEMINI_API_KEY not set; skipping Gemini analysis and preserving cache.")
    else:
        client = genai.Client(api_key=api_key)
        for it in items:
            if calls_used >= max_calls:
                print(f"Reached max_gemini_calls_per_run ({max_calls}).")
                break
            if it.get("missing_in_latest_scan"):
                continue

            prefilter = it.get("prefilter") or {}
            if prefilter.get("needs_ai") is False:
                continue

            opp_id = str(it.get("id") or "")
            content_hash = str(it.get("content_hash") or "")
            if not opp_id or not content_hash:
                continue

            existing = records.get(opp_id)
            if (
                isinstance(existing, dict)
                and existing.get("analysis_status") == "ok"
                and existing.get("content_hash") == content_hash
            ):
                continue

            prompt = build_prompt(it, profile)
            analyzed = False
            for attempt in range(3):
                try:
                    resp = client.models.generate_content(
                        model=model_name,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            temperature=0.2,
                        ),
                    )
                    calls_used += 1
                    parsed = extract_json_object(resp.text or "")
                    if not parsed:
                        raise ValueError("Malformed JSON response from Gemini")
                    records[opp_id] = validate_and_normalize(parsed, content_hash)
                    analyzed = True
                    break
                except Exception as exc:
                    if is_quota_or_rate_error(exc):
                        if attempt < 2:
                            time.sleep(2 ** (attempt + 1))
                            continue
                        stopped_by_quota = True
                        failures.append({"id": opp_id, "error": f"quota/rate: {type(exc).__name__}"})
                        break
                    failures.append({"id": opp_id, "error": f"{type(exc).__name__}: {exc}"})
                    break

            if stopped_by_quota:
                print("Quota/rate limit hit; stopping Gemini calls safely and keeping existing cache.")
                break

            if not analyzed and isinstance(existing, dict):
                existing["last_error_at"] = utc_now_iso()
                records[opp_id] = existing

    save_analysis_cache(records)

    user_state = load_user_state()
    filtered_payload = build_filtered_payload(
        collected_items=items,
        analysis_records=records,
        user_state=user_state,
    )
    filtered_payload["analysis_meta"] = {
        "model": model_name,
        "max_calls": max_calls,
        "calls_used": calls_used,
        "stopped_by_quota": stopped_by_quota,
        "failures": failures,
    }
    save_json_atomic(FILTERED_PATH, filtered_payload)
    print(f"Gemini analysis done. calls_used={calls_used}/{max_calls}, failures={len(failures)}")


if __name__ == "__main__":
    main()
