"""Part A behaviour, with the AI replaced by scripted answers. No network, no keys."""
import datetime as dt
import json

import jsonschema
import pytest

from chs import llm
from chs.parta import dispatcher, store
from chs.parta.assistant import DUBAI, OUT_SCHEMA, Conversation
from chs.parta.messages import EMERGENCY_LINE, msg
from chs.parta.records import Records

MONDAY_10 = dt.datetime(2026, 11, 30, 10, 0, tzinfo=DUBAI)
SATURDAY_22 = dt.datetime(2026, 11, 28, 22, 0, tzinfo=DUBAI)
SARA, RAVI, UNKNOWN = "+971500000101", "+971500000103", "+971500009999"
TEXT = lambda s: [{"type": "text", "content": s}]


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("CHS_RUNS_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_MODE", "replay")


def X(**kw) -> dict:
    """A schema-valid AI extraction with sensible defaults."""
    base = dict(customer_language="en", voice_note_unclear=False, contact_name="", company_or_site="",
                machine_serial_mentioned="", machine_serial_source="none", machine_choice_serial="", machine_type="",
                symptoms=["not cooling"], error_codes=[], safety_concern=False, urgency_suggested="P2",
                urgency_reason="", customer_requested_time="", issue_summary_en="AC not cooling", attachments=[],
                missing_info=[], ready_for_ticket=True, reply="Thanks, we have logged this.",
                reply_en="Thanks, we have logged this.")
    base.update(kw)
    jsonschema.validate(base, OUT_SCHEMA)
    return base


def script(monkeypatch, *answers):
    """Make the AI return these answers in order; an Exception instance is raised instead."""
    q, seen = list(answers), []

    def fake(system, prompt, tools, budget=None, **_):
        seen.append(prompt)
        a = q.pop(0)
        if isinstance(a, Exception):
            raise a
        return {"tool": "submit_turn", "input": a, "result": {"accepted": True}}, \
            {"cassettes": ["test"], "mode": "test", "usage": None, "tool_calls": 1}
    monkeypatch.setattr(llm, "claude_agent", fake)
    return seen


def valid(conv: Conversation) -> dict:
    t = conv.ticket()
    jsonschema.validate(t, Records().ticket_schema)
    assert t["dispatcher_confirmation_required"] is True
    return t


def test_unknown_number_gets_no_records_and_is_flagged(monkeypatch):
    seen = script(monkeypatch, X(reply="Is this about Harbourview Dental Clinic?", reply_en="Is this about Harbourview Dental Clinic?"))
    conv = Conversation(UNKNOWN, now=MONDAY_10)
    reply = conv.handle(TEXT("My AC is not working"))
    context = json.dumps(seen[0], ensure_ascii=False)
    assert "Harbourview" not in context and "VRF-HD-4410" not in context  # nothing private was sent to the AI
    assert "Harbourview" not in reply  # and a leak in the AI's reply is blocked
    t = valid(conv)
    assert t["customer_verified"] is False and t["customer_id"] is None
    assert "UNVERIFIED" in t["notes_for_dispatcher"]


@pytest.mark.parametrize("bad_en", ["An engineer will arrive at 3pm today.", "Our technician is on the way.",
                                     "The visit is free under your AMC.", "It will cost 200 AED."])
def test_promises_of_time_price_or_cover_are_replaced(monkeypatch, bad_en):
    script(monkeypatch, X(reply=bad_en, reply_en=bad_en, customer_requested_time="today by 3pm"))
    conv = Conversation(SARA, now=MONDAY_10)
    reply = conv.handle(TEXT("Can you come today by 3pm?"))
    assert bad_en not in reply
    assert msg("requested_time", "en", t="today by 3pm") in reply  # passed on, not agreed
    t = valid(conv)
    assert t["customer_requested_time"] == "today by 3pm"
    assert "blocked by the policy check" in t["notes_for_dispatcher"]


def test_safety_symptom_escalates_even_if_ai_misses_it(monkeypatch):
    script(monkeypatch, X(symptoms=["burning smell from the compressor"], safety_concern=False, urgency_suggested="P3"))
    conv = Conversation(SARA, now=MONDAY_10)
    reply = conv.handle(TEXT("There is a burning smell from the unit"))
    t = valid(conv)
    assert t["urgency_suggested"] == "P1" and t["status"] == "escalated_to_human_now" and t["safety_concern"]
    assert EMERGENCY_LINE in reply


def test_negated_safety_word_does_not_escalate(monkeypatch):
    script(monkeypatch, X(symptoms=["no smoke or burning smell"], urgency_suggested="P2"))
    conv = Conversation(SARA, now=MONDAY_10)
    conv.handle(TEXT("Compressor tripped, no smoke or burning smell"))
    assert valid(conv)["urgency_suggested"] == "P2"


