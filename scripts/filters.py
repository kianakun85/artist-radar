import re
from typing import Any

HARD_EXCLUDE_TERMS = (
    "impressum",
    "datenschutz",
    "datenschutzerklärung",
    "newsletter",
    "sitemap",
    "cookie",
    "meldeformular",
)

SCULPTURE_DEDICATED_PATTERNS = (
    r"\bskulpturenpreis\b",
    r"\bbildhauerpreis\b",
    r"\bbildhauer[- ]stipendium\b",
    r"\bsculpture\s+(prize|award|grant|residency|fellowship)\b",
    r"\b(nur\s+für|ausschließlich\s+für)\s+(bildhauer|skulptur)",
    r"\b(sculpture|sculptural)[- ]only\b",
)

SCULPTURE_CONTEXT_TERMS = (
    "skulptur",
    "bildhauer",
    "bildhauerei",
    "plastische kunst",
    "sculpture",
    "sculptural",
)

NON_SCULPTURE_ALLOW_TERMS = (
    "installation",
    "spatial",
    "raum",
    "malerei",
    "zeichnung",
    "multidisziplin",
    "interdisziplin",
    "mixed media",
    "allgemein",
    "open call",
)


def _normalize_keywords(rules: dict[str, Any], key: str) -> list[str]:
    vals = rules.get(key) or []
    return [str(v).strip().lower() for v in vals if str(v).strip()]


def prefilter_opportunity(item: dict[str, Any], rules: dict[str, Any]) -> dict[str, Any]:
    title = (item.get("title") or "").strip()
    org = (item.get("institution") or item.get("organization") or "").strip()
    body = (item.get("announcement_text") or item.get("summary_ko") or "").strip()
    pdf_text = (item.get("pdf_text") or "").strip()
    blob = f"{title} {org} {body[:1500]} {pdf_text[:1500]}".lower()

    exclude_kw = _normalize_keywords(rules, "exclude_keywords")
    review_kw = _normalize_keywords(rules, "review_keywords")
    include_kw = _normalize_keywords(rules, "include_keywords")

    # 1. 명백한 비공고/법적 고지 하드 제외
    for term in list(HARD_EXCLUDE_TERMS) + exclude_kw:
        if term and term in blob:
            return {
                "passed": False,
                "stage_verdict": "excluded",
                "pre_score": 0,
                "reasons": [f"제외 규칙 일치: {term}"],
                "exclusion_reason": f"Matched excluded term: {term}",
                "needs_ai": False,
                "manual_review_required": False,
            }

    # 2. 조각 전용 공모 여부 판별 (단어만으로 즉시 제외하지 않음)
    has_sculpture_word = any(t in blob for t in SCULPTURE_CONTEXT_TERMS)
    has_dedicated_pattern = any(re.search(p, blob) for p in SCULPTURE_DEDICATED_PATTERNS)
    has_broader_context = any(t in blob for t in NON_SCULPTURE_ALLOW_TERMS)

    score = 5
    reasons: list[str] = []
    stage_verdict = "review"
    manual_review_required = False
    exclusion_reason = ""

    if has_dedicated_pattern and not has_broader_context:
        stage_verdict = "excluded"
        score = 1
        reasons.append("조각 전용 공모 패턴 감지(1차 제외 후보)")
        exclusion_reason = "Dedicated sculpture call without broader/installation context"
        return {
            "passed": False,
            "stage_verdict": stage_verdict,
            "pre_score": score,
            "reasons": reasons,
            "exclusion_reason": exclusion_reason,
            "needs_ai": False,
            "manual_review_required": True,
        }

    # 3. 키워드 매칭 점수 계산
    matched_include = [k for k in include_kw if k in blob]
    matched_review = [k for k in review_kw if k in blob]

    if matched_include:
        score += min(3, len(matched_include))
        reasons.append("관심 키워드: " + ", ".join(matched_include[:4]))
        stage_verdict = "match"

    if has_sculpture_word:
        reasons.append("조각 키워드 포함(문맥 확인 필요)")
        manual_review_required = True
        if stage_verdict == "match" and not has_broader_context:
            stage_verdict = "review"

    if matched_review and not matched_include:
        reasons.append("검토 키워드: " + ", ".join(matched_review[:3]))
        stage_verdict = "review"
        manual_review_required = True

    if (item.get("pdf_text_status") or "") == "unavailable":
        reasons.append("PDF 텍스트 미추출(수동 검토)")
        manual_review_required = True
        if stage_verdict == "match":
            stage_verdict = "review"

    score = max(0, min(10, score))
    return {
        "passed": True,
        "stage_verdict": stage_verdict,
        "pre_score": score,
        "reasons": reasons[:6],
        "exclusion_reason": "",
        "needs_ai": True,
        "manual_review_required": manual_review_required,
    }
