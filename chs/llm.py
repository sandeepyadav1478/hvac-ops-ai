"""The only module that talks to AI services: Claude (JSON answers and tool loops) and Whisper (speech-to-text).

Every call goes through a cassette so reviewers can run the project with no API key:
  LLM_MODE=auto    (default) record when the service's key is set, replay when it is not
  LLM_MODE=live    call the API, save nothing
  LLM_MODE=record  call the API and save the response under cassettes/
  LLM_MODE=replay  never call the API; a missing cassette counts as "AI unavailable"
  LLM_MODE=mock    scripted synthetic answers from chs/mock.py; no API, no spend, nothing saved
A cassette is keyed by a hash of the full request, so any change to a prompt or input misses
the cassette, and the caller falls back to its no-AI path rather than replaying a stale answer.
A tool loop records each model step; on replay the tools run again on local data.
"""
import datetime as dt
import hashlib
import json
import os
import pathlib
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

import jsonschema

from chs import obs

ROOT = pathlib.Path(__file__).resolve().parent.parent
CASSETTES = ROOT / "cassettes"
KEY_ENV = {"claude": "ANTHROPIC_API_KEY", "whisper": "OPENAI_API_KEY"}
PRICE_PER_MTOK = {"claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50)}


class LLMError(Exception):
    """The AI service is down, refused, or returned something we cannot use."""


class ToolError(Exception):
    """Raised by a tool to reject a call. The model gets the message as an error result and can retry."""


@dataclass
class Tool:
    """A tool the model may call. Actions such as confirming a visit or sending a work order are never tools."""
    name: str
    description: str
    input_schema: dict
    run: Callable[[dict], object]  # schema-checked input -> JSON-able result; raise ToolError to reject
    final: bool = False  # a propose or escalate tool: its first accepted call is the loop's answer


@dataclass
class Budget:
    """Limits for one tool loop. Over any of them, the loop raises LLMError and the caller takes its fallback."""
    tool_calls: int = 6
    tokens: int = 60_000  # input (cached included) plus output, summed over the loop
    seconds: float = 60.0


def claude_model() -> str:
    return os.getenv("CLAUDE_MODEL", "claude-opus-5-5")


def whisper_model() -> str:
    return os.getenv("WHISPER_MODEL", "whisper-1")


def mode(kind: str) -> str:
    m = os.getenv("LLM_MODE", "auto")
    if m == "auto":
        return "record" if os.getenv(KEY_ENV[kind]) else "replay"
    return m


def _fallbacks(model: str) -> dict:
    """Server-side fallback on a refusal. Haiku has none, so it is not asked for (SYSTEM_DESIGN section 5)."""
    return {} if "haiku" in model else {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}


def usd(model: str | None, usage: dict | None) -> float:
    """Estimated cost of Claude usage.

    Args:
        model: the model id; an unknown id is priced as Opus, the dearest, so estimates err high.
        usage: token counts as the API reports them (input, output, cache read, cache write).
    Returns:
        USD.
    """
    pin, pout = next((p for m, p in PRICE_PER_MTOK.items() if (model or "").startswith(m)), PRICE_PER_MTOK["claude-opus-5-5"])
    u = usage or {}
    return (u.get("input_tokens", 0) * pin + u.get("cache_read_input_tokens", 0) * pin * 0.1
            + u.get("cache_creation_input_tokens", 0) * pin * 1.25 + u.get("output_tokens", 0) * pout) / 1e6


def spend_today(add: float = 0.0) -> float:
    """Today's (UTC) estimated Claude spend across every process sharing runs/chs.db.

    Args:
        add: USD to add first.
    Returns:
        The day's total in USD.
    """
    from chs.parta.store import _tx  # here, not at the top: store imports this module
    day = dt.datetime.now(dt.timezone.utc).date().isoformat()
    with _tx() as con:
        if add:
            con.execute("INSERT INTO ai_spend (day, usd) VALUES (?, ?) "
                        "ON CONFLICT (day) DO UPDATE SET usd = usd + excluded.usd", (day, add))
        r = con.execute("SELECT usd FROM ai_spend WHERE day = ?", (day,)).fetchone()
    return r[0] if r else 0.0


def _cassette(kind: str, payload: dict, live) -> tuple[dict, str]:
    key = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:20]
    path = CASSETTES / kind / f"{key}.json"
    m = mode(kind)
    if kind == "claude" and m != "replay":  # the global breaker against a cost attack or a runaway loop (LLM10); mock too, so it can be shown offline
        cap = float(os.getenv("CHS_AI_DAILY_USD", "25"))
        if (spent := spend_today()) >= cap:
            obs.ai_call(kind, m, "budget_refused")
            raise LLMError(f"daily AI budget reached: USD {spent:.2f} of {cap:.2f} (CHS_AI_DAILY_USD)")
    if m == "mock":
        from chs import mock
        out = mock.answer(kind, payload)
        obs.ai_call(kind, m, "ok")
        return out, key
    if m == "replay":
        if not path.exists():
            obs.ai_call(kind, m, "replay_miss")
            raise LLMError(f"replay mode and no recorded {kind} answer for this input ({key})")
        obs.ai_call(kind, m, "replayed")
        return json.loads(path.read_text(encoding="utf-8")), key
    try:
        out = live()
    except LLMError:
        obs.ai_call(kind, m, "error")
        raise
    cost = usd(out.get("model") or payload.get("model"), out.get("usage")) if kind == "claude" else 0.0
    if cost:  # shortcut: parallel calls can each pass the check, so a day can overshoot by a few calls
        spend_today(cost)
    obs.ai_call(kind, m, "ok", out.get("usage") if kind == "claude" else None, cost)
    if m == "record":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out, key


