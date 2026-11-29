"""Kill-switch evidence. These tests press STOP while the agent is genuinely mid-run (a slow practice portal gives a
real window), then check what was and was not sent.

Precision: a STOP prevents every action that has not yet started. A request ALREADY sent to the portal cannot be
recalled, and the tests assert that honestly (test_stop_after_the_form_is_sent...).
"""
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from jansahara import control
from jansahara.models import State
from jansahara.store import AuditLog

ROOT = Path(__file__).resolve().parents[1]


def events(agent):
    return [e["event"] for e in agent.audit.read()]


def wait_for(cond, timeout=20):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if cond():
            return True
        time.sleep(0.02)
    return False


def start_in_thread(agent):
    t = threading.Thread(target=agent.run_unattended, daemon=True)
    t.start()
    return t


def test_stop_before_the_form_is_sent_sends_nothing(world):
    world.fault("slow_form")                         # the form page takes ~1.2 s to load: STOP lands during it
    a = world.agent()
    a.start("notice_asha.pdf", preauthorise=True)
    t = start_in_thread(a)
    assert wait_for(lambda: any(e["event"] == "TOOL_START" and e.get("tool") == "open_portal_page" for e in a.audit.read()))
    time.sleep(0.2)
    control.kill(world.settings, who="test")
    t.join(30)
    assert a.state is State.HALTED
    assert world.applications() == []
    ev = events(a)
    assert "POINT_OF_NO_RETURN" not in ev and "KILL_SWITCH" in ev
    assert not a.store.idem_exists(a.run["idem_key"])
    assert AuditLog.verify(a.audit.path)[0]


def test_stop_after_the_form_is_sent_cannot_recall_it_but_nothing_further_happens(world):
    world.fault("slow")                              # the POST takes ~1.2 s: STOP lands while it is in flight
    a = world.agent()
    a.start("notice_asha.pdf", preauthorise=True)
    t = start_in_thread(a)
    assert wait_for(lambda: "POINT_OF_NO_RETURN" in events(a))
    control.kill(world.settings, who="test")
    t.join(30)
    # honest limit: the request was already on its way, so the portal received it
    assert len(world.applications()) == 1
    ev = a.audit.read()
    names = [e["event"] for e in ev]
    k = names.index("KILL_SWITCH")
    assert names.index("POINT_OF_NO_RETURN") < k
    # the trace tells the truth about the in-flight request: the reference was recorded
    ok = [e for e in ev if e["event"] == "TOOL_OK" and e.get("tool") == "submit_application"]
    assert ok and ok[0]["result"]["reference"].startswith("JS-REF-")
    # ...and after STOP, no new tool call started
    assert not any(e["event"] == "TOOL_START" for e in ev[k:])
    assert a.state is State.HALTED
    summary = [e for e in ev if e["event"] == "RUN_SUMMARY"][-1]["summary"]
    assert summary["final_state"] == "halted"
    assert AuditLog.verify(a.audit.path)[0]          # the kill event and the agent's own writes did not fork the chain


def test_no_automatic_resumption_and_explicit_reset_required(world):
    world.fault("slow_form")
    a = world.agent()
    a.start("notice_asha.pdf", preauthorise=True)
    t = start_in_thread(a)
    assert wait_for(lambda: any(e["event"] == "TOOL_START" and e.get("tool") == "open_portal_page" for e in a.audit.read()))
    control.kill(world.settings, who="test")
    t.join(30)
    for _ in range(3):                               # brand-new agents (e.g. a restart) stay stopped
        b = world.agent()
        b.load()
        b.run_unattended(max_days=5)
        assert b.state is State.HALTED
    assert world.applications() == []