def test_ai_down_still_queues_a_ticket(monkeypatch):
    script(monkeypatch, llm.LLMError("timeout"), llm.LLMError("timeout"))
    monkeypatch.setenv("LLM_MODE", "live")  # live mode retries once
    conv = Conversation(SARA, now=MONDAY_10)
    reply = conv.handle(TEXT("VRF-HD-4410 showing E4, rooms getting hot"))
    assert reply.startswith(msg("fallback", "en"))
    t = valid(conv)
    assert conv.ticket_id and t["status"] == "pending_dispatcher_review"
    assert t["machine_serial"] == "VRF-HD-4410"  # found by plain code while the AI is down
    assert "AI unavailable" in t["notes_for_dispatcher"]
    assert [i["ticket_id"] for i in store.tickets()] == [conv.ticket_id]


def test_rubbish_ai_output_is_rejected(monkeypatch):
    monkeypatch.setattr(llm, "_cassette", lambda kind, payload, live: ({"text": "Sure! Here is your ticket"}, "k"))
    with pytest.raises(llm.LLMError):
        llm.claude_json("s", [], OUT_SCHEMA)
    junk = {"content": [{"type": "tool_use", "id": "u1", "name": "submit_turn", "input": {"reply": "hi"}}], "stop_reason": "tool_use"}
    monkeypatch.setattr(llm, "_cassette", lambda kind, payload, live: (junk, "k"))
    conv = Conversation(SARA, now=MONDAY_10)
    conv.handle(TEXT("AC broken"))  # a schema-invalid turn, every time, runs out the budget: the no-AI path
    assert conv.ai_failed and conv.ticket_id


def test_safety_keyword_net_while_ai_down(monkeypatch):
    script(monkeypatch, llm.LLMError("down"))
    conv = Conversation(SARA, now=MONDAY_10)
    conv.handle(TEXT("Sparks and smoke coming from the outdoor unit"))
    t = valid(conv)
    assert t["urgency_suggested"] == "P1" and t["status"] == "escalated_to_human_now"


def test_serial_from_photo_matches_own_machine_and_flags_duplicate(monkeypatch):
    script(monkeypatch, X(machine_serial_mentioned="CR-MD-6602", machine_serial_source="photo"))
    conv = Conversation(RAVI, now=MONDAY_10)
    conv.handle([{"type": "image", "file": "images/S3_nameplate_cold_room_unit.png"}, *TEXT("not cooling")])
    t = valid(conv)
    assert t["machine_serial"] == "CR-MD-6602" and t["machine_match"] == "matched_from_photo"
    assert t["duplicate_of"] == "TCK-24071"
    assert t["contract_level_on_record"]
    assert t["attachments"][0]["type"] == "image"


def test_serial_of_another_customer_is_not_trusted(monkeypatch):
    script(monkeypatch, X(machine_serial_mentioned="VRF-HD-4410", machine_serial_source="customer_text"))
    conv = Conversation(RAVI, now=MONDAY_10)
    conv.handle(TEXT("Unit VRF-HD-4410 not cooling"))
    t = valid(conv)
    assert t["machine_match"] == "inferred_needs_confirmation"
    assert t["contract_level_on_record"] is None  # never show another customer's contract
    assert "not linked to this sender" in t["notes_for_dispatcher"]


def test_asks_follow_ups_then_logs_after_three_rounds(monkeypatch):
    ask = X(ready_for_ticket=False, symptoms=[], missing_info=["machine"], reply="Which unit is it?", reply_en="Which unit is it?")
    script(monkeypatch, ask, ask, ask, ask)
    conv = Conversation(RAVI, now=MONDAY_10)
    replies = [conv.handle(TEXT("AC problem")) for _ in range(3)]
    assert replies == ["Which unit is it?"] * 3 and conv.ticket_id is None
    last = conv.handle(TEXT("I don't know"))
    assert last.startswith(msg("logged", "en")) and conv.ticket_id
    assert valid(conv)["status"] == "needs_info"


def test_out_of_hours_message_and_p1_emergency_line(monkeypatch):
    script(monkeypatch, X(urgency_suggested="P2"), X(urgency_suggested="P1", urgency_reason="production stopped"))
    reply = Conversation(SARA, now=SATURDAY_22).handle(TEXT("AC weak"))
    assert msg("out_of_hours", "en") in reply and EMERGENCY_LINE not in reply
    reply = Conversation(SARA, now=SATURDAY_22).handle(TEXT("Whole clinic down"))
    assert EMERGENCY_LINE in reply and msg("out_of_hours", "en") not in reply


def test_unclear_voice_asks_again_then_hands_to_a_person(monkeypatch):
    noise = {"text": "...", "language": "hindi", "segments": [{"no_speech_prob": 0.9, "avg_logprob": -1.5}]}
    monkeypatch.setattr(llm, "transcribe", lambda path: (noise, {"cassette": "t", "mode": "test"}))
    script(monkeypatch)  # the AI must not be called for an unclear voice note
    conv = Conversation("+971500000108", now=MONDAY_10)
    first = conv.handle([{"type": "voice", "file": "audio/S6_unclear_noise.ogg"}])
    assert first == msg("unclear_voice", conv.lang) and conv.ticket_id is None
    conv.handle([{"type": "voice", "file": "audio/S6_unclear_noise.ogg"}])
    t = valid(conv)
    assert conv.ticket_id and t["status"] == "needs_info"
    assert "please call" in t["notes_for_dispatcher"]


