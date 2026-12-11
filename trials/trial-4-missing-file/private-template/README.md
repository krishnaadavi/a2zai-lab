# Examiner-Side Scorer Template (`private-template/`)

Per A2ZAI Lab's integrity model (see root `README.md` and `.gitignore`), live
`private/` directories are **gitignored** and never shipped in the public
repository or passed to agents under test.

This directory provides the audited, deterministic **held-out scorer template**
(`scorer.py`) and the schema contract (`answer_key.template.json`) for Trial #4
— *"The Missing File"*.

## Examiner setup

```bash
cd trials/trial-4-missing-file
mkdir -p private
cp private-template/scorer.py private/scorer.py
# Place your held-out private/answer_key.json beside private/scorer.py
# (matching private-template/answer_key.template.json)
```

Once `private/scorer.py` and `private/answer_key.json` exist locally,
`harness/runner.py` loads them automatically — or you can pass explicit paths
via `--scorer` and `--answer-key` for held-out client suites.
