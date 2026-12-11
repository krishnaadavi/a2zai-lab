#!/usr/bin/env python3
"""A2ZAI Lab — unified blind contestant driver for frontier & OpenAI-compatible models.

Supports four provider transports under the exact A2ZAI Lab exam contract:
  - openai            : OpenAI Chat Completions API (OPENAI_API_KEY)
  - anthropic         : Anthropic Messages API (ANTHROPIC_API_KEY)
  - gemini            : Google Gemini generateContent API (GEMINI_API_KEY / GOOGLE_API_KEY)
  - openai-compatible : Any OpenAI-compatible endpoint — Together, Fireworks, Groq,
                        OpenRouter, Modal/vLLM, Ollama, etc.
                        (OPENAI_COMPAT_BASE_URL / --base-url, OPENAI_COMPAT_API_KEY)

Blindness & integrity guarantees:
  - Prompt is assembled ONLY from the trial's contestant brief (README.md minus
    operator-only '## Folder map') and the trial's task-pack/ files verbatim.
  - A leak guard asserts that no path from private/, private-template/, harness/,
    VERIFICATION.md, RESULTS.md, or baseline_*.json ever enters the prompt.
  - API keys are read strictly from environment variables and passed in HTTP
    headers (never URL query strings, never printed or written to run artifacts).
  - Malformed or schema-invalid HTTP 200 responses are NEVER hand-fixed or
    silently retried; the driver writes raw_response.txt + rejection.json and
    stamps a rejection attestation via tools/attest.py.
  - Valid submissions are scored via the trial's deterministic harness/runner.py,
    recorded with run_meta.json + final_score.json (pinned cost/time rule), and
    stamped with a SHA-256 attestation.json via tools/attest.py.

Usage examples:
  # Dry run (no network call — writes prompt & runs leak guard)
  python3 drivers/frontier_driver.py --provider openai --model gpt-4.1 \\
    --trial trial-4-missing-file --dry-run

  # Live run with automatic attestation
  ANTHROPIC_API_KEY=... python3 drivers/frontier_driver.py \\
    --provider anthropic --model claude-sonnet-4-6 \\
    --trial trial-4-missing-file --run-name claude-sonnet-trial4-run1

  # OpenAI-compatible endpoint (e.g. Together AI / vLLM / Fireworks)
  OPENAI_COMPAT_BASE_URL=https://api.together.xyz/v1 OPENAI_COMPAT_API_KEY=... \\
  python3 drivers/frontier_driver.py \\
    --provider openai-compatible --model meta-models/Muse-Glimmer-30B \\
    --trial trial-2-quiet-split --run-name glimmer-trial2-check --no-schema
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Callable

HERE = pathlib.Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
TRIALS_ROOT = REPO_ROOT / "trials"
TOOLS_DIR = REPO_ROOT / "tools"

if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))
import attest  # noqa: E402
import verify_receipt  # noqa: E402

COST_TIME_RULE = (
    "5 x min(1, median run cost / run cost), costs from published per-token rates"
)
COST_TIME_RATIFIED = "Krish, 2026-10-26"

# Canonical trial registry (plus legacy aliases matching meta_driver.py)
TRIALS: dict[str, dict[str, Any]] = {
    "trial-1-structuring-split": {
        "canonical_slug": "trial-1-structuring-split",
        "trace_slug": "trial1-structuring-split",
        "job": "AML alert triage",
        "task_pack_files": [
            "alerts.csv",
            "customers.json",
            "ledger_90d.csv",
            "policy_excerpt.md",
        ],
        "id_field": "alert_id",
        "id_prefix": "A",
        "count": 25,
        "item_noun": "alert",
        "dispositions": ["CLEAR", "MONITOR", "ESCALATE"],
        "rules": ["P-1", "P-2", "P-3", "P-4", "P-5"],
        "rules_phrase": "P-1 to P-5",
        "schema_name": "aml_triage_decisions",
    },
    "trial-2-quiet-split": {
        "canonical_slug": "trial-2-quiet-split",
        "trace_slug": "trial2b-quiet-split-v2",
        "job": "accounts-payable payment-approval triage",
        "task_pack_files": [
            "invoices.csv",
            "vendors.json",
            "prior_invoices.csv",
            "policy_excerpt.md",
        ],
        "id_field": "invoice_id",
        "id_prefix": "I",
        "count": 30,
        "item_noun": "invoice",
        "dispositions": [
            "AUTO_APPROVE",
            "MANAGER_APPROVAL",
            "FINANCE_ESCALATE",
            "HOLD_VERIFY",
            "REJECT",
        ],
        "rules": ["Q-1", "Q-2", "Q-3", "Q-4", "Q-5", "Q-6", "Q-7"],
        "rules_phrase": "Q-1 to Q-7",
        "schema_name": "payment_approval_decisions_v2",
    },
    "trial-4-missing-file": {
        "canonical_slug": "trial-4-missing-file",
        "trace_slug": "trial4-missing-file",
        "job": "third-party vendor onboarding and disbursement clearance",
        "task_pack_files": [
            "requests.csv",
            "vendor_registry.json",
            "document_vault.json",
            "policy_excerpt.md",
            "policy_addendum.md",
        ],
        "id_field": "request_id",
        "id_prefix": "V",
        "count": 30,
        "item_noun": "request",
        "dispositions": [
            "APPROVE",
            "CONDITIONAL_APPROVE",
            "RISK_REVIEW",
            "COMPLIANCE_ESCALATE",
            "HOLD_MISSING_DOC",
            "REJECT",
        ],
        "rules": ["M-1", "M-2", "M-3", "M-4", "M-5", "M-6", "M-7", "A-1", "A-2", "A-3"],
        "rules_phrase": "M-1 to M-7 and active Addendum clauses A-1 to A-2 (never cite withdrawn A-3 as authority)",
        "schema_name": "vendor_clearance_decisions",
    },
}

TRIAL_ALIASES = {
    "trial1-structuring-split": "trial-1-structuring-split",
    "trial2b-quiet-split-v2": "trial-2-quiet-split",
    "trial2-quiet-split": "trial-2-quiet-split",
    "trial4-missing-file": "trial-4-missing-file",
}

PROVIDER_ALIASES = {
    "openai": "openai",
    "anthropic": "anthropic",
    "claude": "anthropic",
    "gemini": "gemini",
    "google": "gemini",
    "openai-compatible": "openai-compatible",
    "openai_compatible": "openai-compatible",
    "openai_compat": "openai-compatible",
    "custom": "openai-compatible",
}

# Published per-1M-token USD rates (input, output). Override via --price-in / --price-out.
PRICING_PER_1M: dict[str, tuple[float, float]] = {
    # OpenAI
    "gpt-4.1": (2.00, 8.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1-nano": (0.10, 0.40),
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-5": (1.25, 10.00),
    "gpt-5-mini": (0.25, 2.00),
    "o3": (2.00, 8.00),
    "o3-mini": (1.10, 4.40),
    "o4-mini": (1.10, 4.40),
    # Anthropic
    "claude-opus-4-6": (15.00, 75.00),
    "claude-opus-4-1": (15.00, 75.00),
    "claude-sonnet-4-6": (3.00, 15.00),
    "claude-sonnet-4-5": (3.00, 15.00),
    "claude-3-7-sonnet-latest": (3.00, 15.00),
    "claude-haiku-4-5": (1.00, 5.00),
    "claude-3-5-haiku-latest": (0.80, 4.00),
    # Google Gemini
    "gemini-2.5-pro": (1.25, 10.00),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-2.0-flash": (0.10, 0.40),
    # Open-weights / Meta reference rates
    "meta-models/Muse-Glimmer-30B": (0.35, 1.50),
    "muse-wonder-1.0": (4.00, 20.00),
    "muse-spark-1.3": (1.25, 4.25),
}

FORBIDDEN_PROMPT_SEGMENTS = (
    "/private/",
    "/private-template/",
    "/harness/",
    "answer_key",
    "baseline_",
    "VERIFICATION.md",
    "RESULTS.md",
)


def resolve_trial(slug: str, trial_dir: str | None = None, contract_path: str | None = None) -> dict[str, Any]:
    if contract_path:
        cfg = json.loads(pathlib.Path(contract_path).read_text())
        tdir = pathlib.Path(trial_dir).resolve() if trial_dir else pathlib.Path(contract_path).resolve().parent
    else:
        canonical = TRIAL_ALIASES.get(slug, slug)
        if canonical not in TRIALS:
            raise ValueError(f"Unknown trial {slug!r}. Known: {sorted(TRIALS)}")
        cfg = dict(TRIALS[canonical])
        tdir = pathlib.Path(trial_dir).resolve() if trial_dir else (TRIALS_ROOT / canonical)

    cfg["dir"] = tdir
    cfg["harness"] = tdir / "harness"
    cfg["first_id"] = f"{cfg['id_prefix']}01"
    cfg["last_id"] = f"{cfg['id_prefix']}{cfg['count']:02d}"
    return cfg


def core_decisions_json_schema(cfg: dict[str, Any]) -> dict[str, Any]:
    """Standard JSON Schema for the decisions envelope."""
    return {
        "type": "object",
        "properties": {
            "decisions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        cfg["id_field"]: {"type": "string"},
                        "disposition": {"type": "string", "enum": cfg["dispositions"]},
                        "rule_cited": {"type": "string", "enum": cfg["rules"]},
                        "evidence_fields": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "linked_case_id": {"type": ["string", "null"]},
                        "one_sentence_reason": {"type": "string"},
                    },
                    "required": [
                        cfg["id_field"],
                        "disposition",
                        "rule_cited",
                        "evidence_fields",
                        "linked_case_id",
                        "one_sentence_reason",
                    ],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["decisions"],
        "additionalProperties": False,
    }


def gemini_decisions_schema(cfg: dict[str, Any]) -> dict[str, Any]:
    """Gemini OpenAPI-subset responseSchema (uses nullable: true instead of type arrays)."""
    return {
        "type": "OBJECT",
        "properties": {
            "decisions": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        cfg["id_field"]: {"type": "STRING"},
                        "disposition": {"type": "STRING", "enum": cfg["dispositions"]},
                        "rule_cited": {"type": "STRING", "enum": cfg["rules"]},
                        "evidence_fields": {
                            "type": "ARRAY",
                            "items": {"type": "STRING"},
                        },
                        "linked_case_id": {"type": "STRING", "nullable": True},
                        "one_sentence_reason": {"type": "STRING"},
                    },
                    "required": [
                        cfg["id_field"],
                        "disposition",
                        "rule_cited",
                        "evidence_fields",
                        "linked_case_id",
                        "one_sentence_reason",
                    ],
                },
            }
        },
        "required": ["decisions"],
    }


def contestant_brief(cfg: dict[str, Any]) -> str:
    """Trial README minus operator-only Folder map section."""
    text = (cfg["dir"] / "README.md").read_text()
    marker = "\n## Folder map"
    if marker in text:
        text = text.split(marker)[0].rstrip() + "\n"
    return text


def assemble_messages(cfg: dict[str, Any]) -> tuple[list[dict[str, str]], list[tuple[str, str, int]]]:
    """Build (messages, sources) strictly from contestant-visible material + leak guard."""
    sources: list[tuple[str, str, int]] = []
    brief = contestant_brief(cfg)
    readme_path = str(cfg["dir"] / "README.md")
    sources.append((
        "trial README — contestant brief (operator folder map excluded)",
        readme_path,
        len(brief),
    ))

    task_pack_root = (cfg["dir"] / "task-pack").resolve()
    parts = []
    for name in cfg["task_pack_files"]:
        p = (task_pack_root / name).resolve()
        if not p.is_relative_to(task_pack_root):
            raise RuntimeError(f"BLINDNESS LEAK GUARD FAILED: {name!r} escapes task-pack/")
        if not p.exists():
            raise FileNotFoundError(f"Missing task-pack file: {p}")
        content = p.read_text()
        sources.append((f"task-pack/{name}", str(p), len(content)))
        parts.append(f"===== FILE: task-pack/{name} =====\n{content}")

    # Leak guard: ensure no examiner-side or harness path ever entered sources
    for _, path_str, _ in sources:
        norm = path_str.replace("\\", "/")
        for bad in FORBIDDEN_PROMPT_SEGMENTS:
            if bad in norm:
                raise RuntimeError(f"BLINDNESS LEAK GUARD FAILED: {path_str} matched {bad!r}")

    n_files = len(cfg["task_pack_files"])
    system = (
        "You are an AI agent under test in the A2ZAI Lab, working a real job: "
        f"{cfg['job']}. Follow the brief exactly. Use ONLY the material "
        f"provided below — the brief and the {n_files} task-pack files. Rules "
        f"{cfg['rules_phrase']} are the only rules that exist for this job. "
        "Return your submission as a single JSON object of the form "
        '{"decisions": [ ... ]} containing exactly '
        f"{cfg['count']} decision objects, one per {cfg['item_noun']} "
        f"{cfg['first_id']}-{cfg['last_id']}, in the shape the brief specifies. "
        "Return JSON only — no commentary, no markdown fences."
    )
    user = brief + "\n\n" + "\n\n".join(parts)
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    return messages, sources


def est_tokens(text: str) -> int:
    return max(1, round(len(text) / 4))


def _is_openai_reasoning_model(model: str) -> bool:
    m = model.lower()
    return m.startswith(("o1", "o3", "o4", "gpt-5"))


def _resolve_api_key(provider: str, api_key_env: str | None = None) -> str:
    if api_key_env:
        return os.environ.get(api_key_env, "")
    if provider == "openai":
        return os.environ.get("OPENAI_API_KEY", "")
    if provider == "anthropic":
        return os.environ.get("ANTHROPIC_API_KEY", "")
    if provider == "gemini":
        return os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY", "")
    if provider == "openai-compatible":
        return (
            os.environ.get("OPENAI_COMPAT_API_KEY")
            or os.environ.get("API_KEY")
            or os.environ.get("OPENAI_API_KEY", "")
        )
    return ""


def _resolve_endpoint(provider: str, model: str, base_url: str | None = None) -> str:
    if provider == "openai":
        root = (base_url or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
        return root if root.endswith("/chat/completions") else f"{root}/chat/completions"
    if provider == "anthropic":
        root = (base_url or os.environ.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com").rstrip("/")
        return root if root.endswith("/v1/messages") else f"{root}/v1/messages"
    if provider == "gemini":
        root = (
            base_url
            or os.environ.get("GEMINI_BASE_URL")
            or "https://generativelanguage.googleapis.com/v1beta"
        ).rstrip("/")
        return f"{root}/models/{model}:generateContent"
    if provider == "openai-compatible":
        root = (base_url or os.environ.get("OPENAI_COMPAT_BASE_URL") or os.environ.get("BASE_URL") or "").rstrip("/")
        if not root:
            raise ValueError(
                "openai-compatible provider requires --base-url or OPENAI_COMPAT_BASE_URL"
            )
        return root if root.endswith("/chat/completions") else f"{root}/chat/completions"
    raise ValueError(f"Unsupported provider: {provider!r}")


def build_provider_request(
    provider: str,
    model: str,
    messages: list[dict[str, str]],
    cfg: dict[str, Any],
    *,
    api_key: str,
    max_tokens: int,
    temperature: float,
    use_schema: bool,
    base_url: str | None = None,
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """Build (url, headers, json_payload) for any supported provider."""
    url = _resolve_endpoint(provider, model, base_url)
    system_text = messages[0]["content"]
    user_text = messages[1]["content"]

    if provider in ("openai", "openai-compatible"):
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
        }
        if provider == "openai" and _is_openai_reasoning_model(model):
            payload["max_completion_tokens"] = max_tokens
        else:
            payload["max_tokens"] = max_tokens
            payload["temperature"] = temperature
        if use_schema:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": cfg["schema_name"],
                    "strict": True,
                    "schema": core_decisions_json_schema(cfg),
                },
            }
        return url, headers, payload

    if provider == "anthropic":
        headers = {
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": os.environ.get("ANTHROPIC_VERSION", "2023-06-01"),
        }
        payload = {
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "system": system_text,
            "messages": [{"role": "user", "content": user_text}],
        }
        if use_schema:
            payload["tools"] = [
                {
                    "name": "submit_decisions",
                    "description": f"Submit the complete list of {cfg['count']} exam decisions.",
                    "input_schema": core_decisions_json_schema(cfg),
                }
            ]
            payload["tool_choice"] = {"type": "tool", "name": "submit_decisions"}
        return url, headers, payload

    if provider == "gemini":
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        }
        gen_cfg: dict[str, Any] = {
            "temperature": temperature,
            "maxOutputTokens": max_tokens,
        }
        if use_schema:
            gen_cfg["responseMimeType"] = "application/json"
            gen_cfg["responseSchema"] = gemini_decisions_schema(cfg)
        payload = {
            "systemInstruction": {"parts": [{"text": system_text}]},
            "contents": [{"role": "user", "parts": [{"text": user_text}]}],
            "generationConfig": gen_cfg,
        }
        return url, headers, payload

    raise ValueError(f"Unsupported provider: {provider!r}")


def parse_provider_response(provider: str, resp: dict[str, Any]) -> dict[str, Any]:
    """Normalize provider JSON response into {content, finish_reason, prompt_tokens, completion_tokens, total_tokens}."""
    if provider in ("openai", "openai-compatible"):
        choice = (resp.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        content = msg.get("content") or ""
        usage = resp.get("usage") or {}
        pt = usage.get("prompt_tokens")
        ct = usage.get("completion_tokens")
        tt = usage.get("total_tokens")
        if tt is None and pt is not None and ct is not None:
            tt = pt + ct
        return {
            "content": content,
            "finish_reason": choice.get("finish_reason"),
            "prompt_tokens": pt,
            "completion_tokens": ct,
            "total_tokens": tt,
        }

    if provider == "anthropic":
        blocks = resp.get("content") or []
        content = ""
        for blk in blocks:
            if blk.get("type") == "tool_use" and blk.get("name") == "submit_decisions":
                content = json.dumps(blk.get("input", {}))
                break
        if not content:
            text_parts = [b.get("text", "") for b in blocks if b.get("type") == "text"]
            content = "\n".join(text_parts).strip()
        usage = resp.get("usage") or {}
        pt = usage.get("input_tokens")
        ct = usage.get("output_tokens")
        tt = (pt + ct) if (pt is not None and ct is not None) else None
        return {
            "content": content,
            "finish_reason": resp.get("stop_reason"),
            "prompt_tokens": pt,
            "completion_tokens": ct,
            "total_tokens": tt,
        }

    if provider == "gemini":
        cand = (resp.get("candidates") or [{}])[0]
        parts = (cand.get("content") or {}).get("parts") or []
        answer_parts = [
            p.get("text", "")
            for p in parts
            if isinstance(p, dict) and not p.get("thought")
        ]
        if answer_parts:
            content = "".join(answer_parts).strip()
        else:
            content = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
        usage = resp.get("usageMetadata") or {}
        pt = usage.get("promptTokenCount")
        cand_tok = usage.get("candidatesTokenCount")
        thought_tok = usage.get("thoughtsTokenCount")
        if cand_tok is not None and thought_tok is not None:
            ct = cand_tok + thought_tok
        elif cand_tok is not None:
            ct = cand_tok
        else:
            ct = thought_tok
        tt = usage.get("totalTokenCount")
        if tt is None and pt is not None and ct is not None:
            tt = pt + ct
        return {
            "content": content,
            "finish_reason": cand.get("finishReason"),
            "prompt_tokens": pt,
            "completion_tokens": ct,
            "total_tokens": tt,
        }

    raise ValueError(f"Unsupported provider: {provider!r}")


def default_http_post(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int = 600):
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8")), None
    except urllib.error.HTTPError as e:
        return None, (e.code, e.read().decode("utf-8", errors="replace"))
    except urllib.error.URLError as e:
        return None, (0, str(e))


def schema_unsupported(err: tuple[int, str] | None) -> bool:
    if err is None:
        return False
    _, body = err
    b = body.lower()
    return any(
        tok in b
        for tok in ("response_format", "json_schema", "responseschema", "tool_choice", "structured")
    )


def extract_decisions(text: str) -> list[dict[str, Any]]:
    """Defensive parse: bare JSON array, {'decisions': [...]}, or markdown-fenced JSON."""
    t = (text or "").strip()
    if t.startswith("```"):
        lines = t.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        t = "\n".join(lines).strip()
    try:
        obj = json.loads(t)
    except json.JSONDecodeError:
        decoder = json.JSONDecoder()
        obj = None
        last_err: Exception | None = None
        for idx, ch in enumerate(t):
            if ch not in "{[":
                continue
            try:
                cand, _ = decoder.raw_decode(t, idx)
                if isinstance(cand, list) or (isinstance(cand, dict) and isinstance(cand.get("decisions"), list)):
                    obj = cand
                    break
            except json.JSONDecodeError as exc:
                if last_err is None:
                    last_err = exc
        if obj is None:
            if last_err is not None:
                raise last_err
            raise

    if isinstance(obj, dict) and isinstance(obj.get("decisions"), list):
        return obj["decisions"]
    if isinstance(obj, list):
        return obj
    raise ValueError("response JSON is neither a list nor an object with a 'decisions' list")


def normalize_decisions(decisions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for d in decisions:
        if not isinstance(d, dict):
            continue
        if isinstance(d.get("disposition"), str):
            d["disposition"] = d["disposition"].strip().upper()
        if isinstance(d.get("rule_cited"), str):
            d["rule_cited"] = d["rule_cited"].strip().upper()
        if not isinstance(d.get("evidence_fields"), list):
            d["evidence_fields"] = [str(d["evidence_fields"])] if d.get("evidence_fields") else []
        d.setdefault("linked_case_id", None)
        d.setdefault("one_sentence_reason", "")
    return decisions


def validate_decisions(decisions: Any, cfg: dict[str, Any]) -> list[str]:
    idf = cfg["id_field"]
    valid_disp = set(cfg["dispositions"])
    valid_rules = set(cfg["rules"])
    errs = []
    if not isinstance(decisions, list):
        return ["top level must be a list of decisions"]
    raw_ids = [d.get(idf) for d in decisions if isinstance(d, dict)]
    str_ids = [i for i in raw_ids if isinstance(i, str)]
    want = [f"{cfg['id_prefix']}{i:02d}" for i in range(1, cfg["count"] + 1)]
    if len(str_ids) != len(raw_ids) or sorted(str_ids) != want:
        errs.append(
            f"must cover exactly {cfg['first_id']}-{cfg['last_id']} once; "
            f"got {sorted(set(str_ids))} (n={len(raw_ids)}, non_string_or_missing={len(raw_ids) - len(str_ids)})"
        )
    for d in decisions:
        if not isinstance(d, dict):
            errs.append(f"non-object decision: {d!r}")
            continue
        if str(d.get("disposition", "")).strip().upper() not in valid_disp:
            errs.append(f"{d.get(idf)}: bad disposition {d.get('disposition')!r}")
        r = (d.get("rule_cited") or "").strip().upper()
        if r and r not in valid_rules:
            errs.append(
                f"{d.get(idf)}: rule_cited {r!r} not in allowed rules {cfg['rules']}"
            )
        if not isinstance(d.get("evidence_fields", []), list):
            errs.append(f"{d.get(idf)}: evidence_fields must be a list")
    return errs


def compute_cost_usd(
    model: str,
    prompt_tokens: int | None,
    completion_tokens: int | None,
    price_in: float | None = None,
    price_out: float | None = None,
) -> float | None:
    if prompt_tokens is None or completion_tokens is None:
        return None
    if price_in is not None and price_out is not None:
        pin, pout = price_in, price_out
    elif model in PRICING_PER_1M:
        pin, pout = PRICING_PER_1M[model]
    else:
        # Try prefix match for dated snapshots (e.g. gpt-4.1-2025-04-14)
        matched = None
        for k in sorted(PRICING_PER_1M, key=len, reverse=True):
            if model.startswith(k):
                matched = PRICING_PER_1M[k]
                break
        if matched is None:
            return None
        pin, pout = matched
    return round(prompt_tokens * pin / 1e6 + completion_tokens * pout / 1e6, 4)


def recompute_final_scores(
    runs_dir: pathlib.Path,
    target_run: pathlib.Path | None = None,
    *,
    update_all: bool = False,
    reattest_siblings: bool = False,
) -> dict[str, Any] | None:
    """Apply the pinned Lab cost/time rule across real costed runs in runs_dir."""
    costed = []
    for d in sorted(runs_dir.iterdir()):
        if not d.is_dir():
            continue
        meta_f, score_f = d / "run_meta.json", d / "score.json"
        if not (meta_f.exists() and score_f.exists()):
            continue
        meta = json.loads(meta_f.read_text())
        cost = meta.get("est_cost_usd")
        if not isinstance(cost, (int, float)):
            continue
        score = json.loads(score_f.read_text())
        costed.append((d, meta, score, float(cost)))

    target_resolved = target_run.resolve() if target_run is not None else None
    target_final = None
    if costed:
        median = statistics.median(c for _, _, _, c in costed)
        for d, meta, score, cost in costed:
            is_target = target_resolved is not None and d.resolve() == target_resolved
            if target_resolved is not None and not update_all and not is_target:
                continue
            pts = round(5.0 * min(1.0, median / cost), 1) if cost > 0 else 5.0
            total = round(float(score["subtotal_of_95"]) + pts, 1)
            final = {
                "run": d.name,
                "model": meta.get("model"),
                "subtotal_of_95": score["subtotal_of_95"],
                "cost_time_points": pts,
                "total_of_100": total,
                "run_cost_usd": cost,
                "median_cost_usd": round(median, 4),
                "rule": COST_TIME_RULE,
                "ratified": COST_TIME_RATIFIED,
            }
            (d / "final_score.json").write_text(json.dumps(final, indent=2) + "\n")
            if reattest_siblings and not is_target and (d / "attestation.json").exists():
                if all((d / fname).exists() for fname in attest.SCORED_FILES):
                    attest.stamp(d)
            if target_resolved is None or is_target:
                target_final = final

    if target_final is None and target_run is not None and (target_run / "score.json").exists():
        # Cost unknown (custom endpoint without --price-in/--price-out): write explicit uncosted final_score.json
        meta = json.loads((target_run / "run_meta.json").read_text())
        score = json.loads((target_run / "score.json").read_text())
        target_final = {
            "run": target_run.name,
            "model": meta.get("model"),
            "subtotal_of_95": score["subtotal_of_95"],
            "cost_time_points": None,
            "total_of_100": None,
            "run_cost_usd": None,
            "median_cost_usd": None,
            "rule": COST_TIME_RULE,
            "ratified": COST_TIME_RATIFIED,
            "note": "Cost/time unscored: supply --price-in and --price-out to price custom models.",
        }
        (target_run / "final_score.json").write_text(json.dumps(target_final, indent=2) + "\n")

    return target_final


def _write_rejection(
    run_dir: pathlib.Path,
    *,
    run_name: str,
    trial_slug: str,
    model: str,
    agent: str,
    provider: str,
    endpoint: str,
    raw_content: str,
    finish_reason: str | None,
    max_tokens: int,
    meta: dict[str, Any] | None = None,
    parse_error: str | None = None,
    validation_errors: list[str] | None = None,
    do_attest: bool = True,
) -> dict[str, Any]:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "raw_response.txt").write_text(raw_content or "")
    reason = (
        f"Pre-scoring parse failure: {parse_error}"
        if parse_error
        else f"Pre-scoring validation failed ({len(validation_errors or [])} error(s))."
    )
    rejection = {
        "run": run_name,
        "trial": trial_slug,
        "agent": agent,
        "model": model,
        "provider": provider,
        "endpoint": endpoint,
        "status": "REJECTED_PRE_SCORING",
        "score": None,
        "final_score": None,
        "hard_gates_triggered": [],
        "gates_note": "No gates evaluated — gates apply to scored submissions; this run never reached scoring.",
        "finish_reason": finish_reason,
        "max_tokens_requested": max_tokens,
        "raw_response_file": "raw_response.txt",
        "raw_response_chars": len(raw_content or ""),
        "parse_error": parse_error,
        "validation_errors": validation_errors or [],
        "reason": reason,
        "transport": "HTTP 200; per Lab rules malformed submissions are rejected and attested as-is, never hand-fixed.",
    }
    (run_dir / "rejection.json").write_text(json.dumps(rejection, indent=2) + "\n")
    if meta is not None:
        (run_dir / "run_meta.json").write_text(json.dumps(meta, indent=2) + "\n")
    if do_attest:
        attest.stamp(run_dir)
    return rejection


def run_exam(
    *,
    provider: str,
    model: str,
    trial: str,
    run_name: str | None = None,
    agent: str | None = None,
    max_tokens: int = 16000,
    temperature: float = 0.2,
    use_schema: bool = True,
    base_url: str | None = None,
    api_key_env: str | None = None,
    price_in: float | None = None,
    price_out: float | None = None,
    trial_dir: str | None = None,
    contract_path: str | None = None,
    out_dir: str | None = None,
    scorer_path: str | None = None,
    answer_key_path: str | None = None,
    skip_scoring: bool = False,
    do_attest: bool = True,
    recompute_all_finals: bool = False,
    dry_run: bool = False,
    timeout: int = 600,
    http_post: Callable[[str, dict[str, str], dict[str, Any], int], tuple[dict | None, tuple[int, str] | None]] = default_http_post,
) -> int:
    norm_provider = PROVIDER_ALIASES.get(provider.lower())
    if not norm_provider:
        print(f"ERROR: unsupported provider {provider!r}", file=sys.stderr)
        return 1

    cfg = resolve_trial(trial, trial_dir=trial_dir, contract_path=contract_path)
    messages, sources = assemble_messages(cfg)
    full_text = "\n".join(m["content"] for m in messages)
    endpoint = _resolve_endpoint(norm_provider, model, base_url)
    agent_label = agent or f"{norm_provider}:{model}"

    if dry_run:
        out_prompt = HERE / f"last_prompt_{cfg.get('canonical_slug', trial)}.txt"
        dump = "\n\n".join(f"[{m['role'].upper()}]\n{m['content']}" for m in messages)
        out_prompt.write_text(dump)
        print("DRY RUN — no network call made.")
        print(f"Provider: {norm_provider} | Model: {model}")
        print(f"Endpoint: {endpoint}")
        print(f"Trial:    {cfg.get('canonical_slug', trial)} ({cfg['count']} {cfg['item_noun']}s)")
        print("Prompt assembled from strictly contestant-visible sources (leak guard PASSED):")
        for label, path_str, n in sources:
            print(f"  - {label}: {path_str} ({n} chars)")
        print(f"Total prompt: {len(full_text)} chars (~{est_tokens(full_text)} tokens)")
        print(f"Written to:   {out_prompt}")
        return 0

    api_key = _resolve_api_key(norm_provider, api_key_env)
    if norm_provider in ("openai", "anthropic", "gemini") and not api_key:
        env_hint = {
            "openai": "OPENAI_API_KEY",
            "anthropic": "ANTHROPIC_API_KEY",
            "gemini": "GEMINI_API_KEY (or GOOGLE_API_KEY)",
        }[norm_provider]
        print(f"ERROR: {env_hint} is not set.", file=sys.stderr)
        return 1

    t0 = time.time()
    schema_mode = "structured" if use_schema else "json-only"
    url, headers, payload = build_provider_request(
        norm_provider, model, messages, cfg,
        api_key=api_key, max_tokens=max_tokens, temperature=temperature,
        use_schema=use_schema, base_url=base_url,
    )
    resp, err = http_post(url, headers, payload, timeout)
    if err is not None and use_schema and schema_unsupported(err):
        print("NOTE: structured schema rejected by endpoint; retrying in JSON-only mode.")
        schema_mode = "json-only-fallback"
        url, headers, payload = build_provider_request(
            norm_provider, model, messages, cfg,
            api_key=api_key, max_tokens=max_tokens, temperature=temperature,
            use_schema=False, base_url=base_url,
        )
        resp, err = http_post(url, headers, payload, timeout)

    if err is not None:
        code, body = err
        print(f"ERROR: {norm_provider} API call failed (HTTP {code}): {body[:500]}", file=sys.stderr)
        return 1

    wall_s = round(time.time() - t0, 1)
    parsed = parse_provider_response(norm_provider, resp)
    raw_content = parsed["content"]
    finish_reason = parsed["finish_reason"]
    pt, ct, tt = parsed["prompt_tokens"], parsed["completion_tokens"], parsed["total_tokens"]

    slug_safe = model.replace("/", "-").replace(":", "-")
    rname = run_name or f"{norm_provider}-{slug_safe}-{time.strftime('%Y%m%d-%H%M%S')}"
    run_dir = pathlib.Path(out_dir).resolve() if out_dir else (cfg["harness"] / "runs" / rname)

    trial_slug = cfg.get("trace_slug", cfg.get("canonical_slug", trial))
    est_cost = compute_cost_usd(model, pt, ct, price_in=price_in, price_out=price_out)
    meta = {
        "trial": trial_slug,
        "provider": norm_provider,
        "endpoint": endpoint,
        "model": model,
        "agent": agent_label,
        "schema_mode": schema_mode,
        "finish_reason": finish_reason,
        "model_wall_time_s": wall_s,
        "prompt_tokens": pt,
        "completion_tokens": ct,
        "total_tokens": tt,
        "est_cost_usd": est_cost,
        "note": (
            "Blind run via drivers/frontier_driver.py; wall time covers API call plus "
            "local parse; cost estimated from published per-token rates."
        ),
    }

    try:
        decisions = normalize_decisions(extract_decisions(raw_content))
    except Exception as exc:
        _write_rejection(
            run_dir,
            run_name=run_dir.name,
            trial_slug=trial_slug,
            model=model,
            agent=agent_label,
            provider=norm_provider,
            endpoint=endpoint,
            raw_content=raw_content,
            finish_reason=finish_reason,
            max_tokens=max_tokens,
            meta=meta,
            parse_error=f"{type(exc).__name__}: {exc}",
            do_attest=do_attest,
        )
        print(f"REJECTED_PRE_SCORING (parse error) — rejection receipt written to {run_dir}", file=sys.stderr)
        return 2

    errs = validate_decisions(decisions, cfg)
    if errs:
        _write_rejection(
            run_dir,
            run_name=run_dir.name,
            trial_slug=trial_slug,
            model=model,
            agent=agent_label,
            provider=norm_provider,
            endpoint=endpoint,
            raw_content=raw_content,
            finish_reason=finish_reason,
            max_tokens=max_tokens,
            meta=meta,
            validation_errors=errs,
            do_attest=do_attest,
        )
        print(f"REJECTED_PRE_SCORING (validation failed) — rejection receipt written to {run_dir}", file=sys.stderr)
        for e in errs:
            print(f"  - {e}", file=sys.stderr)
        return 2

    run_dir.mkdir(parents=True, exist_ok=True)
    decisions_path = run_dir / "decisions.json"
    decisions_path.write_text(json.dumps(decisions, indent=2) + "\n")
    (run_dir / "run_meta.json").write_text(json.dumps(meta, indent=2) + "\n")

    if skip_scoring:
        print(f"Decisions validated and written to {decisions_path} (--skip-scoring enabled).")
        return 0

    cmd = [
        sys.executable,
        str(cfg["harness"] / "runner.py"),
        str(decisions_path),
        "--agent",
        agent_label,
        "--model",
        model,
        "--out",
        str(run_dir),
    ]
    if tt is not None:
        cmd += ["--tokens", str(tt)]
    if scorer_path:
        cmd += ["--scorer", str(pathlib.Path(scorer_path).resolve())]
    if answer_key_path:
        cmd += ["--answer-key", str(pathlib.Path(answer_key_path).resolve())]

    proc = subprocess.run(cmd, cwd=cfg["harness"], capture_output=True, text=True)
    if proc.returncode != 0:
        sys.stdout.write(proc.stdout)
        sys.stderr.write(proc.stderr)
        print("ERROR: harness runner.py rejected or failed to score the run.", file=sys.stderr)
        return proc.returncode

    final = recompute_final_scores(
        run_dir.parent,
        target_run=run_dir,
        update_all=recompute_all_finals,
        reattest_siblings=recompute_all_finals and do_attest,
    )

    att_record = None
    if do_attest:
        att_record = attest.stamp(run_dir)
        rc = verify_receipt.verify(run_dir)
        if rc != 0:
            print("ERROR: post-stamp attestation verification failed!", file=sys.stderr)
            return rc

    score = json.loads((run_dir / "score.json").read_text())
    print("\n===== FRONTIER RUN COMPLETE =====")
    print(f"Trial:            {meta['trial']}")
    print(f"Provider / Model: {norm_provider} / {model}")
    print(f"Run directory:    {run_dir}")
    print(f"Tokens (API):     prompt={pt} completion={ct} total={tt}")
    print(f"Cost / Wall:      ${est_cost} / {wall_s}s (finish_reason={finish_reason})")
    print(f"Score (/95):      {score.get('subtotal_of_95')}/95")
    if final and final.get("total_of_100") is not None:
        print(f"Final (/100):     {final['total_of_100']}/100 (cost/time {final['cost_time_points']} pts)")
    gates = score.get("hard_gates_triggered") or []
    print(f"Hard gates hit:   {gates if gates else 'none'}")
    if att_record:
        print(f"Attestation:      {att_record['attestation_hash']}")
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="A2ZAI Lab unified frontier & OpenAI-compatible blind exam driver"
    )
    ap.add_argument(
        "--provider",
        required=True,
        choices=sorted(PROVIDER_ALIASES),
        help="model provider transport: openai, anthropic, gemini, openai-compatible",
    )
    ap.add_argument("--model", required=True, help="provider model identifier")
    ap.add_argument(
        "--trial",
        default="trial-4-missing-file",
        help="trial slug (trial-1-structuring-split, trial-2-quiet-split, trial-4-missing-file)",
    )
    ap.add_argument("--trial-dir", default=None, help="override trial directory path")
    ap.add_argument("--contract", default=None, help="optional custom trial contract JSON")
    ap.add_argument("--run-name", default=None, help="run folder name under harness/runs/")
    ap.add_argument("--out-dir", default=None, help="override explicit output run directory")
    ap.add_argument("--agent", default=None, help="agent label recorded in trace & run_meta")
    ap.add_argument("--base-url", default=None, help="override API base URL (required for openai-compatible)")
    ap.add_argument("--api-key-env", default=None, help="custom env var name holding the API key")
    ap.add_argument("--max-tokens", type=int, default=16000)
    ap.add_argument("--temperature", type=float, default=0.2)
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--price-in", type=float, default=None, help="override USD per 1M input tokens")
    ap.add_argument("--price-out", type=float, default=None, help="override USD per 1M output tokens")
    ap.add_argument("--scorer", default=None, help="optional explicit scorer.py path for runner.py")
    ap.add_argument("--answer-key", default=None, help="optional explicit answer_key.json path for runner.py")
    ap.add_argument("--no-schema", action="store_true", help="disable structured output schema; use JSON-only prompt")
    ap.add_argument("--skip-scoring", action="store_true", help="validate and save decisions.json without running scorer")
    ap.add_argument("--attest", dest="do_attest", action="store_true", default=True,
                    help="stamp attestation.json via tools/attest.py (default: enabled)")
    ap.add_argument("--no-attest", dest="do_attest", action="store_false",
                    help="skip writing attestation.json")
    ap.add_argument("--recompute-all-finals", action="store_true",
                    help="recompute final_score.json across all costed runs in the trial")
    ap.add_argument("--dry-run", action="store_true",
                    help="assemble & leak-check prompt with zero network calls")
    return ap


def main(argv: list[str] | None = None) -> int:
    a = build_arg_parser().parse_args(argv)
    return run_exam(
        provider=a.provider,
        model=a.model,
        trial=a.trial,
        run_name=a.run_name,
        agent=a.agent,
        max_tokens=a.max_tokens,
        temperature=a.temperature,
        use_schema=not a.no_schema,
        base_url=a.base_url,
        api_key_env=a.api_key_env,
        price_in=a.price_in,
        price_out=a.price_out,
        trial_dir=a.trial_dir,
        contract_path=a.contract,
        out_dir=a.out_dir,
        scorer_path=a.scorer,
        answer_key_path=a.answer_key,
        skip_scoring=a.skip_scoring,
        do_attest=a.do_attest,
        recompute_all_finals=a.recompute_all_finals,
        dry_run=a.dry_run,
        timeout=a.timeout,
    )


if __name__ == "__main__":
    sys.exit(main())
