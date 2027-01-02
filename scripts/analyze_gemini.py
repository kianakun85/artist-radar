+import hashlib, time
-DEFAULT_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
+DEFAULT_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
+
+def load_profile() -> dict:
+    raw = os.environ.get("PROFILE_JSON", "").strip()
+    return json.loads(raw) if raw else load_json(ROOT / "profile.json", {})

-def build_prompt(item):
+def build_prompt(item, profile):
-        "pdf_text": (item.get("pdf_text") or "")[:3000],
+        "pdf_text": (item.get("pdf_text") or "")[:8000],
-        f"공고 데이터:\n{json.dumps(payload, ensure_ascii=False)}"
+        "eligibility는 지원자 프로필의 나이·거주지·학력·매체를 공고 조건과 대조해 판단하고, "
+        "확인할 수 없으면 insufficient_information.\n"
+        "결과는 공개되므로 reason에는 공고 조건만 쓰고 지원자 개인정보는 쓰지 마세요.\n"
+        f"지원자 프로필:\n{json.dumps(profile, ensure_ascii=False)}\n"
+        f"공고 데이터:\n{json.dumps(payload, ensure_ascii=False)}"

-        params={"key": api_key},
+        headers={"x-goog-api-key": api_key},

 # analyze_items()
+    profile = load_profile()
+    if not profile:
+        raise RuntimeError("프로필 없음: PROFILE_JSON 확인")
+    phash = hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()[:12]
             and prev.get("content_hash") == content_hash
+            and prev.get("profile_hash") == phash
-        if limit is not None and analyzed >= limit:
+        if limit is not None and analyzed + errors >= limit:
             break
+        time.sleep(5)  # 무료 한도 초과 완화
-            parsed = call_gemini_rest(build_prompt(item), api_key=api_key, model=model)
+            parsed = call_gemini_rest(build_prompt(item, profile), api_key=api_key, model=model)
                 "content_hash": content_hash,
+                "profile_hash": phash,     # 성공 기록에 추가
         except Exception as exc:
             errors += 1
+            print(f"[gemini] {opp_id}: {str(exc)[:300]}")

 # main() 마지막
+    if stats["errors"] and not stats["analyzed"]:
+        sys.exit(1)
