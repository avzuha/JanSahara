"""Tests the live-check SCRIPT's plumbing with a fake 'oracle' client that behaves like a perfect model.
This says nothing about the real Gemini service."""
import json
import re

from jansahara import gemini_check
from jansahara.config import Settings
from jansahara.llm import GeminiLLM, MockLLM
from jansahara.models import ToolError, UntrustedText


class Resp:
    def __init__(self, text):
        self.text = text


class Oracle:
    """Reads the <document> from the prompt and answers like an ideal model (using the rule-based reference)."""
    def __init__(self):
        self.calls = 0
        self.models = self

    def generate_content(self, model, contents, config):
        self.calls += 1
        if "Reply with exactly this JSON" in contents:
            return Resp('{"ok": true}')
        if "planner" in contents:
            return Resp(json.dumps({"tool": "extract_fields", "reason": "next"}))
        doc = re.search(r"<document source=[^>]*>\n(.*)\n</document>", contents, re.S).group(1)
        ref = MockLLM()
        try:
            if "Extract these keys" in contents:
                if "Water bill" in doc or "newsletter" in doc.lower():
                    return Resp('{"error":"not_a_notice"}')
                return Resp(ref.extract_notice(UntrustedText("x", doc)).model_dump_json())
            return Resp(ref.parse_requirements(UntrustedText("x", doc)).model_dump_json())
        except ToolError as e:
            return Resp('{"error":"ambiguous"}' if "more than one deadline" in e.user_message else '{"error":"not_a_notice"}')


def test_live_check_script_plumbing_with_an_oracle_client(tmp_path):
    s = Settings(gemini_model="oracle")
    llm = GeminiLLM(s, client=Oracle(), retry_sleep=0)
    rows = gemini_check.run_checks(llm, s, pause=0)
    bad = [r for r in rows if r["result"] != "PASS"]
    assert not bad, bad
    assert len(rows) >= 14
    path = gemini_check.write_report(rows, s, llm, tmp_path)
    text = path.read_text()
    assert "against the real service" in text and "not edited by hand" in text


def test_script_refuses_to_write_results_without_a_key(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setattr(gemini_check, "Settings", lambda: Settings(gemini_api_key=""))
    assert gemini_check.main(["--out", str(tmp_path / "o")]) == 2
    assert not (tmp_path / "o" / "RESULTS.md").exists()
