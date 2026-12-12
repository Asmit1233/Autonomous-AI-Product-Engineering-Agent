"""Pluggable LLM layer with a deterministic fallback.

Every AI step calls `llm.run(...)` with two things:
  * a prompt for the model, and
  * a `fallback` function that produces the same shape of answer with plain rules.

If no API key is set, the provider errors, times out, or returns something that fails
validation (after one retry), the fallback answer is used. Every call is recorded in
`llm_calls` with latency, tokens, estimated cost and whether the fallback was used.

Providers: openai (default), anthropic, gemini, none. Configure with environment variables:
  LLM_PROVIDER=openai|anthropic|gemini|none
  OPENAI_API_KEY=...            (or ANTHROPIC_API_KEY / GEMINI_API_KEY, or LLM_API_KEY for any)
  LLM_MODEL_SMALL / LLM_MODEL_LARGE   (cheap model for extraction/classification, larger for PRDs)
  LLM_PRICE_IN / LLM_PRICE_OUT  (USD per 1M tokens, used only for the cost estimate)
"""
import hashlib
import json
import os
import time

import httpx

from app import db

DEFAULTS = {
    "openai": {"small": "gpt-4.1-mini", "large": "gpt-4.1", "price": (0.40, 1.60), "key": "OPENAI_API_KEY"},
    "anthropic": {"small": "claude-haiku-4-5", "large": "claude-sonnet-4-5", "price": (1.0, 5.0), "key": "ANTHROPIC_API_KEY"},
    "gemini": {"small": "gemini-2.5-flash", "large": "gemini-2.5-pro", "price": (0.30, 2.50), "key": "GEMINI_API_KEY"},
}
TIMEOUT_S = float(os.environ.get("LLM_TIMEOUT_S", "25"))


class LLMError(Exception):
    pass


def config():
    provider = os.environ.get("LLM_PROVIDER")
    if not provider:
        provider = next((p for p, d in DEFAULTS.items() if os.environ.get(d["key"])), "none")
    if provider not in DEFAULTS:
        return {"provider": "none"}
    d = DEFAULTS[provider]
    key = os.environ.get("LLM_API_KEY") or os.environ.get(d["key"])
    if not key:
        return {"provider": "none"}
    return {
        "provider": provider, "key": key,
        "small": os.environ.get("LLM_MODEL_SMALL", d["small"]),
        "large": os.environ.get("LLM_MODEL_LARGE", d["large"]),
        "price_in": float(os.environ.get("LLM_PRICE_IN", d["price"][0])),
        "price_out": float(os.environ.get("LLM_PRICE_OUT", d["price"][1])),
    }


def fault_on(name):
    row = db.fetch_one("SELECT enabled FROM faults WHERE name = ?", (name,))
    return bool(row and row["enabled"])


def _call_provider(cfg, model, system, user):
    """Returns (text, input_tokens, output_tokens). Raises LLMError on any failure."""
    p = cfg["provider"]
    try:
        if p == "openai":
            r = httpx.post("https://api.openai.com/v1/chat/completions", timeout=TIMEOUT_S,
                           headers={"Authorization": f"Bearer {cfg['key']}"},
                           json={"model": model, "temperature": 0.2,
                                 "response_format": {"type": "json_object"},
                                 "messages": [{"role": "system", "content": system},
                                              {"role": "user", "content": user}]})
            r.raise_for_status()
            body = r.json()
            u = body.get("usage", {})
            return body["choices"][0]["message"]["content"], u.get("prompt_tokens", 0), u.get("completion_tokens", 0)
        if p == "anthropic":
            r = httpx.post("https://api.anthropic.com/v1/messages", timeout=TIMEOUT_S,
                           headers={"x-api-key": cfg["key"], "anthropic-version": "2023-06-01"},
                           json={"model": model, "max_tokens": 2000, "system": system + "\nReply with JSON only.",
                                 "messages": [{"role": "user", "content": user}]})
            r.raise_for_status()
            body = r.json()
            u = body.get("usage", {})
            return body["content"][0]["text"], u.get("input_tokens", 0), u.get("output_tokens", 0)
        if p == "gemini":
            r = httpx.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                           params={"key": cfg["key"]}, timeout=TIMEOUT_S,
                           json={"systemInstruction": {"parts": [{"text": system}]},
                                 "contents": [{"role": "user", "parts": [{"text": user}]}],
                                 "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2}})
            r.raise_for_status()
            body = r.json()
            u = body.get("usageMetadata", {})
            return (body["candidates"][0]["content"]["parts"][0]["text"],
                    u.get("promptTokenCount", 0), u.get("candidatesTokenCount", 0))
    except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
        raise LLMError(f"{p} call failed: {exc}") from exc
    raise LLMError(f"unknown provider {p}")


def _parse_json(text):
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`").split("\n", 1)[1] if "\n" in text else text
    start, end = text.find("{"), text.rfind("}")
    if start < 0:
        raise LLMError("no JSON object in model output")
    return json.loads(text[start:end + 1])


def run(step, issue_id, system, user, fallback, validate=lambda x: x, tier="small"):
    """Run one AI step. Returns (result, meta) where meta says which path produced it."""
    cfg = config()
    meta = {"step": step, "provider": cfg["provider"], "fallback_used": False, "cached": False}

    def record(**kw):
        db.insert("llm_calls", issue_id=issue_id, step=step, provider=cfg["provider"],
                  model=kw.get("model", ""), latency_ms=kw.get("latency_ms", 0),
                  input_tokens=kw.get("tin", 0), output_tokens=kw.get("tout", 0),
                  cost_usd=kw.get("cost", 0.0), ok=int(kw.get("ok", True)),
                  fallback_used=int(kw.get("fallback", False)), cached=int(kw.get("cached", False)),
                  error=kw.get("error"), created_at=db.now())

    def use_fallback(reason):
        start = time.time()
        result = fallback()
        meta.update(fallback_used=True, fallback_reason=reason)
        record(model="rules", latency_ms=int((time.time() - start) * 1000), fallback=True,
               ok=(reason == "no_api_key"), error=None if reason == "no_api_key" else reason)
        return result, meta

    if cfg["provider"] == "none":
        return use_fallback("no_api_key")

    model = cfg[tier]
    cache_key = hashlib.sha256(f"{model}|{system}|{user}".encode()).hexdigest()
    hit = db.fetch_one("SELECT response FROM llm_cache WHERE key = ?", (cache_key,))
    if hit:
        try:
            result = validate(json.loads(hit["response"]))
            meta.update(cached=True, model=model)
            record(model=model, cached=True)
            return result, meta
        except Exception:
            pass

    last_error = None
    for attempt in (1, 2):  # one retry, then fall back
        start = time.time()
        try:
            if fault_on("llm_down"):
                raise LLMError("injected fault: llm_down")
            text, tin, tout = _call_provider(cfg, model, system, user)
            result = validate(_parse_json(text))
            cost = (tin * cfg["price_in"] + tout * cfg["price_out"]) / 1_000_000
            record(model=model, latency_ms=int((time.time() - start) * 1000), tin=tin, tout=tout, cost=cost)
            db.insert("llm_cache", key=cache_key, response=json.dumps(result), created_at=db.now())
            meta.update(model=model, attempt=attempt)
            return result, meta
        except Exception as exc:  # network, provider, JSON or validation error
            last_error = str(exc)[:300]
            record(model=model, latency_ms=int((time.time() - start) * 1000), ok=False, error=last_error)
            if attempt == 1:
                from app import audit
                audit.log(issue_id, "agent", "retry", {"step": step, "error": last_error})
    return use_fallback(f"llm_failed: {last_error}")
