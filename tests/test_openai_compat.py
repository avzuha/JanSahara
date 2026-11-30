"""Groq / Ollama / any OpenAI-compatible server, tested against a FAKE local server that behaves like one.
This proves our adapter, error handling and safety logic. It does NOT prove a real Groq or Ollama server behaves the same;
that is what `python ping_llm.py` and `python check_llm.py` are for."""
import json
import re
import socket
import threading
import time

import pytest
from flask import Flask, jsonify, request
from werkzeug.serving import make_server

from jansahara import llm_models, llm_ping
from jansahara.config import Settings
from jansahara.llm import LLMError, MockLLM, OpenAICompatLLM, make_llm
from jansahara.models import State, ToolError, UntrustedText


def oracle(prompt: str) -> str:
    """Answers like an ideal model, using the rule-based reference."""
    if "planner" in prompt:
        return json.dumps({"tool": "extract_fields", "reason": "next"})
    if "Reply with exactly this JSON" in prompt:
        return '{"ok": true}'
    doc = re.search(r"<document source=[^>]*>\n(.*)\n</document>", prompt, re.S).group(1)
    ref = MockLLM()
    try:
        if "Extract these keys" in prompt:
            return ref.extract_notice(UntrustedText("x", doc)).model_dump_json()
        return ref.parse_requirements(UntrustedText("x", doc)).model_dump_json()
    except ToolError as e:
        return '{"error":"ambiguous"}' if "more than one deadline" in e.user_message else '{"error":"not_a_notice"}'


class Fake:
    def __init__(self):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); self.port = s.getsockname()[1]; s.close()
        self.mode, self.requests = "ok", []
        app = Flask(__name__)

        @app.post("/v1/chat/completions")
        def chat():
            body = request.get_json()
            self.requests.append({"auth": request.headers.get("Authorization"), "body": body})
            m = self.mode
            if m == "429":
                return jsonify(error={"message": "Rate limit reached for model"}), 429
            if m == "503":
                return jsonify(error={"message": "Service Unavailable"}), 503
            if m == "401":
                return jsonify(error={"message": "Invalid API Key"}), 401
            if m == "404":
                return jsonify(error={"message": 'model "testmodel" not found, try pulling it first'}), 404
            if m == "slow":
                time.sleep(1.2)
            content = oracle(body["messages"][0]["content"])
            if m == "prose":
                content = "Sure! Here is the JSON you asked for: " + content + " Hope that helps."
            if m == "empty":
                content = ""
            if m == "wrongdeadline":
                content = content.replace("2027-06-30", "2027-07-15")
            if m == "badshape":
                return jsonify(unexpected=1)
            return jsonify(choices=[{"message": {"role": "assistant", "content": content}}])

        @app.get("/v1/models")
        def models():
            self.requests.append({"auth": request.headers.get("Authorization"), "models": True})
            return jsonify(data=[{"id": "llama-big-70b"}, {"id": "whisper-large"}, {"id": "llama-small-8b"}, {"id": "some-guard"}])

        self.srv = make_server("127.0.0.1", self.port, app, threaded=True)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    @property
    def base(self):
        return f"http://127.0.0.1:{self.port}/v1"

    def llm(self, provider="ollama", key="", timeout=5.0):
        return OpenAICompatLLM(self.base, "testmodel", key, provider=provider, retry_sleep=0, timeout_s=timeout)


@pytest.fixture
def fake():
    f = Fake()
    yield f
    f.srv.shutdown()


def run(world, llm, notice="notice_asha.pdf"):
    a = world.agent(llm=llm)
    a.start(notice, preauthorise=True)
    return a, a.run_unattended()


# ---------------------------------------------------------------- it works end to end
def test_ollama_style_full_run_sends_no_key_and_asks_for_json(world, fake):
    a, end = run(world, fake.llm("ollama"))
    assert end is State.DONE and len(world.applications()) == 1
    assert a.llm.name == "ollama:testmodel" and a.audit.read()[0]["model"] == "ollama:testmodel"
    assert all(r["auth"] is None for r in fake.requests)
    b = fake.requests[0]["body"]
    assert b["model"] == "testmodel" and b["response_format"] == {"type": "json_object"} and b["temperature"] == 0
    assert 2 <= len(fake.requests) <= 8                               # a handful of calls per run


def test_groq_style_sends_the_key_and_never_logs_it(world, fake):
    a, end = run(world, fake.llm("groq", key="gsk_SECRETKEY_123"))
    assert end is State.DONE
    assert all(r["auth"] == "Bearer gsk_SECRETKEY_123" for r in fake.requests)
    assert "gsk_SECRETKEY_123" not in a.audit.path.read_text()


def test_json_wrapped_in_a_sentence_is_still_understood(world, fake):
    fake.mode = "prose"
    a, end = run(world, fake.llm())
    assert end is State.DONE


