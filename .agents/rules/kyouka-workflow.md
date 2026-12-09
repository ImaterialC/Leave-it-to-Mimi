trigger: always_on
description: Two-repo Git boundary and automatic Markdown report delivery to Kyouka-Reference.

- In `D:\Kyouka-Reference`: mirror every slice's Implementation Plan, final Walkthrough/QA report , and QA screenshots, then `git add`, `git commit`, and `git push` ONLY inside `D:\Kyouka-Reference`.
- Commit and push report artifacts inside `D:\Kyouka-Reference` (separate git repo) using clear, predictable filenames so Lead Gemini can read them directly.