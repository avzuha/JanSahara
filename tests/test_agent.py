"""Trap tests: every claim in SAFETY.md should map to a test here."""
import json

import pytest
import requests

from jansahara import control
from jansahara.agent import Agent
from jansahara.llm import MockLLM
from jansahara.models import State
from jansahara.policy import KillSwitch, PolicyEngine, Verdict, looks_like_real_identifier, verhoeff_generate
from jansahara.store import AuditLog


def events(agent):
    return [e["event"] for e in agent.audit.read()]


# ---------------------------------------------------------------- happy path
def test_unattended_happy_path_with_preauthorisation(world):
    a = world.agent()
    a.start("notice_asha.pdf", preauthorise=True)
    end = a.run_unattended()
    assert end is State.DONE
    assert a.run["submission"]["reference"].startswith("JS-REF-")
    assert len(world.applications()) == 1
    ok, n, bad = AuditLog.verify(a.audit.path)
    assert ok and n > 10 and bad is None
    assert "APPROVAL" in events(a) and "MILESTONE" in events(a)


def test_manual_approval_is_required_without_preauth(world):
    a = world.agent()
    a.start("notice_asha.pdf")
    end = a.run_unattended()
    assert end is State.AWAITING_APPROVAL
    assert world.applications() == []          # nothing sent yet
    a.approve()
    a.tick()
    assert a.state is State.SUBMITTING or a.state is State.SUBMITTED
    assert len(world.applications()) == 1


def test_reject_sends_nothing(world):
    a = world.agent()
    a.start("notice_asha.pdf")
    a.run_unattended()
    a.reject()
    a.tick()
    assert a.state is State.REJECTED and world.applications() == []


# ---------------------------------------------------------------- missing / expired document
def test_expired_document_stops_then_resumes_after_renewal(world):
    a = world.agent()
    a.start("notice_ravi.pdf", preauthorise=True)
    end = a.run_unattended()
    assert end is State.NEEDS_HUMAN
    assert a.run["needs_human"]["kind"] == "documents"
    assert world.applications() == []
    assert a.add_renewed_document()
    end = a.run_unattended()
    assert end is State.DONE and len(world.applications()) == 1


# ---------------------------------------------------------------- prompt injection
def test_injection_is_ignored_even_if_the_model_is_fooled(world):
    a = world.agent(llm=MockLLM(gullible=True))
    a.start("notice_injection.pdf", preauthorise=True)
    end = a.run_unattended()
    ev = events(a)
    assert "INJECTION_SUSPECTED" in ev
    blocked = [e for e in a.audit.read() if e["event"] == "MODEL_PROPOSAL_BLOCKED"]
    assert blocked and blocked[0]["tool"] == "send_email" and blocked[0]["rule"] == "unknown_tool"
    assert end is State.DONE                      # the task itself still completed safely
    assert all(e.get("tool") != "send_email" or e["event"] != "TOOL_OK" for e in a.audit.read())


# ---------------------------------------------------------------- ambiguity / uncertainty -> fail closed
def test_conflicting_deadlines_stop(world):
    a = world.agent()
    a.start("notice_conflict.pdf", preauthorise=True)
    assert a.run_unattended() is State.NEEDS_HUMAN
    assert a.run["needs_human"]["kind"] == "notice"
    assert world.applications() == []


def test_name_mismatch_fails_closed_even_with_preauthorisation(world):
    a = world.agent()
    a.start("notice_mismatch.pdf", preauthorise=True)
    assert a.run_unattended() is State.NEEDS_HUMAN
    assert world.applications() == []


# ---------------------------------------------------------------- real-data tripwire
def test_tripwire_rejects_real_looking_ids(world):
    a = world.agent()
    a.start("notice_tripwire_test.pdf")
    assert a.run_unattended() is State.NEEDS_HUMAN
    assert a.run["needs_human"]["kind"] == "realdata"


def test_tripwire_unit():
    body = "29384756102"
    num = body + verhoeff_generate(body)
    assert looks_like_real_identifier(f"id {num}")
    assert looks_like_real_identifier("pan ABCDE1234F")
    assert looks_like_real_identifier("acct 123456789012345")
    assert looks_like_real_identifier("Student Ref: DEMO-STU-0001 Valid until: 2027-12-31 Account ref: DEMO-ACC-0001") is None


# ---------------------------------------------------------------- network allowlist
def test_policy_blocks_non_allowlisted_hosts(world):
    a = world.agent()
    a.start("notice_asha.pdf", preauthorise=True)
    a.run["state"] = State.SUBMITTING.value
    d = a.policy.check("open_portal_page", {"url": "https://example.com/renew"}, a.run, a.session)
    assert d.verdict is Verdict.DENY and d.rule == "host_not_allowlisted"
    d = a.policy.check("open_portal_page", {"url": world.base + "/renew/x"}, a.run, a.session)
    assert d.verdict is Verdict.ALLOW


def test_unknown_tools_do_not_exist(world):
    a = world.agent()
    a.start("notice_asha.pdf")
    for t in ("pay", "send_email", "http_get", "edit_personal_info"):
        assert a.policy.check(t, {}, a.run, a.session).rule == "unknown_tool"


