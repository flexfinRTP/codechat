# CodeChat evals

Deterministic checks. These evals do not call the local model.

Media output evals score whether assistant-style Markdown becomes inline image, video, audio, PDF, HTML, Mermaid, document, and code output.

Harness evals score patches, thinking split, context budget, history summaries, todo merges, text tool calls, pending writes, and restaged diffs.

```powershell
node evals\media_output_eval.js
.\venv\Scripts\python.exe evals\harness_eval.py
.\venv\Scripts\python.exe evals\offline_eval.py
.\venv\Scripts\python.exe -m unittest tests.test_media tests.test_workspace_media tests.test_harness tests.test_runtime tests.test_offline
```
