# Sample run: one job advert, end to end

**This is output from the fake API and a fake website, not a real run.** The model replies are
scripted by `test_agent.py` (`PipelineTests`), and the token counts are made up by the fake server
(100 in / 20 out per agent step, 500 / 80 per call made inside a tool). It shows the order of the
tool calls, what each tool hands back, and that a second run on the same link is stopped by the
duplicate check. The tracker here is a temporary test file, not `data/applications.csv`.

Results of real runs on real adverts (model calls, cost, scores) are in the README, under
"Results".

```text
=== run 1: python agent.py "看看这个岗位：http://127.0.0.1:44361/job"
step 1: fetch_job_page({"url": "http://127.0.0.1:44361/job"}) -> {"page": "pages/127-0-0-1-44361-job-fc9a7502.txt", "title": "Graduate ML Engineer | Example Robotics", "chars": 809, "download_cut_short": false, "preview": "Graduate ML Engineer\nLocation: Leeds & re...  (in 100 / out 20 tokens, 0.04 s)
step 2: extract_jd({"page": "pages/127-0-0-1-44361-job-fc9a7502.txt"}) -> {"jd": "jd/127-0-0-1-44361-job-fc9a7502.json", "fields": {"title": "Graduate ML Engineer", "company": "Example Robotics", "location": "Leeds", "must_have": ["Python and PyTorch", "A degree in CS or si...  (in 100 / out 20 tokens, 0.01 s) + claude-haiku-5-5 in 500 / out 80
step 3: check_applied({"company": "Example Robotics"}) -> {"company": "Example Robotics", "in_tracker": false, "rows": [], "note": "status tells whether it was actually applied to; 'not applied' rows are only saved jobs"}  (in 100 / out 20 tokens, 0.0 s)
step 4: score_against_resume({"jd": "jd/127-0-0-1-44361-job-fc9a7502.json"}) -> {"company": "Example Robotics", "title": "Graduate ML Engineer", "score": 75, "requirements": [{"requirement": "Python and PyTorch", "kind": "must_have", "match": "partial", "evidence": "PyTorch (basi...  (in 100 / out 20 tokens, 0.04 s) + claude-sonnet-5-5 in 500 / out 80
step 5: append_application({"jd": "jd/127-0-0-1-44361-job-fc9a7502.json"}) -> {"added": {"company": "Example Robotics", "role": "Graduate ML Engineer", "deadline": "2026-12-05", "status": "not applied", "my_target": "", "url": "http://127.0.0.1:44361/job", "score": 75}, "backup...  (in 100 / out 20 tokens, 0.0 s)
step 6: end_turn  (in 100 / out 20 tokens, 0.0 s)

匹配度 75 分。要点 3 条都有简历原句支持。已加入投递表。
steps 6  input 600 tokens  output 120 tokens  ~$0.0043
  claude-sonnet-5-5: in 1100 / out 200 ~$0.0042;  claude-haiku-5-5: in 500 / out 80 ~$0.0001
--- tracker now:
# test tracker
company,role,deadline,status,my_target,url,score
Reply,Graduate AI Software Developer,rolling,not applied,2026-11-28,https://example.com/reply,
Example Robotics,Graduate ML Engineer,2026-12-05,not applied,,http://127.0.0.1:44361/job,75

=== run 2: python agent.py "看看这个岗位：http://127.0.0.1:44361/job"
step 1: fetch_job_page({"url": "http://127.0.0.1:44361/job"}) -> {"page": "pages/127-0-0-1-44361-job-fc9a7502.txt", "title": "Graduate ML Engineer | Example Robotics", "chars": 809, "download_cut_short": false, "preview": "Graduate ML Engineer\nLocation: Leeds & re...  (in 100 / out 20 tokens, 0.01 s)
step 2: extract_jd({"page": "pages/127-0-0-1-44361-job-fc9a7502.txt"}) -> {"jd": "jd/127-0-0-1-44361-job-fc9a7502.json", "fields": {"title": "Graduate ML Engineer", "company": "Example Robotics", "location": "Leeds", "must_have": ["Python and PyTorch", "A degree in CS or si...  (in 100 / out 20 tokens, 0.01 s) + claude-haiku-5-5 in 500 / out 80
step 3: check_applied({"company": "Example Robotics"}) -> {"company": "Example Robotics", "in_tracker": true, "rows": [{"company": "Example Robotics", "role": "Graduate ML Engineer", "status": "not applied"}], "note": "status tells whether it was actually ap...  (in 100 / out 20 tokens, 0.0 s)
step 4: score_against_resume({"jd": "jd/127-0-0-1-44361-job-fc9a7502.json"}) -> {"company": "Example Robotics", "title": "Graduate ML Engineer", "score": 75, "requirements": [{"requirement": "Python and PyTorch", "kind": "must_have", "match": "partial", "evidence": "PyTorch (basi...  (in 100 / out 20 tokens, 0.01 s) + claude-sonnet-5-5 in 500 / out 80
step 5: append_application({"jd": "jd/127-0-0-1-44361-job-fc9a7502.json"}) -> ERROR {"error": "already in the tracker, nothing written", "existing_row": {"company": "Example Robotics", "role": "Graduate ML Engineer", "status": "not applied", "url": "http://127.0.0.1:44361/job"}}  (in 100 / out 20 tokens, 0.0 s)
step 6: end_turn  (in 100 / out 20 tokens, 0.0 s)

匹配度 75 分。这个岗位已经在投递表里，没有重复写入。
steps 6  input 600 tokens  output 120 tokens  ~$0.0043
  claude-sonnet-5-5: in 1100 / out 200 ~$0.0042;  claude-haiku-5-5: in 500 / out 80 ~$0.0001
--- tracker now:
# test tracker
company,role,deadline,status,my_target,url,score
Reply,Graduate AI Software Developer,rolling,not applied,2026-11-28,https://example.com/reply,
Example Robotics,Graduate ML Engineer,2026-12-05,not applied,,http://127.0.0.1:44361/job,75

```