def claude_json(system: str, content: list, schema: dict, effort: str = "low",
                max_tokens: int = 8000) -> tuple[dict, dict]:
    """One Claude call whose answer must be JSON matching `schema`. Returns (data, meta)."""
    payload = {"model": claude_model(), "system": system, "content": content,
               "schema": schema, "effort": effort}

    def live():
        import anthropic
        try:
            # streamed so a large max_tokens cannot hit the SDK's 10-minute non-streaming limit
            with anthropic.Anthropic().beta.messages.stream(
                model=claude_model(), max_tokens=max_tokens, system=system,
                messages=[{"role": "user", "content": content}],
                output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
                **_fallbacks(claude_model()),
            ) as stream:
                r = stream.get_final_message()
        except anthropic.APIError as e:  # connection, timeout, auth, rate limit, 5xx (after SDK retries)
            raise LLMError(f"Claude API error: {type(e).__name__}: {e}") from e
        if r.stop_reason in ("refusal", "max_tokens"):
            raise LLMError(f"Claude stopped early: {r.stop_reason}")
        text = next((b.text for b in r.content if b.type == "text"), "")
        return {"text": text, "model": r.model,
                "usage": {"input_tokens": r.usage.input_tokens, "output_tokens": r.usage.output_tokens}}

    out, key = _cassette("claude", payload, live)
    try:
        data = json.loads(out["text"])
        jsonschema.validate(data, schema)
    except (json.JSONDecodeError, jsonschema.ValidationError) as e:
        raise LLMError(f"Claude returned unusable output: {str(e)[:200]}") from e
    return data, {"cassette": key, "mode": mode("claude"), "usage": out.get("usage")}


