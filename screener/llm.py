"""Thin provider layer: one call() for Claude and GPT that returns a validated
Pydantic object plus a trace record (tokens, $ cost, latency).

Claude can be reached two ways (BACKEND):
  "api"           Anthropic API, billed per token (ANTHROPIC_API_KEY)
  "subscription"  the Claude Code CLI in headless mode (`claude -p`), billed to a
                  Claude subscription (CLAUDE_CODE_OAUTH_TOKEN from `claude setup-token`)

Every response is cached on disk keyed by the full request, so re-running an
experiment costs nothing and every config starts from byte-identical
first-round extractions (a controlled comparison, not a re-roll).
"""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import anthropic
import openai

CACHE = Path(__file__).resolve().parent / "data" / "llm_cache"

# USD per 1M tokens (input, output). Claude: Anthropic price list, 2026-10.
# GPT: third-party aggregators, 2026-09 — check openai.com/api/pricing.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
    "gpt-5.5": (5.00, 30.00),
    "gpt-5.4": (2.50, 15.00),
    "gpt-5.4-mini": (0.75, 4.50),
}

_clients = {}
_lock = threading.Lock()

BACKEND = os.environ.get("CLAUDE_BACKEND", "api")


def claude_cli():
    """Path to the Claude Code CLI: $CLAUDE_CLI, then PATH, then nvm installs
    (which scheduled jobs often don't have on their PATH)."""
    if os.environ.get("CLAUDE_CLI"):
        return os.environ["CLAUDE_CLI"]
    found = shutil.which("claude")
    if found:
        return found
    for p in sorted(Path.home().glob(".nvm/versions/node/*/bin/claude"), reverse=True):
        return str(p)
    raise RuntimeError("Claude Code CLI not found: install it or set CLAUDE_CLI")


def _client(provider):
    with _lock:
        if provider not in _clients:
            _clients[provider] = anthropic.Anthropic() if provider == "claude" else openai.OpenAI()
        return _clients[provider]


def provider_of(model):
    return "claude" if model.startswith("claude") else "openai"


def _call_claude(model, system, user, schema, effort):
    resp = _client("claude").messages.parse(
        model=model,
        max_tokens=16000,
        system=system,
        messages=[{"role": "user", "content": user}],
        output_format=schema,
        output_config={"effort": effort},
    )
    if resp.stop_reason == "refusal":
        raise RuntimeError(f"refused: {resp.stop_details}")
    return resp.parsed_output, resp.usage.input_tokens, resp.usage.output_tokens


def _call_claude_cli(model, system, user, schema, effort):
    """One headless `claude -p` turn with no tools, our system prompt, and the
    schema enforced by --json-schema. Runs in an empty temp dir so no project
    CLAUDE.md or settings leak into the prompt."""
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}  # else the CLI bills the API
    if not env.get("CLAUDE_CODE_OAUTH_TOKEN"):
        raise RuntimeError("CLAUDE_CODE_OAUTH_TOKEN is not set (run `claude setup-token`)")
    cmd = [claude_cli(), "-p", "--model", model, "--tools", "", "--no-session-persistence",
           "--output-format", "json", "--system-prompt", system,
           "--json-schema", json.dumps(schema.model_json_schema())]
    with tempfile.TemporaryDirectory() as cwd:
        r = subprocess.run(cmd, input=user, capture_output=True, text=True, env=env, cwd=cwd, timeout=300)
    try:
        d = json.loads(r.stdout)
    except ValueError:
        raise RuntimeError(f"claude CLI: {(r.stderr or r.stdout).strip()[:200]}")
    if d.get("is_error") or d.get("structured_output") is None:
        raise RuntimeError(f"claude CLI: {str(d.get('result'))[:200]}")
    u = d.get("usage", {})
    tin = u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0) + u.get("cache_read_input_tokens", 0)
    return schema.model_validate(d["structured_output"]), tin, u.get("output_tokens", 0)


def _call_openai(model, system, user, schema, effort):
    resp = _client("openai").responses.parse(
        model=model,
        instructions=system,
        input=user,
        text_format=schema,
        reasoning={"effort": effort},
    )
    return resp.output_parsed, resp.usage.input_tokens, resp.usage.output_tokens


def call(model, system, user, schema, effort="low"):
    """Returns (parsed: schema, trace: dict)."""
    key = hashlib.sha256(json.dumps(
        [model, system, user, schema.__name__, json.dumps(schema.model_json_schema(), sort_keys=True), effort]
    ).encode()).hexdigest()[:24]
    path = CACHE / f"{key}.json"
    if path.exists():
        hit = json.loads(path.read_text(encoding="utf-8"))
        return schema.model_validate(hit["output"]), {**hit["trace"], "cache_hit": True}

    sub = provider_of(model) == "claude" and BACKEND == "subscription"
    fn = _call_openai if provider_of(model) != "claude" else (_call_claude_cli if sub else _call_claude)
    t0 = time.time()
    parsed, tin, tout = fn(model, system, user, schema, effort)
    pin, pout = PRICES.get(model, (0, 0))
    api_cost = round((tin * pin + tout * pout) / 1e6, 6)
    # On a subscription nothing is billed per call; keep the API-equivalent for reference.
    trace = {"model": model, "in_tokens": tin, "out_tokens": tout,
             "cost": 0.0 if sub else api_cost, "api_equivalent_cost": api_cost,
             "backend": "subscription" if sub else "api",
             "latency_s": round(time.time() - t0, 2), "cache_hit": False}
    CACHE.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"output": parsed.model_dump(), "trace": trace}), encoding="utf-8")
    return parsed, trace
