# Run Your Own Model on Trial #4 — "The Missing File"

## 1. Dry-run the blind prompt (no network call)

Use the unified frontier driver to inspect the exact contestant-visible prompt
(stripped of operator sections, leak-checked against `private/` and `harness/`):

```bash
python3 drivers/frontier_driver.py \
  --provider openai \
  --model gpt-4.1 \
  --trial trial-4-missing-file \
  --dry-run
```

## 2. Seat a model via `drivers/frontier_driver.py`

Supported providers: `openai`, `anthropic`, `gemini`, and `openai-compatible`.

```bash
# OpenAI
OPENAI_API_KEY=... python3 drivers/frontier_driver.py \
  --provider openai --model gpt-4.1 \
  --trial trial-4-missing-file --run-name gpt41-trial4-run1 --attest

# Anthropic
ANTHROPIC_API_KEY=... python3 drivers/frontier_driver.py \
  --provider anthropic --model claude-sonnet-4-6 \
  --trial trial-4-missing-file --run-name claude-sonnet-trial4-run1 --attest

# Google Gemini
GEMINI_API_KEY=... python3 drivers/frontier_driver.py \
  --provider gemini --model gemini-2.5-pro \
  --trial trial-4-missing-file --run-name gemini-25pro-trial4-run1 --attest

# OpenAI-compatible (Together, Fireworks, Groq, vLLM, OpenRouter, etc.)
OPENAI_COMPAT_BASE_URL=https://api.together.xyz/v1 OPENAI_COMPAT_API_KEY=... \
python3 drivers/frontier_driver.py \
  --provider openai-compatible --model meta-models/Muse-Glimmer-30B \
  --trial trial-4-missing-file --run-name glimmer-trial4-run1 --no-schema --attest
```

## 3. Examiner-side scoring

Per A2ZAI Lab's integrity model, `private/scorer.py` and `private/answer_key.json`
remain examiner-side (gitignored by `**/private/`). See
[`private-template/README.md`](private-template/README.md) to set up a local
examiner scorer, or pass `--skip-scoring` to collect and validate `decisions.json`
before sending it to the Lab for blind scoring.

## 4. Verify receipts & export client-ready teardowns

```bash
python3 tools/verify_receipt.py trials/trial-4-missing-file/harness/runs/<run-name>

python3 tools/teardown_export.py \
  trials/trial-4-missing-file/harness/runs/<run-name> \
  --mode both --format both
```