def _claude_step(model: str, system: str, messages: list, tools: list, effort: str, max_tokens: int,
                 timeout: float) -> dict:
    """One streamed Messages API call with tools, returned as plain JSON for the cassette."""
    import anthropic
    try:
        with anthropic.Anthropic().beta.messages.stream(
            model=model, max_tokens=max_tokens, system=system, messages=messages, timeout=timeout,
            tools=[{**t, "eager_input_streaming": True} for t in tools],  # inputs are schema-checked in claude_agent
            output_config={"effort": effort}, cache_control={"type": "ephemeral"}, **_fallbacks(model),
        ) as stream:
            r = stream.get_final_message()
    except anthropic.APIError as e:
        raise LLMError(f"Claude API error: {type(e).__name__}: {e}") from e
    except ValueError as e:  # the SDK could not parse a streamed tool input
        raise LLMError(f"Claude sent an unparseable tool input: {e}") from e
    usage = {k: getattr(r.usage, k, 0) or 0 for k in
             ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")}
    # thinking blocks go back unchanged on the next step, so the full content is kept
    return {"content": [b.model_dump(mode="json", exclude_none=True) for b in r.content],
            "stop_reason": r.stop_reason, "model": r.model, "usage": usage}


def claude_agent(system: str, prompt: list, tools: list[Tool], budget: Budget | None = None, *,
                 model: str | None = None, effort: str = "low", max_tokens: int = 8000,
                 on_step: Callable[..., None] = lambda event, **data: None) -> tuple[dict, dict]:
    """Run a tool loop until the model makes an accepted call to a final tool.

    Each model step goes through a cassette. A tool input that fails its schema, an unknown
    tool, or a ToolError goes back to the model as an error result; it is never run.

    Args:
        system: the system prompt; it stays the same for the whole loop so the cache holds.
        prompt: content blocks of the first user message.
        tools: the tools for this loop, already bound to the session (customer, night, group).
        budget: tool-call, token and time limits; defaults to Budget().
        model: defaults to claude_model(); one model per loop, as switching breaks the cache.
        effort: fixed for the loop, for the same reason.
        max_tokens: per step, thinking included.
        on_step: called as on_step(event, **data) for "llm_call", "tool_call" and "tool_result".

    Returns:
        (answer, meta). answer is {"tool", "input", "result"} for the accepted final call.
        meta is {"cassettes", "mode", "usage", "tool_calls"}, usage summed over the steps.

    Raises:
        LLMError: the API failed, refused or cut an answer off, or a budget ran out.
    """
    budget, model = budget or Budget(), model or claude_model()
    by_name = {t.name: t for t in tools}
    defs = [{"name": t.name, "description": t.description, "input_schema": t.input_schema} for t in tools]
    nudge = "Finish by calling one of: " + ", ".join(t.name for t in tools if t.final) + "."
    messages, keys, usage, calls = [{"role": "user", "content": prompt}], [], Counter(), 0
    deadline = time.monotonic() + budget.seconds
    while True:
        left = deadline - time.monotonic()
        if left <= 0 or calls >= budget.tool_calls or sum(usage.values()) >= budget.tokens:
            raise LLMError(f"agent over budget: {calls} tool calls, {sum(usage.values())} tokens")
        payload = {"model": model, "system": system, "messages": messages, "tools": defs, "effort": effort}
        out, key = _cassette("claude", payload,
                             lambda: _claude_step(model, system, messages, defs, effort, max_tokens, left))
        keys.append(key)
        usage.update(out.get("usage") or {})
        on_step("llm_call", model=out.get("model", model), cassette=key, mode=mode("claude"),
                stop_reason=out["stop_reason"], usage=out.get("usage"))
        if out["stop_reason"] in ("refusal", "max_tokens"):  # a cut-off tool input must never run
            raise LLMError(f"Claude stopped early: {out['stop_reason']}")
        messages.append({"role": "assistant", "content": out["content"]})
        uses = [b for b in out["content"] if b["type"] == "tool_use"]
        if not uses:  # tool_choice cannot force a call on Opus 5.5, so ask again; it still costs a call
            calls += 1
            messages.append({"role": "user", "content": [{"type": "text", "text": nudge}]})
            continue
        results = []
        for b in uses:
            if calls >= budget.tool_calls:  # one answer can ask for many tools at once
                raise LLMError(f"agent over budget: {calls} tool calls")
            calls += 1
            t = by_name.get(b["name"])
            on_step("tool_call", tool=b["name"], input=b["input"])
            try:
                if t is None:
                    raise ToolError(f"unknown tool {b['name']}")
                jsonschema.validate(b["input"], t.input_schema)
                result = t.run(b["input"])
            except (ToolError, jsonschema.ValidationError) as e:
                err = e.message if isinstance(e, jsonschema.ValidationError) else str(e)
                on_step("tool_result", tool=b["name"], error=err)
                results.append({"type": "tool_result", "tool_use_id": b["id"], "content": err, "is_error": True})
                continue
            on_step("tool_result", tool=b["name"], result=result)
            if t.final:
                return ({"tool": t.name, "input": b["input"], "result": result},
                        {"cassettes": keys, "mode": mode("claude"), "usage": dict(usage), "tool_calls": calls})
            results.append({"type": "tool_result", "tool_use_id": b["id"],
                            "content": json.dumps(result, ensure_ascii=False)})
        messages.append({"role": "user", "content": results})


def transcribe(path: str | pathlib.Path) -> tuple[dict, dict]:
    """Whisper transcript of a voice note: {text, language, segments:[{no_speech_prob, avg_logprob}]}."""
    path = pathlib.Path(path)
    audio = path.read_bytes()
    payload = {"model": whisper_model(), "audio_sha256": hashlib.sha256(audio).hexdigest()}

    def live():
        import openai
        try:
            r = openai.OpenAI().audio.transcriptions.create(
                model=whisper_model(), file=(path.name, audio), response_format="verbose_json")
        except openai.OpenAIError as e:
            raise LLMError(f"Whisper error: {type(e).__name__}: {e}") from e
        segs = [{"no_speech_prob": float(getattr(s, "no_speech_prob", 0.0)),
                 "avg_logprob": float(getattr(s, "avg_logprob", 0.0))} for s in (r.segments or [])]
        return {"text": r.text, "language": getattr(r, "language", None), "segments": segs}

    out, key = _cassette("whisper", payload, live)
    return out, {"cassette": key, "mode": mode("whisper")}
