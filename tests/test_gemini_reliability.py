"""Gemini reliability, tested with a FAKE client (no network, no key): grounding, bounded retries, failure handling.
These do NOT prove the real service behaves; run `python -m jansahara.gemini_check` with a key for that."""
import json

import pytest

from jansahara.config import Settings
from jansahara.llm import GeminiLLM, classify_error
from jansahara.models import State
from test_gemini_adapter import NOTICE_JSON, REQ_JSON, Client, smart

NOTICE_TEXT = ("RENEWAL NOTICE\nDate: 20th May 2027\nScheme ID: demo_state_merit_scholarship\nStudent: Asha Demo\n"
               "Student Ref: DEMO-STU-0001\nDeadline: 30 June 2027\n")


class HttpErr(Exception):
    def __init__(self, code, msg=""):
        super().__init__(msg or f"{code} error")
        self.code = code


def llm(handler):
    return GeminiLLM(Settings(gemini_model="fake-model"), client=Client(handler), retry_sleep=0)


def agent_with(world, handler, notice_text=None):
    if notice_text is not None:
        (world.settings.mailbox / "n.txt").write_text(notice_text, encoding="utf-8")
    m = llm(handler)
    a = world.agent(llm=m)
    a.start("n.txt" if notice_text is not None else "notice_asha.pdf", preauthorise=True)
    return a, m


# ---------------------------------------------------------------- the model may not invent facts
@pytest.mark.parametrize("key,value,word", [("deadline", "2027-07-15", "deadline"), ("student_name", "Mallory Demo", "student name"),
                                            ("student_ref", "DEMO-STU-9999", "student reference"),
                                            ("scheme_id", "gold_scheme_plus", "scheme"), ("received_date", "2027-01-02", "notice date")])
def test_invented_notice_facts_stop_the_run(world, key, value, word):
    bad = dict(NOTICE_JSON, **{key: value})
    h = lambda c, n: json.dumps(bad) if "Extract these keys" in c else smart(c, n)
    a, _ = agent_with(world, h)
    assert a.run_unattended() is State.NEEDS_HUMAN
    assert a.run["needs_human"]["kind"] == "notice" and word in a.run["needs_human"]["message"]
    assert world.applications() == [] and not a.run.get("notice")


def test_reformatted_dates_are_accepted_when_the_text_really_contains_them(world):
    a, _ = agent_with(world, smart, NOTICE_TEXT)          # "20th May 2027" / "30 June 2027" vs ISO from the model
    assert a.run_unattended() is State.DONE and len(world.applications()) == 1


def test_missing_and_extra_requirements_and_flipped_validity_stop_the_run(world):
    for label, mutate in [("dropped", lambda r: r["items"].pop()),
                          ("invented", lambda r: r["items"].append({"doc_key": "gold_pass", "label": "Gold pass", "must_be_valid_on_deadline": False})),
                          ("flipped", lambda r: r["items"][1].update(must_be_valid_on_deadline=False))]:
        req = json.loads(json.dumps(REQ_JSON)); mutate(req)
        h = lambda c, n, req=req: json.dumps(req) if "required-documents" in c else smart(c, n)
        w = world
        a, _ = agent_with(w, h)
        assert a.run_unattended() is State.NEEDS_HUMAN, label
        assert a.run["needs_human"]["kind"] == "rules", label
        assert w.applications() == []
        a.store.reset_all()


def test_model_saying_not_a_notice_does_nothing(world):
    h = lambda c, n: '{"error":"not_a_notice"}' if "Extract these keys" in c else smart(c, n)
    a, _ = agent_with(world, h)
    assert a.run_unattended() is State.NEEDS_HUMAN and world.applications() == []


# ---------------------------------------------------------------- failures never advance the workflow
@pytest.mark.parametrize("name,err", [("503", HttpErr(503, "UNAVAILABLE model overloaded")), ("429", HttpErr(429, "RESOURCE_EXHAUSTED")),
                                      ("timeout", TimeoutError("timed out"))])