def test_dispatcher_is_the_only_way_to_confirm_a_time(monkeypatch):
    script(monkeypatch, X(), X())
    known = Conversation(SARA, now=MONDAY_10)
    known.handle(TEXT("AC not cooling"))
    stranger = Conversation(UNKNOWN, now=MONDAY_10)
    stranger.handle(TEXT("AC not cooling"))
    with pytest.raises(ValueError):
        dispatcher.approve(known.ticket_id, "", "Asha")
    text = dispatcher.approve(known.ticket_id, "Tue 1 Dec 09:00-11:00", "Asha")
    assert "Tue 1 Dec 09:00-11:00" in text
    with pytest.raises(ValueError):
        dispatcher.approve(known.ticket_id, "Wed", "Asha")  # no double booking
    with pytest.raises(PermissionError):
        dispatcher.approve(stranger.ticket_id, "Tue 1 Dec", "Asha")
    dispatcher.approve(stranger.ticket_id, "Tue 1 Dec", "Asha", callback_verified=True)
    sent = store.outbox()
    assert [s["ticket_id"] for s in sent] == [known.ticket_id, stranger.ticket_id]
    assert all(s["sent_by"] == "dispatcher:Asha" for s in sent)


def test_a_later_chat_message_does_not_undo_an_approval(monkeypatch):
    script(monkeypatch, X(), X(symptoms=["not cooling", "noisy"]))
    conv = Conversation(SARA, now=MONDAY_10)
    conv.handle(TEXT("AC not cooling"))
    dispatcher.approve(conv.ticket_id, "Tue 1 Dec 09:00-11:00", "Asha")
    conv.handle(TEXT("It is also making a noise"))  # saves the ticket again
    item = dispatcher.find(conv.ticket_id)
    assert item["dispatcher"]["approved_by"] == "Asha"
    assert "noisy" in item["ticket"]["symptoms"] and item["updated_at"]


def test_an_approval_and_its_message_commit_together_once(monkeypatch):
    script(monkeypatch, X())
    conv = Conversation(SARA, now=MONDAY_10)
    conv.handle(TEXT("AC not cooling"))
    decision = {"approved_by": "Asha", "visit_time": "Tue", "approved_at": "t", "callback_verified": False}
    message = {"at": "t", "to": SARA, "sent_by": "dispatcher:Asha", "text": "Tue"}
    with pytest.raises(KeyError):
        store.approve(conv.ticket_id, decision, {})  # the message write fails...
    assert dispatcher.find(conv.ticket_id)["dispatcher"] is None  # ...so the approval rolls back too
    assert store.approve(conv.ticket_id, decision, message)
    assert not store.approve(conv.ticket_id, {**decision, "approved_by": "Omar"}, message)  # a second dispatcher loses
    assert not store.approve("WA-000000-999", decision, message)
    assert [m["sent_by"] for m in store.outbox()] == ["dispatcher:Asha"]


def test_every_run_is_logged(monkeypatch):
    script(monkeypatch, X())
    conv = Conversation(SARA, now=MONDAY_10)
    conv.handle(TEXT("AC not cooling"))
    events = [json.loads(l)["event"] for l in conv.log.path.read_text().splitlines()]
    assert {"start", "tool_call", "customer_message", "llm_call", "assistant_reply", "ticket"} <= set(events)


def test_intake_loop_checks_serials_only_for_the_senders_own_machines(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "live")
    seen = []

    def run_turn(phone, serial, final):
        steps = [{"content": [{"type": "tool_use", "id": "u1", "name": "check_serial", "input": {"serial": serial}}],
                  "stop_reason": "tool_use"},
                 {"content": [{"type": "tool_use", "id": "u2", "name": "submit_turn", "input": final}], "stop_reason": "tool_use"}]
        monkeypatch.setattr(llm, "_claude_step", lambda model, system, messages, *a: (seen.append(messages[-1]), steps.pop(0))[1])
        conv = Conversation(phone, now=MONDAY_10)
        conv.handle(TEXT(f"{serial} showing E4"))
        return conv, seen[-1]["content"][0]

    conv, result = run_turn(SARA, "vrf hd 4410", X(machine_serial_mentioned="VRF-HD-4410", machine_serial_source="customer_text"))
    assert json.loads(result["content"])["at_sender_sites"] and valid(conv)["machine_match"] == "confirmed_by_customer"
    conv, result = run_turn(UNKNOWN, "VRF-HD-4410", X(ready_for_ticket=False, missing_info=["contact_name", "site"]))
    assert result["is_error"] and "unverified" in result["content"] and "HD" not in result["content"]
    assert valid(conv)["customer_verified"] is False