def test_advance_permission_is_revoked_and_fresh_approval_required_after_reset(world):
    world.fault("slow_form")
    a = world.agent()
    a.start("notice_asha.pdf", preauthorise=True)
    t = start_in_thread(a)
    assert wait_for(lambda: any(e["event"] == "TOOL_START" and e.get("tool") == "open_portal_page" for e in a.audit.read()))
    first_token = a.run["approval"]["token"]
    control.kill(world.settings, who="test")
    t.join(30)
    assert "ADVANCE_PERMISSION_REVOKED" in events(a)
    assert not a.store.approval_valid(first_token, a.run["draft_id"], a.run["draft_hash"])   # old approval is dead
    world.fault("none")
    control.reset_halt(world.settings, who="test")
    b = world.agent()
    b.load()
    b.run_unattended(max_days=5)
    assert b.state is State.AWAITING_APPROVAL        # it does NOT carry on by itself
    assert world.applications() == []
    b.approve("test-person")                         # a person must approve again
    b.tick()
    assert len(world.applications()) == 1
    assert b.run["approval"]["token"] != first_token


def test_resuming_after_an_in_flight_submit_does_not_submit_twice(world):
    world.fault("slow")
    a = world.agent()
    a.start("notice_asha.pdf", preauthorise=True)
    t = start_in_thread(a)
    assert wait_for(lambda: "POINT_OF_NO_RETURN" in events(a))
    control.kill(world.settings, who="test")
    t.join(30)
    control.reset_halt(world.settings, who="test")
    b = world.agent()
    b.load()
    assert b.run_unattended() is State.DONE          # only tracks the existing application
    assert len(world.applications()) == 1


def test_stop_from_another_process_halts_a_running_worker(world):
    """What the dashboard does: the agent runs in a worker process; STOP is pressed from a different process."""
    world.fault("slow")
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "JANSAHARA_DB": str(world.settings.db_path),
           "JANSAHARA_DATA_DIR": str(world.settings.data_dir), "JANSAHARA_TRACES_DIR": str(world.settings.traces_dir),
           "PORTAL_PORT": str(world.port), "JANSAHARA_BROWSER": "http", "JANSAHARA_LLM": "mock"}
    p = subprocess.Popen([sys.executable, "-m", "jansahara.runner", "--notice", "notice_asha.pdf", "--preauth"],
                         env=env, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    def sent():
        traces = list(world.settings.traces_dir.glob("*.jsonl"))
        return traces and any(e["event"] == "POINT_OF_NO_RETURN" for e in AuditLog(traces[0]).read())
    assert wait_for(sent, 30)
    control.kill(world.settings, who="dashboard")
    out, _ = p.communicate(timeout=60)
    assert "final state: halted" in out, out
    a = world.agent()
    a.load()
    assert a.state is State.HALTED
    assert AuditLog.verify(a.audit.path)[0]


def test_audit_log_survives_concurrent_writers(tmp_path):
    log = AuditLog(tmp_path / "t.jsonl")
    def spam(n):
        for i in range(25):
            log.append(event="X", writer=n, i=i)
    ts = [threading.Thread(target=spam, args=(n,)) for n in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    ok, n, bad = AuditLog.verify(log.path)
    assert ok and n == 100


def test_stop_before_the_approval_stage_then_reset_does_not_submit_by_itself(world):
    """Regression. In the first version, an advance permission survived STOP + reset when STOP landed BEFORE the
    approval stage: after the reset the agent submitted with no person approving anything (state done, 1 sent)."""
    a = world.agent()
    a.start("notice_asha.pdf", preauthorise=True)
    a.tick()                                          # notice read, rules found, now waiting for the deadline window
    control.kill(world.settings, who="test")
    a.tick()
    assert a.state is State.HALTED
    control.reset_halt(world.settings, who="test")
    b = world.agent()
    b.load()
    b.run_unattended()
    assert b.state is State.AWAITING_APPROVAL         # a person must approve; the old advance permission is gone
    assert world.applications() == []
    assert "ADVANCE_PERMISSION_REVOKED" in [e["event"] for e in b.audit.read()]
