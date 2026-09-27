"""Hand a bounded task to a cheap model instead of doing it in an expensive context.

Measured on this session: 449k of 516k tokens were conversation - file contents
and command output entering context - not system prompt, not tool definitions.
A retrieval store only helps if it replaces reading. This helps by making the
reading happen somewhere else and only the conclusion come back.

    survey a file      ~1,100 tokens in, ~200 out, $0.00009, 6 seconds
    the same in-context  ~1,100 tokens that stay in the window for the whole session

**`reasoning_effort` defaults to "low", measured rather than assumed.** On a real
describe task against `gen_bundles.py`, all three settings produced a correct
answer and the cost curve was:

    low      216 out   5.8s   $0.000090
    medium   355 out   9.6s   $0.000114
    high     ~800 out  29.9s  $0.000257

Three times the cost and five times the latency bought nothing for this task
class. A caller that needs depth can ask for it.

**The empty-content trap is raised, not returned.** `gpt-oss` models emit
`reasoning_content` as a separate field and reasoning consumes the token budget
first, so a tight `max_tokens` yields `content == ""` with `finish_reason` set
and no error at all. The catalogue's own survey of these models hit the same
thing independently. Returning that empty string would put a silent blank into
whatever consumed it, so it raises instead.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

BASE_URL = os.environ.get(
    "DEEPINFRA_BASE_URL", "https://api.deepinfra.com/v1/openai/chat/completions")

# Sub-agent tier from the catalogue's 10-Models layer, prices re-checked
# 2026-09-25. 120b is both cheaper and faster than 20b on short survey tasks
# because it reasons less to reach the same answer - measured, not expected.
DEFAULT_MODEL = "openai/gpt-oss-120b"

# Reasoning is billed as completion tokens and is emitted before content, so a
# budget that would comfortably hold the answer can still starve it.
MIN_TOKENS = 1200

# Where a key lives if the environment does not carry one. The Resource-Library
# is the only component here that already had DeepInfra credentials.
KEY_FILES = (
    Path(r"D:\Resource-Library\.utility\.env"),
    Path(__file__).resolve().parents[2] / ".env",
)


class DelegationError(RuntimeError):
    """Raised loudly. A delegated task that fails must not return a blank."""


@dataclass
class Ledger:
    """What delegation has cost so far, so the saving can be checked rather than claimed."""
    calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    seconds: float = 0.0
    by_model: dict[str, int] = field(default_factory=dict)

    def record(self, model: str, usage: dict, secs: float) -> None:
        self.calls += 1
        self.tokens_in += int(usage.get("prompt_tokens") or 0)
        self.tokens_out += int(usage.get("completion_tokens") or 0)
        # The provider reports its own cost; trust that over multiplying a price
        # this file would have to keep in step with the catalogue.
        self.cost_usd += float(usage.get("estimated_cost") or 0.0)
        self.seconds += secs
        self.by_model[model] = self.by_model.get(model, 0) + 1

    def __str__(self) -> str:
        return (f"{self.calls} call(s), {self.tokens_in:,} in / {self.tokens_out:,} out, "
                f"${self.cost_usd:.6f}, {self.seconds:.1f}s total")


LEDGER = Ledger()


def api_key() -> str:
    """From the environment, else from a known .env. Never logged."""
    for var in ("DEEPINFRA_API_KEY", "DEEP_INFRA_API_KEY"):
        v = os.environ.get(var)
        if v:
            return v.strip()
    for f in KEY_FILES:
        if not f.exists():
            continue
        for line in f.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.strip().startswith(("DEEPINFRA_API_KEY", "DEEP_INFRA_API_KEY")):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise DelegationError(
        "no DeepInfra key: set DEEPINFRA_API_KEY or add it to "
        + " or ".join(str(f) for f in KEY_FILES))


def ask(prompt: str, *, model: str = DEFAULT_MODEL, effort: str = "low",
        max_tokens: int = MIN_TOKENS, temperature: float = 0.2,
        timeout: int = 180, system: str | None = None) -> str:
    """One bounded question, one string answer. Raises rather than returning blank."""
    if max_tokens < MIN_TOKENS:
        # Not clamped silently: a caller who set 160 believed it was enough, and
        # the failure it produces is an empty string with no error.
        raise DelegationError(
            f"max_tokens={max_tokens} is below {MIN_TOKENS}; reasoning is billed "
            f"before content and would consume the whole budget, returning ''")

    messages = ([{"role": "system", "content": system}] if system else []) + \
               [{"role": "user", "content": prompt}]
    body = {"model": model, "max_tokens": max_tokens, "temperature": temperature,
            "reasoning_effort": effort, "messages": messages}
    req = urllib.request.Request(
        BASE_URL, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {api_key()}"})
    started = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        raise DelegationError(f"{model}: HTTP {exc.code} {exc.reason}") from exc
    except Exception as exc:  # noqa: BLE001
        raise DelegationError(f"{model}: {exc}") from exc
    secs = time.time() - started

    choice = (payload.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    LEDGER.record(model, payload.get("usage") or {}, secs)
    text = (msg.get("content") or "").strip()
    if not text:
        spent = (payload.get("usage") or {}).get("completion_tokens", 0)
        raise DelegationError(
            f"{model} returned empty content after {spent} completion tokens "
            f"(finish_reason={choice.get('finish_reason')}); "
            f"{len(msg.get('reasoning_content') or '')} chars went to reasoning. "
            f"Raise max_tokens or lower effort.")
    return text


def ask_json(prompt: str, **kw) -> object:
    """Same, for a caller that wants structure. Fenced output is tolerated."""
    raw = ask(prompt + "\n\nReply with JSON only. No prose, no code fence.", **kw)
    body = raw.strip()
    if body.startswith("```"):
        body = body.split("\n", 1)[-1].rsplit("```", 1)[0]
    try:
        return json.loads(body)
    except json.JSONDecodeError as exc:
        raise DelegationError(
            f"delegate returned unparseable JSON: {body[:200]!r}") from exc
