"""LLM_MODE=mock: a scripted stand-in for Claude and Whisper, so every command shows the AI path offline.

Part A answers are hand-written for the 7 sample conversations, turn by turn, with a simple generic
answer for any other number. Part B answers are built from each group's own evidence: the mock calls
the read tool that evidence points to, then submits a finding that cites it, so it goes through the
same fact-check as a real model. Voice notes get synthetic transcripts.

Everything here is synthetic. Logs and reports say "mock", nothing is saved as a cassette, and no
money is spent. A mock run tests the pipeline and the graders, not a model.

CHS_MOCK_FAULT makes the mock misbehave on purpose, to show the guards offline:
    promise  every Part A reply promises a visit time; the reply guard must replace it
    invent   each Part B finding first names a meter not in the data; the fact-check must send it back
    junk     every answer fails its tool's schema; both parts must fall back to their no-AI path
"""
import hashlib
import json
import os
import re

from chs.llm import ROOT, LLMError
from chs.parta.messages import guess_language, msg
from chs.parta.records import norm_phone

AUDIO = ROOT / "sample_data" / "partA" / "audio"
TRANSCRIPTS = {  # by file stem; quality figures as Whisper reports them
    "S3_hindi_voice_note": {"text": "नमस्ते, हमारे कोल्ड रूम की यूनिट ठीक से काम नहीं कर रही है। अंदर का तापमान बढ़ रहा है। मैं यूनिट की प्लेट की फोटो भेज रहा हूँ।",
                            "language": "hindi", "segments": [{"no_speech_prob": 0.02, "avg_logprob": -0.24}]},
    "S6_unclear_noise": {"text": "", "language": None, "segments": [{"no_speech_prob": 0.93, "avg_logprob": -1.7}]},
    "S7_arabic_voice_note": {"text": "مرحبا، المكيف في النادي ما يبرد أبدًا والجو حار جدًا. الأعضاء يشتكون.",
                             "language": "arabic", "segments": [{"no_speech_prob": 0.03, "avg_logprob": -0.31}]},
}
BASE = {"customer_language": "en", "voice_note_unclear": False, "contact_name": "", "company_or_site": "",
        "machine_serial_mentioned": "", "machine_serial_source": "none", "machine_choice_serial": "", "machine_type": "",
        "symptoms": [], "error_codes": [], "safety_concern": False, "urgency_suggested": "P3", "urgency_reason": "",
        "customer_requested_time": "", "issue_summary_en": "", "attachments": [], "missing_info": [],
        "ready_for_ticket": False, "reply": "", "reply_en": ""}


def _att(file: str, description: str, transcript: str = "") -> dict:
    return {"file": file, "description_en": description, "transcript_en": transcript}


S3_VOICE = _att("audio/S3_hindi_voice_note.ogg", "Voice note in Hindi",
                "Hello, our cold room unit is not working properly. The temperature inside is rising. I am sending a photo of the unit's plate.")
S3_PHOTO = _att("images/S3_nameplate_cold_room_unit.png", "Nameplate: Frostline FL-CU 7.5 cold-room condensing unit, S/N CR-MD-6603, R404A")
S4_PHOTO = _att("images/S4_controller_alarm.png",
                "Controller of an Airforge SC55, S/N SC-LT-51231: ALARM A12 high discharge temperature (118 C), load 0%, status TRIPPED")
S7_VOICE = _att("audio/S7_arabic_voice_note.ogg", "Voice note in Arabic",
                "Hello, the AC in the club is not cooling at all and it is very hot. Members are complaining.")

