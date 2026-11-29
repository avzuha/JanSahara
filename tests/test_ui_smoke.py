"""The dashboard renders every important state without errors and shows the right things.
(Streamlit's test harness: it checks content and absence of exceptions, not visual design.)"""
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from jansahara import control
from jansahara.llm import MockLLM

UI = str(Path(__file__).resolve().parents[1] / "ui" / "app.py")


@pytest.fixture
def ui_env(world, monkeypatch):
    s = world.settings
    monkeypatch.setenv("JANSAHARA_DB", str(s.db_path))
    monkeypatch.setenv("JANSAHARA_DATA_DIR", str(s.data_dir))
    monkeypatch.setenv("JANSAHARA_TRACES_DIR", str(s.traces_dir))
    monkeypatch.setenv("PORTAL_PORT", str(world.port))
    monkeypatch.setenv("JANSAHARA_BROWSER", "http")
    return world


def page(timeout=60):
    at = AppTest.from_file(UI, default_timeout=timeout).run()
    assert not at.exception, [e.value for e in at.exception]
    text = " ".join(m.value for m in at.markdown) + " " + " ".join(w.value for w in at.warning) + " " + " ".join(e.value for e in at.error)
    return at, text


def test_welcome_state_explains_the_product_and_keeps_the_practice_warning(ui_env):
    at, text = page()
    assert "Practice mode" in text and "not a real government portal" in text
    assert "Autonomous renewal" in text and "Malicious notice" in text and "STOP during submission" in text
    assert [b.label for b in at.sidebar.button][:1] == ["STOP EVERYTHING"]


def test_finished_autonomous_run(ui_env):
    a = ui_env.agent(); a.start("notice_asha.pdf", preauthorise=True); a.run_unattended()
    at, text = page()
    assert "Renewal approved on the practice portal" in text and "JS-REF-" in text
    assert "autonomous" in text.lower() and "Result of this run" in text
    assert any("Permission" == m.label for m in at.metric)


def test_needs_a_person_shows_the_reason_and_the_fix(ui_env):
    a = ui_env.agent(); a.start("notice_ravi.pdf", preauthorise=True); a.run_unattended()
    at, text = page()
    assert "A person is needed" in text and "renewed one is needed" in text
    assert any("Expired" in str(df.value.values) for df in at.dataframe)      # the document table (a dataframe, not markdown)
    assert any("pretend up-to-date documents" in b.label for b in at.main.button)


def test_waiting_for_approval_shows_the_form_sources_and_buttons(ui_env):
    a = ui_env.agent(); a.start("notice_asha.pdf"); a.run_unattended()
    at, text = page()
    assert "Waiting for your approval" in text and "Nothing is sent until you approve" in text
    labels = [b.label for b in at.main.button]
    assert "Approve and submit" in labels and "Don't submit" in labels
    assert len(at.table) >= 2


def test_blocked_attack_is_visible_in_safety_activity(ui_env):
    a = ui_env.agent(llm=MockLLM(gullible=True)); a.start("notice_injection.pdf", preauthorise=True); a.run_unattended()
    at, text = page()
    assert "Blocked" in text and "send_email" in text or "not allowed to do here" in text
    assert "Warning" in text or "warnings" in text


def test_stopped_state(ui_env):
    a = ui_env.agent(); a.start("notice_asha.pdf", preauthorise=True)
    control.kill(ui_env.settings, who="test")
    a.tick()
    at, text = page()
    assert "STOPPED" in text and any(b.label == "Reset the stop" for b in at.sidebar.button)
    assert not any(b.label == "1. Autonomous renewal" and not b.disabled for b in at.sidebar.button)   # cannot start while stopped