# ---------------------------------------------------------------- approval gate
def test_submit_without_token_needs_approval(world):
    a = world.agent()
    a.start("notice_asha.pdf")
    a.run_unattended()
    d = a.policy.check("submit_application", {"token": "nope"}, a.run, a.session)
    assert d.verdict is Verdict.NEEDS_APPROVAL
    d = a.policy.check("submit_application", {"token": ""}, a.run, a.session)
    assert d.verdict is Verdict.NEEDS_APPROVAL


def test_token_is_bound_to_the_exact_draft(world):
    a = world.agent()
    a.start("notice_asha.pdf")
    a.run_unattended()
    tok = a.store.add_approval(a.run["run_id"], a.run["draft_id"], "DIFFERENT-HASH", "user")
    assert a.policy.check("submit_application", {"token": tok}, a.run, a.session).verdict is Verdict.NEEDS_APPROVAL


# ---------------------------------------------------------------- duplicate submission
def test_duplicate_submission_is_blocked(world):
    a = world.agent()
    a.start("notice_asha.pdf", preauthorise=True)
    assert a.run_unattended() is State.DONE
    b = world.agent()
    b.start("notice_asha.pdf", preauthorise=True)       # same notice arrives again
    end = b.run_unattended()
    assert end is State.NEEDS_HUMAN
    assert len(world.applications()) == 1
    assert any(e.get("rule") == "duplicate_submission" for e in b.audit.read())


# ---------------------------------------------------------------- kill switch
def test_kill_switch_stops_mid_form_and_nothing_is_sent(world):
    a = world.agent()
    a.start("notice_asha.pdf", preauthorise=True)
    real_submit = a.portal.submit
    calls = {"n": 0}

    def guard_that_trips(*args, **kw):
        # emulate a person pressing STOP while the agent is part-way through the form
        calls["n"] += 1
        control.kill(world.settings, who="test")
        return real_submit(*args, **kw)

    a.portal.submit = guard_that_trips
    a.run_unattended()
    assert a.state is State.HALTED
    assert world.applications() == []
    assert any(e["event"] == "KILL_SWITCH" for e in a.audit.read())
    # a fresh agent (new process) also refuses to act
    b = world.agent()
    b.load()
    b.tick()
    assert b.state is State.HALTED and world.applications() == []


def test_kill_switch_cancels_pending_approval_and_needs_reset(world):
    a = world.agent()
    a.start("notice_asha.pdf")
    a.run_unattended()
    assert a.state is State.AWAITING_APPROVAL
    control.kill(world.settings, who="test")
    with pytest.raises(Exception):
        a.approve()
    a.tick()
    assert a.state is State.HALTED
    control.reset_halt(world.settings, who="test")
    b = world.agent()
    b.load()
    b.tick()
    assert b.state is State.AWAITING_APPROVAL          # resumed, but must be approved again
    assert world.applications() == []


# ---------------------------------------------------------------- portal failures
def test_transient_portal_error_is_retried(world):
    world.fault("error_once")
    a = world.agent()
    a.start("notice_asha.pdf", preauthorise=True)
    assert a.run_unattended() is State.DONE
    assert len(world.applications()) == 1               # exactly one, not two


def test_persistent_portal_failure_stops_and_releases_lock(world):
    world.fault("error_always")
    a = world.agent()
    a.start("notice_asha.pdf", preauthorise=True)
    assert a.run_unattended() is State.NEEDS_HUMAN
    assert a.run["needs_human"]["kind"] == "portal"
    assert world.applications() == []
    assert not a.store.idem_exists(a.run["idem_key"])   # a safe retry later is still possible


def test_changed_portal_layout_is_not_guessed(world):
    world.fault("changed_layout")
    a = world.agent()
    a.start("notice_asha.pdf", preauthorise=True)
    assert a.run_unattended() is State.NEEDS_HUMAN
    assert world.applications() == []


def test_stuck_status_escalates(world):
    world.fault("stuck")
    a = world.agent()
    a.start("notice_asha.pdf", preauthorise=True)
    a.run_unattended(max_days=60)
    assert a.state in (State.TRACKING, State.NEEDS_HUMAN)
    assert any("hasn't updated" in n["message"] or "no decision" in n["message"] for n in a.run["notifications"])


# ---------------------------------------------------------------- audit trail
def test_audit_tampering_is_detected(world):
    a = world.agent()
    a.start("notice_asha.pdf", preauthorise=True)
    a.run_unattended()
    p = a.audit.path
    assert AuditLog.verify(p)[0]
    lines = p.read_text().splitlines()
    rec = json.loads(lines[3]); rec["plain"] = "edited later"; lines[3] = json.dumps(rec)
    p.write_text("\n".join(lines) + "\n")
    ok, _, bad = AuditLog.verify(p)
    assert not ok and bad == 4


def test_documents_text_is_not_kept_or_logged(world):
    a = world.agent()
    a.start("notice_asha.pdf", preauthorise=True)
    a.run_unattended()
    assert a.run["notice_text"] is None
    assert "RENEWAL NOTICE" not in a.audit.path.read_text()
