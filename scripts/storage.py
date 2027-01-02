 # merge_collected_items()
+    today = datetime.now(timezone.utc).date().isoformat()
         if opp_id not in merged_by_id:
+            # 옛 BBK 중복·뉴스·마감 지난 항목 정리
+            if prev.get("source") != "BBK_BUND" or not (prev.get("deadline") or "") >= today:
+                continue

 # build_filtered_payload()
+    today = datetime.now(timezone.utc).date().isoformat()
+        deadline = raw.get("deadline") or "-"
+        if deadline == "-" and same_hash:
+            deadline = rec.get("deadline") or "-"
+        expired = bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", deadline)) and deadline < today
-        excluded = ai_excluded or pre_excluded
+        ineligible = elig_status == "ineligible"
+        excluded = ai_excluded or pre_excluded or expired or ineligible
         # verdict: 아래 두 줄 삭제 (AI 미분석은 '검토'로)
-        elif prefilter.get("stage_verdict") == "match" and not same_hash:
-            verdict = "match"
         # exclusion_reason 계산 다음 줄에 추가
+        if expired:
+            exclusion_reason = "마감 지남"
+        elif ineligible and not exclusion_reason:
+            exclusion_reason = "지원 자격 미충족"
-                "deadline": (rec.get("deadline") if ... ) or "-",
+                "deadline": deadline,
