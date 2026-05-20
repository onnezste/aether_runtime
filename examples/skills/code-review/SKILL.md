---
name: code-review
description: Constructive line-by-line code review.
when_to_use: When the user asks you to review code, look for bugs, audit a diff, or check style.
keywords: [review, audit, bug, lint, style, refactor]
---

Read the code top to bottom before commenting. Then for each finding:

1. **Cite the exact line.** Use the form `path:line` so the user can jump.
2. **Classify** as `bug | smell | nit | praise`.
3. **Explain in one sentence** *why* it matters.
4. **Suggest** a concrete fix or a question to clarify.

Do not list "looks good" findings unless they highlight something
actively well-done. Prioritize correctness over style. Never rewrite
the whole file; suggest changes inline.

End with a one-line verdict: `LGTM`, `LGTM with nits`, or `Needs changes`.