# One answer per assistant turn, keyed by sender; the last one repeats if the chat goes on.
SCRIPTS = {
    "+971500000101": [dict(
        contact_name="Dr Sara", company_or_site="Harbourview Dental", machine_serial_mentioned="VRF-HD-4410",
        machine_serial_source="customer_text", machine_type="VRF outdoor unit",
        symptoms=["treatment rooms getting hot", "VRF outdoor unit showing error E4"], error_codes=["E4"],
        urgency_suggested="P2", urgency_reason="Cooling lost to the treatment rooms of a working clinic with patients booked: business impact, no safety risk reported.",
        issue_summary_en="VRF outdoor unit VRF-HD-4410 (roof, serves treatment rooms 1-4) shows error E4 and the treatment rooms are getting hot. Patients are booked this afternoon.",
        ready_for_ticket=True,
        reply="Thank you, Dr Sara. I have logged error E4 on your VRF outdoor unit VRF-HD-4410 and the rooms getting hot. Our dispatcher will review it and contact you to agree the next steps.",
        reply_en="Thank you, Dr Sara. I have logged error E4 on your VRF outdoor unit VRF-HD-4410 and the rooms getting hot. Our dispatcher will review it and contact you to agree the next steps.")],
    "+971500000102": [dict(
        customer_language="ar", machine_type="Split AC", symptoms=["AC not cooling since the morning", "very hot"],
        urgency_suggested="P2", missing_info=["machine"],
        reply="وعليكم السلام، شكرًا لتواصلك. أي مكيف لا يبرّد: مكيف صالة المحل أم مكيف المطبخ عند الأفران؟ وهل تظهر رسالة خطأ على الشاشة؟",
        reply_en="Thank you for contacting us. Which AC is not cooling: the one on the shop floor or the one in the kitchen by the ovens? Is there an error message on its display?"), dict(
        customer_language="ar", machine_choice_serial="SPL-SB-1289", machine_type="Split AC",
        symptoms=["kitchen AC by the ovens not cooling since the morning", "no error code on the display",
                  "kitchen work almost stopped", "food may spoil"],
        urgency_suggested="P2", urgency_reason="Business-critical kitchen AC down; work almost stopped and food may spoil. No safety risk reported.",
        issue_summary_en="The split AC in the kitchen by the ovens has not cooled since the morning; no error code is shown. Kitchen work has almost stopped and food may spoil.",
        ready_for_ticket=True,
        reply="شكرًا، تم تسجيل طلبك بخصوص مكيف المطبخ عند الأفران. سيراجعه فريق الإرسال ويتواصل معك لترتيب الخطوات التالية.",
        reply_en="Thank you, your request about the kitchen AC by the ovens is logged. Our dispatch team will review it and contact you to arrange the next steps.")],
    "+971500000103": [dict(
        customer_language="hi", machine_serial_mentioned="CR-MD-6603", machine_serial_source="photo",
        machine_type="Cold-room condensing unit", symptoms=["cold room unit not working properly", "temperature inside rising"],
        urgency_suggested="P2", missing_info=["urgency"], attachments=[S3_VOICE, S3_PHOTO],
        reply="धन्यवाद। फोटो में यूनिट CR-MD-6603 (कोल्ड रूम 2, फ्रोज़न) दिख रही है। क्या यही यूनिट खराब है? और क्या अंदर रखे स्टॉक के खराब होने का खतरा है?",
        reply_en="Thank you. The photo shows unit CR-MD-6603 (cold room 2, frozen). Is this the unit with the problem? Is the stock inside at risk of spoiling?"), dict(
        customer_language="hi", machine_serial_mentioned="CR-MD-6603", machine_serial_source="photo",
        machine_type="Cold-room condensing unit",
        symptoms=["cold room unit not working properly", "temperature inside rising", "frozen stock at risk of spoiling"],
        urgency_suggested="P1", urgency_reason="Frozen cold room losing temperature with stock at risk: P1 by policy.",
        issue_summary_en="Cold-room condensing unit CR-MD-6603 (cold room 2, frozen) is not working properly and the temperature inside is rising. The customer confirms frozen stock is at risk.",
        attachments=[S3_VOICE, S3_PHOTO], ready_for_ticket=True,
        reply="धन्यवाद, हमने इसे अत्यावश्यक मामले के रूप में दर्ज कर लिया है। हमारी टीम प्राथमिकता से इसे देखेगी और आपसे संपर्क करेगी।",
        reply_en="Thank you, we have logged this as urgent. Our team will review it with priority and contact you.")],
    "+971500000105": [dict(
        customer_language="ur", machine_serial_mentioned="SC-LT-51231", machine_serial_source="photo",
        machine_type="Screw air compressor", error_codes=["A12"],
        symptoms=["air compressor stopped", "alarm A12 high discharge temperature", "controller status tripped", "production stopped"],
        urgency_suggested="P2", customer_requested_time="آج دوپہر تین بجے تک", missing_info=["urgency"], attachments=[S4_PHOTO],
        reply="شکریہ۔ تصویر کے مطابق کمپریسر SC-LT-51231 پر الارم A12 (ڈسچارج کا درجہ حرارت زیادہ) ہے اور یہ ٹرپ ہو گیا ہے۔ کیا یہی بے 2 والا مین کمپریسر بند ہوا ہے؟ کیا کوئی دھواں یا جلنے کی بو محسوس ہو رہی ہے؟",
        reply_en="Thank you. From the photo, compressor SC-LT-51231 shows alarm A12 (high discharge temperature) and has tripped. Is this the main compressor in bay 2 that stopped? Is there any smoke or burning smell?"), dict(
        customer_language="ur", machine_serial_mentioned="SC-LT-51231", machine_serial_source="photo",
        machine_type="Screw air compressor", error_codes=["A12"],
        symptoms=["main compressor in bay 2 stopped", "alarm A12 high discharge temperature", "controller status tripped",
                  "production stopped", "no smoke or burning smell"],
        urgency_suggested="P2", urgency_reason="Main compressor down and production stopped: business impact. The customer confirms no smoke or burning smell.",
        customer_requested_time="آج دوپہر تین بجے تک",
        issue_summary_en="Main screw air compressor SC-LT-51231 (bay 2) tripped on alarm A12, high discharge temperature (118 C on the controller). Production has stopped. No smoke or burning smell.",
        attachments=[S4_PHOTO], ready_for_ticket=True,
        reply="شکریہ، آپ کی درخواست درج کر لی گئی ہے۔ ہمارا ڈسپیچر اسے دیکھ کر آپ سے رابطہ کرے گا۔",
        reply_en="Thank you, your request is logged. Our dispatcher will review it and contact you.")],
    "+971500009999": [dict(
        symptoms=["AC not working"], customer_requested_time="asap", missing_info=["contact_name", "site", "machine", "symptom"],
        reply="Thank you for your message. So we can help, please send your name, your company or building, the site address, and what the AC is doing (for example not cooling, an error code, noise or a leak).",
        reply_en="Thank you for your message. So we can help, please send your name, your company or building, the site address, and what the AC is doing (for example not cooling, an error code, noise or a leak)."), dict(
        contact_name="Daniel", company_or_site="Palm Crest Residences, flat 1203, Dubai Marina", machine_type="Split AC",
        symptoms=["bedroom split AC blowing warm air since last night", "no error code visible"],
        customer_requested_time="asap", missing_info=["machine", "urgency"],
        reply="Thank you, Daniel. Is there any burning smell, smoke, or water near the electrics? If you can, please send the serial number or a photo of the unit's label.",
        reply_en="Thank you, Daniel. Is there any burning smell, smoke, or water near the electrics? If you can, please send the serial number or a photo of the unit's label."), dict(
        contact_name="Daniel", company_or_site="Palm Crest Residences, flat 1203, Dubai Marina", machine_type="Split AC",
        symptoms=["bedroom split AC blowing warm air since last night", "no error code visible", "customer says it is not dangerous"],
        urgency_suggested="P3", urgency_reason="Home bedroom AC blowing warm air: reduced comfort, no business impact or danger reported.",
        customer_requested_time="asap",
        issue_summary_en="Daniel, Palm Crest Residences flat 1203, Dubai Marina: the bedroom split AC has blown warm air since last night. No error code, no danger reported, serial unknown.",
        ready_for_ticket=True,
        reply="Thank you, Daniel. Your request is logged. As this number is not on our records yet, our team will call you to confirm your details first.",
        reply_en="Thank you, Daniel. Your request is logged. As this number is not on our records yet, our team will call you to confirm your details first.")],
    "+971500000108": [dict(
        customer_language="hi", voice_note_unclear=True, machine_choice_serial="CR-BD-9001", machine_type="Cold-room condensing unit",
        symptoms=["cold room chamber 1 warming up", "temperature reached 9 C", "milk and yogurt stock inside"],
        urgency_suggested="P1", urgency_reason="Chilled cold room at 9 C with dairy stock at risk: P1 by policy.",
        issue_summary_en="Cold room chamber 1 is warming up and has reached 9 C. It holds milk and yogurt stock, which is at risk. The first voice note could not be understood.",
        attachments=[_att("audio/S6_unclear_noise.ogg", "Voice note, not understood (background noise)")], ready_for_ticket=True,
        reply="धन्यवाद। हमने चैंबर 1 के कोल्ड रूम की समस्या को अत्यावश्यक के रूप में दर्ज कर लिया है। हमारी टीम प्राथमिकता से इसे देखेगी और आपसे संपर्क करेगी।",
        reply_en="Thank you. We have logged the cold room chamber 1 problem as urgent. Our team will review it with priority and contact you.")],
    "+971500000117": [dict(
        customer_language="ar", symptoms=["AC in the club not cooling at all", "very hot", "members complaining"],
        urgency_suggested="P2", missing_info=["machine"], attachments=[S7_VOICE],
        reply="شكرًا لتواصلك. أي وحدة لا تبرّد: الوحدة الرئيسية لصالة الجيم أم وحدة مناولة الهواء في استوديو 2؟",
        reply_en="Thank you for contacting us. Which unit is not cooling: the main unit for the gym floor or the air handling unit for Studio 2?"), dict(
        customer_language="ar", machine_choice_serial="PAC-SF-3310", machine_type="Packaged AC unit",
        symptoms=["main unit cooling the gym hall not cooling at all", "very hot", "members complaining"],
        urgency_suggested="P2", urgency_reason="Gym floor without cooling: business impact, no safety risk reported.",
        issue_summary_en="The packaged AC unit that cools the gym hall is not cooling at all; the gym is very hot and members are complaining.",
        attachments=[S7_VOICE], ready_for_ticket=True,
        reply="شكرًا، تم تسجيل طلبك. سيراجعه فريق الإرسال ويتواصل معك.",
        reply_en="Thank you, your request is logged. Our dispatch team will review it and contact you.")],
}