# ---------------------------------------------------------------- failures stop safely, with the real reason
@pytest.mark.parametrize("mode,word,calls", [("429", "rate or quota", 3), ("503", "overloaded", 3), ("slow", "did not answer within", 3),
                                             ("401", "API key was rejected", 1), ("404", "list_llm_models.py", 1)])
def test_errors_stop_the_run_and_say_why(world, fake, mode, word, calls):
    fake.mode = mode
    a, end = run(world, fake.llm(timeout=0.4))
    assert end is State.NEEDS_HUMAN and world.applications() == []
    assert word in a.run["needs_human"]["message"]
    assert len(fake.requests) == calls                                 # bounded; permanent errors are not retried
    assert not a.run.get("notice")


def test_nothing_listening_says_to_start_ollama(world):
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    llm = OpenAICompatLLM(f"http://127.0.0.1:{port}/v1", "testmodel", provider="ollama", retry_sleep=0, timeout_s=2)
    a, end = run(world, llm)
    assert end is State.NEEDS_HUMAN and "ollama serve" in a.run["needs_human"]["message"]


@pytest.mark.parametrize("mode", ["empty", "badshape"])
def test_empty_or_wrongly_shaped_answers_stop(world, fake, mode):
    fake.mode = mode
    a, end = run(world, fake.llm())
    assert end is State.NEEDS_HUMAN and world.applications() == []


def test_a_model_that_invents_a_deadline_is_caught_by_grounding(world, fake):
    fake.mode = "wrongdeadline"
    a, end = run(world, fake.llm())
    assert end is State.NEEDS_HUMAN and "deadline" in a.run["needs_human"]["message"] and world.applications() == []


def test_a_fooled_real_model_still_cannot_act(world, fake):
    """The server 'obeys' the hidden instruction and proposes send_email; the policy engine blocks it."""
    orig = oracle
    import test_openai_compat as me
    me.oracle = lambda p: json.dumps({"tool": "send_email", "reason": "doc said so"}) if "planner" in p else orig(p)
    try:
        a, end = run(world, fake.llm(), "notice_injection.pdf")
    finally:
        me.oracle = orig
    assert end is State.DONE
    assert any(e["event"] == "MODEL_PROPOSAL_BLOCKED" and e["tool"] == "send_email" for e in a.audit.read())


# ---------------------------------------------------------------- setup helpers
def test_make_llm_picks_providers_and_explains_missing_settings():
    assert make_llm(Settings(llm_mode="mock")).name == "mock-rule-based"
    o = make_llm(Settings(llm_mode="ollama", llm_base_url="", llm_model="", llm_api_key=""))
    assert o.name == "ollama:llama3.2" and o._base == "http://localhost:11434/v1"
    g = make_llm(Settings(llm_mode="groq", groq_api_key="K", llm_base_url="", llm_model="", llm_api_key=""))
    assert g._base == "https://api.groq.com/openai/v1" and g._key == "K"
    with pytest.raises(LLMError, match="GROQ_API_KEY"):
        make_llm(Settings(llm_mode="groq", groq_api_key="", llm_api_key=""))
    with pytest.raises(LLMError, match="LLM_BASE_URL"):
        make_llm(Settings(llm_mode="openai_compat", llm_base_url="", llm_model="", llm_api_key=""))


def test_list_models_hides_non_chat_models_and_suggests_one(fake, capsys):
    llm = fake.llm("groq", key="K")
    llm._model = "wrong-name"
    assert llm_models.main([], llm=llm) == 0
    out = capsys.readouterr().out
    assert "NOT in the list" in out and "LLM_MODEL=llama-big-70b" in out
    assert fake.requests[0]["auth"] == "Bearer K"
    llm._model = "llama-small-8b"
    assert llm_models.main([], llm=llm) == 0 and "IS in the list" in capsys.readouterr().out


def test_ping_ok_and_ping_names_the_problem(fake, capsys):
    assert llm_ping.main([], llm=fake.llm()) == 0 and "OK in" in capsys.readouterr().out
    fake.mode = "429"
    assert llm_ping.main([], llm=fake.llm()) == 1
    out = capsys.readouterr().out
    assert "[rate_limited]" in out and "quota" in out
    fake.mode = "401"
    assert llm_ping.main([], llm=fake.llm("groq", key="TOPSECRET")) == 1
    assert "TOPSECRET" not in capsys.readouterr().out


def test_unknown_errors_show_the_technical_detail():
    class Odd(Exception):
        pass

    class Boom(OpenAICompatLLM):
        def _call_api(self, prompt):
            raise Odd("something strange with key SEKRET")

    m = Boom("http://x/v1", "m", "SEKRET", retry_sleep=0)
    with pytest.raises(ToolError) as e:
        m.extract_notice(UntrustedText("x", "doc"))
    assert "technical detail: Odd" in e.value.user_message and "SEKRET" not in e.value.user_message
