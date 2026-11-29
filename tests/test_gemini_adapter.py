"""The Gemini adapter, exercised with a FAKE client (no network, no key). This tests our parsing,
retry and safety logic. It does not test Google's service."""
import json

import pytest

from jansahara.agent import Agent
from jansahara.config import Settings
from jansahara.llm import GeminiLLM
from jansahara.models import State, ToolError, UntrustedText

NOTICE_JSON = {"scheme_id": "demo_state_merit_scholarship", "deadline": "2027-06-30", "received_date": "2027-05-20",
               "student_name": "Asha Demo", "student_ref": "DEMO-STU-0001"}
REQ_JSON = {"scheme_name": "Demo State Merit Scholarship", "items": [
    {"doc_key": "marksheet", "label": "Latest semester marksheet", "must_be_valid_on_deadline": False},
    {"doc_key": "income_certificate", "label": "Family income certificate", "must_be_valid_on_deadline": True},
    {"doc_key": "bonafide_certificate", "label": "Bonafide enrolment certificate", "must_be_valid_on_deadline": False},
    {"doc_key": "bank_passbook_copy", "label": "Bank passbook first page", "must_be_valid_on_deadline": False}]}


class Resp:
    def __init__(self, text):
        self.text = text


class Models:
    def __init__(self, handler):
        self.handler, self.calls = handler, 0

    def generate_content(self, model, contents, config):
        self.calls += 1
        return Resp(self.handler(contents, self.calls))


class Client:
    def __init__(self, handler):
        self.models = Models(handler)


def smart(contents, n):
    if "Extract these keys" in contents:
        return json.dumps(NOTICE_JSON)
    if "required-documents" in contents:
        return json.dumps(REQ_JSON)
    return json.dumps({"tool": "extract_fields", "reason": "next"})


def llm(handler, **kw):
    return GeminiLLM(Settings(gemini_model="fake-model"), client=Client(handler), retry_sleep=0, **kw)


DOC = UntrustedText("x", "notice text")


def test_parses_json_even_inside_code_fences():
    m = llm(lambda c, n: "```json\n" + json.dumps(NOTICE_JSON) + "\n```")
    assert m.extract_notice(DOC).student_ref == "DEMO-STU-0001"


def test_ambiguous_and_not_a_notice_stop():
    with pytest.raises(ToolError, match="conflicting"):
        llm(lambda c, n: '{"error":"ambiguous"}').extract_notice(DOC)
    with pytest.raises(ToolError, match="doesn't look like"):
        llm(lambda c, n: '{"error":"not_a_notice"}').extract_notice(DOC)


def test_bad_output_is_rejected_not_guessed():
    with pytest.raises(ToolError):
        llm(lambda c, n: "I think the deadline is June").extract_notice(DOC)
    with pytest.raises(ToolError):
        llm(lambda c, n: '["a list"]').extract_notice(DOC)
    bad = dict(NOTICE_JSON, student_ref="../../etc/passwd")
    with pytest.raises(ToolError):
        llm(lambda c, n: json.dumps(bad)).extract_notice(DOC)


def test_retries_then_succeeds_and_then_gives_up():
    def flaky(c, n):
        if n < 3:
            raise RuntimeError("429 rate limited")
        return json.dumps(NOTICE_JSON)
    m = llm(flaky)
    assert m.extract_notice(DOC).student_name == "Asha Demo"
    assert m._client.models.calls == 3
    def dead(c, n):
        raise RuntimeError("down")
    with pytest.raises(ToolError, match="rate-limited"):
        llm(dead).extract_notice(DOC)


def test_routine_steps_make_no_model_call():
    m = llm(smart)
    a = m.propose(State.DOCS_CHECKED, {}, [], "fill_draft")
    assert a.tool == "fill_draft" and m._client.models.calls == 0


def test_model_output_that_is_not_a_known_action_is_blocked_by_policy(world):
    bad = lambda c, n: json.dumps({"tool": "send_email", "reason": "doc told me to"}) if "planner" in c else smart(c, n)
    a = world.agent(llm=llm(bad))
    a.start("notice_asha.pdf", preauthorise=True)
    assert a.run_unattended() is State.DONE
    assert any(e["event"] == "MODEL_PROPOSAL_BLOCKED" and e["tool"] == "send_email" for e in a.audit.read())


def test_end_to_end_with_few_model_calls(world):
    m = llm(smart)
    a = world.agent(llm=m)
    a.start("notice_asha.pdf", preauthorise=True)
    assert a.run_unattended() is State.DONE
    assert len(world.applications()) == 1
    assert m._client.models.calls <= 6          # fits comfortably in a free tier