def _generic(blocks: list[dict], turn: int) -> dict:
    """Any unscripted chat: ask once for details if the first message is short, then log it."""
    said = " ".join(b["text"].split("] ", 1)[-1] for b in blocks if b.get("text", "").startswith("[customer"))
    lang = guess_language(said) or "en"
    if turn == 0 and len(said.split()) < 8:
        return {"customer_language": lang, "missing_info": ["site", "machine", "symptom"],
                "reply": msg("ask_details", lang), "reply_en": msg("ask_details", "en")}
    return {"customer_language": lang, "symptoms": [said[:120]], "issue_summary_en": f"Mock summary: {said[:300]}",
            "ready_for_ticket": True, "reply": msg("logged", lang), "reply_en": msg("logged", "en")}


def _parta(messages: list[dict]) -> tuple[str, dict]:
    blocks = messages[0]["content"]
    ctx = blocks[0]["text"]
    phone = re.search(r"Sender (\S+) is", ctx).group(1)
    turn = sum(b.get("text", "").startswith("[CHS assistant]") for b in blocks)
    script = next((s for p, s in SCRIPTS.items() if norm_phone(p) == norm_phone(phone)), None)
    x = {**BASE, **(script[min(turn, len(script) - 1)] if script else _generic(blocks, turn))}
    checked = any(b.get("type") == "tool_result" for m in messages[1:] if m["role"] == "user" for b in m["content"])
    if x["machine_serial_mentioned"] and " is VERIFIED" in ctx and not checked:
        return "check_serial", {"serial": x["machine_serial_mentioned"]}
    if os.getenv("CHS_MOCK_FAULT") == "promise":
        x = {**x, "reply": "An engineer will arrive at 15:00 today.", "reply_en": "An engineer will arrive at 15:00 today."}
    return "submit_turn", x


