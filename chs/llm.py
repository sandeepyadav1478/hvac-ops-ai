"""The only module that talks to AI services: Claude (JSON answers) and Whisper (speech-to-text).

Every call goes through a cassette so reviewers can run the project with no API key:
  LLM_MODE=auto    (default) record when the service's key is set, replay when it is not
  LLM_MODE=live    call the API, save nothing
  LLM_MODE=record  call the API and save the response under cassettes/
  LLM_MODE=replay  never call the API; a missing cassette counts as "AI unavailable"
A cassette is keyed by a hash of the full request, so any change to a prompt or input misses
the cassette, and the caller falls back to its no-AI path rather than replaying a stale answer.
"""
import hashlib
import json
import os
import pathlib

import jsonschema

ROOT = pathlib.Path(__file__).resolve().parent.parent
CASSETTES = ROOT / "cassettes"
KEY_ENV = {"claude": "ANTHROPIC_API_KEY", "whisper": "OPENAI_API_KEY"}


class LLMError(Exception):
    """The AI service is down, refused, or returned something we cannot use."""


def claude_model() -> str:
    return os.getenv("CLAUDE_MODEL", "claude-opus-5-5")


def whisper_model() -> str:
    return os.getenv("WHISPER_MODEL", "whisper-1")


def mode(kind: str) -> str:
    m = os.getenv("LLM_MODE", "auto")
    if m == "auto":
        return "record" if os.getenv(KEY_ENV[kind]) else "replay"
    return m


def _cassette(kind: str, payload: dict, live) -> tuple[dict, str]:
    key = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:20]
    path = CASSETTES / kind / f"{key}.json"
    m = mode(kind)
    if m == "replay":
        if not path.exists():
            raise LLMError(f"replay mode and no recorded {kind} answer for this input ({key})")
        return json.loads(path.read_text(encoding="utf-8")), key
    out = live()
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
                # on a safety-classifier refusal, the API re-runs the request on a fallback model
                betas=["server-side-fallback-2026-07-01"], fallbacks="default",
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
