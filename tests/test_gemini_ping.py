"""The one-call Gemini check and the specific messages for timeout / rate limit / overload (fake clients only)."""
import json

import pytest

from jansahara import gemini_ping
from jansahara.config import Settings
from jansahara.llm import GeminiLLM
from jansahara.models import ToolError, UntrustedText
from test_gemini_adapter import Client, NOTICE_JSON


class Resp:
    def __init__(self, text):
        self.text = text


class Fake:
    def __init__(self, out=None, err=None):
        self.models, self._out, self._err = self, out, err

    def generate_content(self, model, contents, config):
        if self._err:
            raise self._err
        return Resp(self._out)


class HttpErr(Exception):
    def __init__(self, code, msg=""):
        super().__init__(msg or f"{code}")
        self.code = code


def test_ping_ok(capsys):
    assert gemini_ping.main([], client=Fake('{"ok": true}')) == 0
    out = capsys.readouterr().out
    assert "OK in" in out and "check_gemini.py" in out


def test_ping_empty_answer_is_called_out(capsys):
    assert gemini_ping.main([], client=Fake("")) == 1
    assert "EMPTY" in capsys.readouterr().out


@pytest.mark.parametrize("err,kind,word", [(TimeoutError("timed out"), "timeout", "GEMINI_TIMEOUT_SECONDS"),
                                           (HttpErr(429, "RESOURCE_EXHAUSTED"), "rate_limited", "quota"),
                                           (HttpErr(503, "UNAVAILABLE"), "service_unavailable", "overloaded"),
                                           (HttpErr(404, "model not found"), "model_not_found", "list_gemini_models")])
def test_ping_says_which_problem_it_is(err, kind, word, capsys):
    assert gemini_ping.main([], client=Fake(err=err)) == 1
    out = capsys.readouterr().out
    assert f"[{kind}]" in out and word in out


def test_ping_never_prints_the_api_key(monkeypatch, capsys):
    monkeypatch.setenv("GEMINI_API_KEY", "SUPERSECRETKEY123")
    assert gemini_ping.main([], client=Fake(err=RuntimeError("bad url ...?key=SUPERSECRETKEY123"))) == 1
    out = capsys.readouterr().out
    assert "SUPERSECRETKEY123" not in out and "[key hidden]" in out


@pytest.mark.parametrize("err,word", [(TimeoutError("timed out"), "did not answer within"), (HttpErr(429, "RESOURCE_EXHAUSTED"), "rate or quota"),
                                      (HttpErr(503, "UNAVAILABLE"), "overloaded")])
def test_the_agent_reports_the_specific_reason_not_a_vague_one(err, word):
    def dead(c, n):
        raise err
    m = GeminiLLM(Settings(gemini_model="fake"), client=Client(dead), retry_sleep=0)
    with pytest.raises(ToolError) as e:
        m.extract_notice(UntrustedText("x", "doc"))
    assert word in e.value.user_message and "nothing was changed" in e.value.user_message
    assert m._client.models.calls == 3
    with pytest.raises(ToolError) as e2:                       # the breaker repeats the SAME reason, not a vaguer one
        m.extract_notice(UntrustedText("x", "doc"))
    assert word in e2.value.user_message and m._client.models.calls == 3


def test_timeout_is_configurable_and_used(monkeypatch):
    monkeypatch.setenv("GEMINI_TIMEOUT_SECONDS", "120")
    assert Settings().gemini_timeout == 120.0
    m = GeminiLLM(Settings(gemini_model="fake"), client=Client(lambda c, n: json.dumps(NOTICE_JSON)), retry_sleep=0)
    assert m._timeout_s == 120.0