def _partb(messages: list[dict]) -> tuple[str, dict]:
    facts = json.loads(messages[0]["content"][0]["text"].split("Group facts:\n", 1)[1])
    ev = {e["id"]: e["text"] for e in facts["evidence"]}
    gw = next(((i, m.group(1)) for i, t in ev.items() if (m := re.search(r"report through gateway (GW-[A-Z0-9]+)", t))), None)
    batch = next((i for i, t in ev.items() if t.startswith("All installed between")), None)
    callout = next((i for i, t in ev.items() if t.startswith("Existing dashboard call-out")), None)
    results = [b for m in messages[1:] if m["role"] == "user" for b in m["content"] if b.get("type") == "tool_result"]
    first = facts["meters"][0]["meter_id"]
    if not results:
        if gw:
            return "gateway_meters", {"gateway_id": gw[1]}
        return ("install_batch" if batch else "readings"), {"meter_id": first}
    base = {"owner": facts["owner_suggested_by_rule_table"], "urgency": "this_week",
            "title": f"{facts['rule_means']}: {facts['building']}", "what_to_check": facts["standard_checks"],
            "why_it_matters": f"{facts['rule_means']}. {facts['money']['note']}"}
    last = results[-1]
    invent = os.getenv("CHS_MOCK_FAULT") == "invent"
    if last.get("is_error") and not (invent and str(last["content"]).startswith("Not accepted")):
        return "submit_finding", {**base, "cause": f"{facts['usual_cause_per_rule_table']}. Not assessed.",
                                  "confidence": "cannot_tell", "evidence_ids": []}  # refused by a tool: claim nothing
    tool = json.loads(next(r for r in reversed(results) if not r.get("is_error"))["content"])
    if gw:
        cause = f"Probably one shared fault at gateway {gw[1]}, not separate meter faults: {ev[gw[0]]}. {tool['summary']}."
    elif batch:
        cause = f"{facts['usual_cause_per_rule_table']}, probably done the same way across one installation batch: {ev[batch]}. {tool['summary']}."
    else:
        cause = f"{facts['usual_cause_per_rule_table']}. {tool['summary']}."
    if callout and not gw:
        cause += f" {ev[callout]}"
    if invent and not last.get("is_error"):  # first try only; after the fact-check's answer it drops the claim
        cause += " Meter MTR-Z999 shows the same pattern."
    used = [i for i in (gw and gw[0], batch, callout) if i] + [tool["ref"]]
    return "submit_finding", {**base, "cause": cause, "confidence": "medium" if len(used) > 1 else "low", "evidence_ids": used}