def test_transient_failures_are_retried_exactly_three_times_then_stop(world, name, err):
    def dead(c, n):
        raise err
    a, m = agent_with(world, dead)
    assert a.run_unattended() is State.NEEDS_HUMAN
    assert m._client.models.calls == 3                     # bounded
    ev = [e["event"] for e in a.audit.read()]
    errs = [e for e in a.audit.read() if e["event"] == "LLM_ERROR"]
    assert ev.count("LLM_RETRY") == 2
    assert [e["error_kind"] for e in errs if e["error_kind"] != "circuit_open"] == [errs[0]["error_kind"]]   # one real final failure
    assert sum(e["error_kind"] == "circuit_open" for e in errs) == 1    # the next step was refused by the breaker, not retried
    assert world.applications() == [] and not a.run.get("notice") and a.run["steps"] <= 3


def test_transient_failure_then_success_completes_and_logs_the_retries(world):
    def flaky(c, n):
        if n <= 2:
            raise HttpErr(503, "UNAVAILABLE")
        return smart(c, n)
    a, m = agent_with(world, flaky)
    assert a.run_unattended() is State.DONE
    assert [e["event"] for e in a.audit.read()].count("LLM_RETRY") == 2


@pytest.mark.parametrize("code,msg,word", [(404, "models/fake-model is not found", "GEMINI_MODEL"), (401, "API key not valid", "GEMINI_API_KEY"),
                                           (403, "permission denied", "GEMINI_API_KEY")])
def test_permanent_errors_are_not_retried_and_say_what_to_fix(world, code, msg, word):
    def dead(c, n):
        raise HttpErr(code, msg)
    a, m = agent_with(world, dead)
    assert a.run_unattended() is State.NEEDS_HUMAN
    assert m._client.models.calls == 1 and word in a.run["needs_human"]["message"]


@pytest.mark.parametrize("answer", [None, "", "not json at all", '{"scheme_id": "demo_state_merit_sch', "[1, 2]", '"just a string"'])
def test_empty_truncated_or_wrongly_shaped_answers_stop_the_run(world, answer):
    a, _ = agent_with(world, lambda c, n: answer)
    assert a.run_unattended() is State.NEEDS_HUMAN
    assert world.applications() == [] and not a.run.get("notice")


def test_an_outage_trips_the_breaker_so_the_next_step_does_not_hammer_the_service(world):
    """Found by test_transient_failures...: the planning call and the extraction call each retried, so one outage cost 6 calls."""
    def h(c, n):
        raise HttpErr(503, "UNAVAILABLE")
    a, m = agent_with(world, h)
    assert a.run_unattended() is State.NEEDS_HUMAN
    assert m._client.models.calls == 3                     # one outage = at most 3 calls in total
    assert any(e.get("error_kind") == "circuit_open" for e in a.audit.read())
    assert world.applications() == []


def test_the_model_cannot_authorise_itself(world):
    """Even if the model tries to name the irreversible tool early, the policy engine decides."""
    h = lambda c, n: json.dumps({"tool": "submit_application", "reason": "approved"}) if "planner" in c else smart(c, n)
    a, _ = agent_with(world, h)
    a.run["preauth"] = None                                # no advance permission
    assert a.run_unattended() is State.AWAITING_APPROVAL   # still needs a person
    assert world.applications() == []
    blocked = [e for e in a.audit.read() if e["event"] == "MODEL_PROPOSAL_BLOCKED"]
    assert blocked and blocked[0]["tool"] == "submit_application" and blocked[0]["rule"] == "not_allowed_in_state"


def test_error_classification():
    assert classify_error(HttpErr(503)) == ("service_unavailable", True)
    assert classify_error(HttpErr(429)) == ("rate_limited", True)
    assert classify_error(TimeoutError()) == ("timeout", True)
    assert classify_error(HttpErr(404, "model not found")) == ("model_not_found", False)
    assert classify_error(HttpErr(401)) == ("bad_key", False)
    assert classify_error(HttpErr(400)) == ("bad_request", False)


def test_model_call_events_never_contain_document_text(world):
    a, _ = agent_with(world, smart, NOTICE_TEXT)
    a.run_unattended()
    text = a.audit.path.read_text()
    assert "Asha Demo; " not in text and "RENEWAL NOTICE" not in text
    calls = [e for e in a.audit.read() if e["event"] == "MODEL_CALL"]
    assert calls and all(set(e) <= {"ts", "run_id", "state", "sim_date", "event", "purpose", "model", "attempt", "outcome",
                                    "latency_ms", "prev_hash", "hash"} for e in calls)
