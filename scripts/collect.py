import hashlib, json, os, re
from datetime import datetime, timezone
from pathlib import Path
import requests
from bs4 import BeautifulSoup
from google import genai
from google.genai import types

ROOT = Path(__file__).resolve().parent.parent

def load_json(name, default):
    p = ROOT / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default

def make_id(url: str, deadline: str) -> str:
    return hashlib.sha1(f"{url}|{deadline}".encode("utf-8")).hexdigest()[:12]

def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()

def prefilter(blob: str, rules: dict):
    low = blob.lower()
    for term in rules.get("exclude_terms", []):
        if term.lower() in low:
            return "reject", f"exclude_term:{term}"
    for term in rules.get("review_terms", []):
        if term.lower() in low:
            return "review", f"review_term:{term}"
    return "candidate", "ok"

def gemini_judge(client, model: str, profile: dict, item: dict) -> dict:
    schema = {
        "type": "OBJECT",
        "properties": {
            "verdict": {"type": "STRING", "enum": ["match", "review", "reject"]},
            "match_score": {"type": "INTEGER"},
            "summary_ko": {"type": "STRING"},
            "reasons": {"type": "ARRAY", "items": {"type": "STRING"}}
        },
        "required": ["verdict", "match_score", "summary_ko", "reasons"]
    }
    prompt = (
        "작가 프로필과 예술 공모/레지던시 공고를 비교해 판정하세요.\n"
        "spatial installation 이력은 있더라도 전면 배제하지 말고 애매하면 review로 두세요.\n"
        f"PROFILE: {json.dumps(profile, ensure_ascii=False)}\n"
        f"ITEM: {json.dumps(item, ensure_ascii=False)}"
    )
    resp = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=schema,
            temperature=0.2,
        ),
    )
    return json.loads(resp.text)

def fetch_bbk_stub(pages: int, timeout: int) -> list[dict]:
    # Step 5에서 실제 BBK HTML 파서로 교체
    return []

def main():
    cfg = load_json("config.json", {})
    profile = load_json("profile.json", {})
    rules = load_json("rules.json", {})
    prev = load_json("data/collected.json", {"items": []})
    prev_by_id = {x["id"]: x for x in prev.get("items", []) if "id" in x}

    raw_items = fetch_bbk_stub(cfg.get("bbk_pages", 2), cfg.get("timeout_sec", 20))
    api_key = os.environ.get("GEMINI_API_KEY")
    client = genai.Client(api_key=api_key) if api_key else None

    collected, filtered = [], []
    ai_calls = 0
    max_calls = cfg.get("max_gemini_calls_per_run", 30)

    for it in raw_items:
        url = it.get("url", "")
        deadline = it.get("deadline", "")
        item_id = make_id(url, deadline)
        body = f"{it.get('title','')} {it.get('organization','')} {it.get('excerpt','')}"
        h = text_hash(body)

        status, reason = prefilter(body, rules)
        cached = prev_by_id.get(item_id)

        if cached and cached.get("content_hash") == h and "ai" in cached:
            ai = cached["ai"]
        elif status != "reject" and client and ai_calls < max_calls:
            ai = gemini_judge(client, cfg.get("gemini_model", "gemini-2.5-flash"), profile, it)
            ai_calls += 1
        else:
            ai = {
                "verdict": "reject" if status == "reject" else "review",
                "match_score": 0 if status == "reject" else 3,
                "summary_ko": reason,
                "reasons": [reason],
            }

        record = {
            **it,
            "id": item_id,
            "content_hash": h,
            "prefilter_status": status,
            "prefilter_reason": reason,
            "verdict": ai["verdict"],
            "match_score": ai["match_score"],
            "summary_ko": ai["summary_ko"],
            "match_reasons": ai["reasons"],
            "ai": ai,
        }
        collected.append(record)
        if ai["verdict"] in ("match", "review"):
            filtered.append(record)

    now = datetime.now(timezone.utc).isoformat()
    (ROOT / "data").mkdir(exist_ok=True)
    (ROOT / "data/collected.json").write_text(
        json.dumps({"generated_at": now, "items": collected}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (ROOT / "data/filtered.json").write_text(
        json.dumps({"generated_at": now, "items": filtered}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

if __name__ == "__main__":
    main()
