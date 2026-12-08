"""The tool loop in chs/llm.py, driven by a scripted fake model: no network, no keys."""
import copy

import pytest

from chs import llm
from chs.llm import Budget, LLMError, Tool, ToolError

READINGS = {"M1": [410, 0, 0]}
OBJ = lambda **props: {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}
STR = {"type": "string"}


def use(name, inp, id="t1"):
    return {"type": "tool_use", "id": id, "name": name, "input": inp}


def step(*blocks, stop="tool_use", tokens=100):
    return {"content": list(blocks), "stop_reason": stop, "model": "fake",
            "usage": {"input_tokens": tokens, "output_tokens": 10}}


def tools(ran: list):
    def readings(i):
        ran.append(i["meter"])
        if i["meter"] not in READINGS:
            raise ToolError(f"no meter {i['meter']}")
        return READINGS[i["meter"]]

    def submit(i):
        if i["meter"] not in ran:
            raise ToolError("cite a meter you looked up")
        return {"accepted": True}
    return [Tool("readings", "Nightly readings for one meter.", OBJ(meter=STR), readings),
            Tool("submit_finding", "Your final answer.", OBJ(meter=STR, cause=STR), submit, final=True)]


@pytest.fixture
def model(monkeypatch, tmp_path):
    """script(*steps) makes the fake model answer with these steps in order; returns the requests it got."""
    monkeypatch.setattr(llm, "CASSETTES", tmp_path)
    monkeypatch.setenv("LLM_MODE", "record")

    def script(*steps):
        q, sent = list(steps), []

        def fake(model, system, messages, tools, effort, max_tokens, timeout):
            sent.append(copy.deepcopy(messages))
            return q.pop(0)
        monkeypatch.setattr(llm, "_claude_step", fake)
        return sent
    return script


def run(ran=None, budget=None, events=None, prompt="Investigate group G1."):
    on_step = (lambda e, **d: events.append(e)) if events is not None else (lambda e, **d: None)
    return llm.claude_agent("You are an analyst.", [{"type": "text", "text": prompt}],
                            tools(ran if ran is not None else []), budget, on_step=on_step)


def test_runs_tools_until_an_accepted_final_call(model):
    sent = model(step(use("readings", {"meter": "M1"})),
                 step(use("submit_finding", {"meter": "M1", "cause": "stuck register"}, id="t2")))
    events = []
    answer, meta = run(events=events)
    assert answer == {"tool": "submit_finding", "input": {"meter": "M1", "cause": "stuck register"},
                      "result": {"accepted": True}}
    assert sent[1][-1]["content"] == [{"type": "tool_result", "tool_use_id": "t1", "content": "[410, 0, 0]"}]
    assert meta["tool_calls"] == 2 and meta["usage"]["input_tokens"] == 200 and len(meta["cassettes"]) == 2
    assert events == ["llm_call", "tool_call", "tool_result", "llm_call", "tool_call", "tool_result"]


def test_bad_calls_go_back_as_errors_and_are_not_run(model):
    sent = model(step(use("readings", {"meter": 5}), use("readings", {"meter": "X"}, id="t2"),
                      use("send_work_order", {}, id="t3"), use("submit_finding", {"meter": "M9", "cause": "?"}, id="t4")),
                 step(use("submit_finding", {"meter": "X", "cause": "no such meter"}, id="t5")))
    ran = []
    answer, _ = run(ran, budget=Budget(tool_calls=10))
    assert ran == ["X"]  # the schema-invalid call never ran
    errors = sent[1][-1]["content"]
    assert [e["tool_use_id"] for e in errors if e.get("is_error")] == ["t1", "t2", "t3", "t4"]
    assert answer["input"]["meter"] == "X"  # accepted only because the model looked it up


@pytest.mark.parametrize("stop", ["refusal", "max_tokens"])
def test_a_refused_or_cut_off_answer_never_runs_its_tools(model, stop):
    model(step(use("readings", {"meter": "M1"}), stop=stop))
    ran = []
    with pytest.raises(LLMError, match=stop):
        run(ran)
    assert ran == []


def test_budgets_end_the_loop(model):
    model(*[step(use("readings", {"meter": "M1"}, id=f"t{i}")) for i in range(3)])
    with pytest.raises(LLMError, match="budget"):
        run(budget=Budget(tool_calls=2))
    model(step(use("readings", {"meter": "M1"}), use("readings", {"meter": "M1"}, id="t2")))
    with pytest.raises(LLMError, match="budget"):
        run(budget=Budget(tool_calls=1))  # two calls in one answer
    model(step(use("readings", {"meter": "M1"}), tokens=2000), step(use("readings", {"meter": "M1"}, id="t2")))
    with pytest.raises(LLMError, match="budget"):
        run(budget=Budget(tokens=1000))


def test_an_answer_without_a_tool_call_is_nudged_and_counted(model):
    sent = model(step({"type": "text", "text": "The register looks stuck."}, stop="end_turn"),
                 step(use("readings", {"meter": "M1"})),
                 step(use("submit_finding", {"meter": "M1", "cause": "stuck register"}, id="t2")))
    _, meta = run()
    assert sent[1][-1]["content"][0]["text"] == "Finish by calling one of: submit_finding."
    assert meta["tool_calls"] == 3
    model(*[step({"type": "text", "text": "Thinking aloud."}, stop="end_turn")] * 3)
    with pytest.raises(LLMError, match="budget"):
        run(budget=Budget(tool_calls=3))


def test_every_step_is_recorded_and_replays_offline(model, monkeypatch):
    model(step(use("readings", {"meter": "M1"})),
          step(use("submit_finding", {"meter": "M1", "cause": "stuck register"}, id="t2")))
    recorded = run()
    monkeypatch.setenv("LLM_MODE", "replay")
    monkeypatch.setattr(llm, "_claude_step", lambda *a: pytest.fail("replay must not call the API"))
    replayed = run()
    assert replayed[0] == recorded[0] and replayed[1]["cassettes"] == recorded[1]["cassettes"]
    with pytest.raises(LLMError, match="replay mode"):
        run(prompt="Investigate group G2.")  # a changed input has no recording: the caller falls back


def test_haiku_is_not_sent_a_server_side_fallback():
    assert llm._fallbacks("claude-haiku-5-5") == {}
    assert llm._fallbacks("claude-opus-5-5")["fallbacks"] == "default"
