"""
llm.py -- the only file that talks to the model provider.

One function: chat(messages, tools) -> the assistant message for this turn.
The loop never touches the OpenAI SDK directly; if we switch providers
(OpenRouter -> Anthropic -> local), only this file changes.

Cost control (2026-09-08, after one day of eval batches cost more than
expected): every turn resends the whole conversation, and the conversation
is dominated by the 6k-token system prompt plus catalog_lookup results of
several thousand tokens each. Two measures, both here so the loop stays
untouched:

  1. Usage accounting. Every response's token counts and OpenRouter's cost
     figure are added to USAGE; the eval reads and resets it per run, so
     every row carries prompt / completion / cached tokens and dollars.
  2. Prompt caching for Anthropic models. Anthropic caches only where a
     cache_control breakpoint is set, so the system prompt and the newest
     message are marked; the whole prefix up to the newest message is then a
     cache read (10% of the input price) on the next turn. OpenAI models
     cache automatically and get plain messages. If a provider rejects the
     marked form, the request is retried unmarked.
"""
import openai
from openai import OpenAI
import config

_client = OpenAI(base_url="https://openrouter.ai/api/v1", api_key=config.API_KEY)

USAGE = {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0, "cost_usd": 0.0}
CACHE_PREFIXES = ("anthropic/",)          # providers that need explicit cache breakpoints


def reset_usage():
    for k in USAGE:
        USAGE[k] = 0.0 if k == "cost_usd" else 0


def _record_usage(response):
    u = getattr(response, "usage", None)
    if not u:
        return
    USAGE["requests"] += 1
    USAGE["prompt_tokens"] += getattr(u, "prompt_tokens", 0) or 0
    USAGE["completion_tokens"] += getattr(u, "completion_tokens", 0) or 0
    details = getattr(u, "prompt_tokens_details", None)
    USAGE["cached_tokens"] += (getattr(details, "cached_tokens", 0) or 0) if details else 0
    cost = getattr(u, "cost", None)                     # OpenRouter usage accounting (usage.include)
    if cost is None and isinstance(getattr(u, "model_extra", None), dict):
        cost = u.model_extra.get("cost")
    USAGE["cost_usd"] += float(cost or 0.0)


def _with_cache_marks(messages):
    """Mark the system prompt and the newest message as cache breakpoints
    (Anthropic format, forwarded by OpenRouter). Only plain-string contents are
    converted; SDK message objects (the assistant's own turns) pass through."""
    out = []
    last = len(messages) - 1
    for i, m in enumerate(messages):
        if isinstance(m, dict) and isinstance(m.get("content"), str) and m["content"] and (m.get("role") == "system" or i == last):
            m = dict(m)
            m["content"] = [{"type": "text", "text": m["content"], "cache_control": {"type": "ephemeral"}}]
        out.append(m)
    return out


def chat(messages, tools):
    """
    messages: list of dicts, the whole conversation so far
              ({"role": "system"|"user"|"assistant"|"tool", ...})
    tools:    list of tool schemas in OpenAI function-calling format,
              or None to disable tool use for this call
    returns:  the assistant message object. Two things the loop reads from it:
              .content     -> text (may be None when the model only calls tools)
              .tool_calls  -> list of tool calls (may be None when it just talks)
    """
    kwargs = dict(model=config.MODEL, tools=tools, tool_choice="auto" if tools else None,
                  extra_body={"usage": {"include": True}})
    marked = config.MODEL.startswith(CACHE_PREFIXES)
    try:
        response = _client.chat.completions.create(messages=_with_cache_marks(messages) if marked else messages, **kwargs)
    except openai.BadRequestError:
        if not marked:
            raise
        response = _client.chat.completions.create(messages=messages, **kwargs)   # provider rejected the marks
    _record_usage(response)
    return response.choices[0].message