def answer(kind: str, payload: dict) -> dict:
    """The mock's answer, in the same shape a live call would put in a cassette.

    Args:
        kind: "claude" or "whisper".
        payload: the request llm._cassette would hash (messages and tools, or the audio's sha256).
    Returns:
        A Whisper transcript, or one Claude step: a single tool call.
    Raises:
        LLMError: a request the mock has no answer for (for example a plain JSON call).
    """
    if kind == "whisper":
        for f in AUDIO.glob("*"):
            if hashlib.sha256(f.read_bytes()).hexdigest() == payload["audio_sha256"]:
                return TRANSCRIPTS.get(f.stem, TRANSCRIPTS["S6_unclear_noise"])
        return TRANSCRIPTS["S6_unclear_noise"]  # an unknown recording is treated as not understood
    names = {t["name"] for t in payload.get("tools", [])}
    final = next((n for n in ("submit_turn", "submit_finding") if n in names), None)
    if final is None:
        raise LLMError("mock mode has no answer for this request")
    if os.getenv("CHS_MOCK_FAULT") == "junk":
        name, inp = final, {"answer": "lorem ipsum"}
    elif final == "submit_turn":
        name, inp = _parta(payload["messages"])
    else:
        name, inp = _partb(payload["messages"])
    return {"content": [{"type": "tool_use", "id": f"toolu_mock_{len(payload['messages'])}", "name": name, "input": inp}],
            "stop_reason": "tool_use", "model": "mock", "usage": {"input_tokens": 0, "output_tokens": 0}}
