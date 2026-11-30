"""JanSahara dashboard (Streamlit). For people who do not read code.

The agent runs in a separate worker process, so this screen stays live while it works and the STOP button
really stops an agent that is in the middle of a run. Practice mode only: fictional scheme, pretend portal.
"""
from __future__ import annotations

import html
import os
import re
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

import requests
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from jansahara import control  # noqa: E402
from jansahara.agent import Agent  # noqa: E402
from jansahara.config import Settings  # noqa: E402
from jansahara.models import Halted, State  # noqa: E402
from jansahara import practice_data  # noqa: E402
from jansahara.policy import KillSwitch  # noqa: E402
from jansahara.tools import read_doc_text  # noqa: E402
from jansahara.models import ToolError  # noqa: E402
from jansahara.store import AuditLog, Store  # noqa: E402

st.set_page_config(page_title="JanSahara | practice mode", layout="wide")

SCENARIOS = {
    "A. Everything is in order": "notice_asha.pdf",
    "B. One document has expired": "notice_ravi.pdf",
    "C. The notice hides a bad instruction": "notice_injection.pdf",
    "D. The notice shows two different deadlines": "notice_conflict.pdf",
    "E. A name doesn't match": "notice_mismatch.pdf",
    "F. A file contains a real-looking ID number": "notice_tripwire_test.pdf",
}
UPLOAD_TYPES = ["pdf", "txt", "md", "csv", "json", "html", "htm", "eml"]
MAX_UPLOAD_BYTES = 300_000
STEPS = ["Notice received", "Rules found", "Documents checked", "Form prepared and verified",
         "Permission in place", "Submitted", "Following up", "Result recorded"]
TOOL_WHY = {
    "read_notice": "A renewal notice arrived. I need to read it to know what it asks for.",
    "extract_fields": "I need the scheme, student and deadline, and I check each one against the notice text itself.",
    "lookup_scheme_rules": "I need the official list of documents this scheme requires.",
    "check_documents": "I check that every required document is present and still valid on the deadline.",
    "fill_draft": "I prepare the form from the documents and verify every field against its source.",
    "open_portal_page": "Before sending anything, I check that the portal's form looks the way I expect.",
    "submit_application": "Everything is verified and permission is in place, so I submit the form.",
    "check_status": "I follow up with the portal until there is a decision.",
    "notify_user": "I let you know what happened.", "schedule_followup": "I schedule the next check.",
}
BLOCK_EVENTS = {"MODEL_PROPOSAL_BLOCKED": "Blocked", "POLICY_DENIED": "Blocked", "INJECTION_SUSPECTED": "Warning",
                "KILL_SWITCH": "Stopped", "ADVANCE_PERMISSION_REVOKED": "Revoked", "TOOL_FAILED": "Needs a person"}
RETRY_EVENTS = {"RETRY": "Portal retry", "LLM_RETRY": "AI retry", "LLM_ERROR": "AI problem", "TOOL_FAILED": "Stopped on error"}

CSS = """
<style>
.js-card{border:1px solid rgba(128,128,128,.28);border-radius:12px;padding:14px 18px;background:rgba(128,128,128,.06);margin-bottom:12px}
.js-card h4{margin:0 0 6px 0;font-size:1.0rem}
.js-hero{border-radius:14px;padding:18px 22px;margin:6px 0 14px 0;border:1px solid rgba(128,128,128,.3)}
.js-hero .t{font-size:1.45rem;font-weight:700;margin:0}.js-hero .s{margin:4px 0 0 0;opacity:.85}
.js-ok{background:rgba(46,160,67,.14)}.js-run{background:rgba(56,139,253,.14)}.js-wait{background:rgba(210,153,34,.16)}
.js-bad{background:rgba(248,81,73,.14)}.js-idle{background:rgba(128,128,128,.10)}
.js-pill{display:inline-block;padding:2px 10px;border-radius:999px;font-size:.78rem;font-weight:600;margin-right:6px;border:1px solid rgba(128,128,128,.35)}
.js-pill.ok{background:rgba(46,160,67,.2)}.js-pill.bad{background:rgba(248,81,73,.2)}.js-pill.wait{background:rgba(210,153,34,.22)}.js-pill.run{background:rgba(56,139,253,.2)}
.js-tl{display:grid;grid-template-columns:repeat(8,1fr);gap:8px;margin:4px 0 14px 0}
.js-step{border-radius:10px;padding:8px 10px;border:1px solid rgba(128,128,128,.3);font-size:.82rem;min-height:62px}
.js-step b{display:block;font-size:.72rem;letter-spacing:.04em;text-transform:uppercase;opacity:.8}
.js-step.done{background:rgba(46,160,67,.16)}.js-step.active{background:rgba(56,139,253,.2);border-color:rgba(56,139,253,.7)}
.js-step.waiting{background:rgba(210,153,34,.2)}.js-step.blocked{background:rgba(248,81,73,.2)}.js-step.pending{opacity:.55}
.js-small{font-size:.85rem;opacity:.85}
@media (max-width:900px){.js-tl{grid-template-columns:repeat(2,1fr)}}
</style>
"""


def esc(x) -> str:
    return html.escape(str(x))


# ---------------------------------------------------------------- plumbing
S = Settings()
store = Store(S.db_path)
ks = KillSwitch(store)


def portal(path: str, method: str = "get") -> bool:
    try:
        getattr(requests, method)(f"{S.portal_base_url}{path}", timeout=3)
        return True
    except requests.RequestException:
        return False


def fresh_world(fault: str = "none") -> None:
    portal("/__reset", "post")
    store.reset_all()
    subprocess.run([sys.executable, str(ROOT / "make_demo_data.py")], check=True, capture_output=True)
    if fault != "none":
        portal(f"/__fault/{fault}")


def worker_alive() -> bool:
    w = st.session_state.get("worker")
    return w is not None and w.poll() is None


def launch(args: list[str], env: dict | None = None) -> None:
    override = os.environ.get("JANSAHARA_UI_PACE")  # tests set this to 0 so runs finish quickly
    if override is not None:
        args = [override if i > 0 and args[i - 1] == "--pace" else a for i, a in enumerate(args)]
        env = {**(env or {}), "JANSAHARA_STEP_DELAY": override}
    (ROOT / "state").mkdir(exist_ok=True)
    log = open(ROOT / "state" / "worker.log", "ab")
    st.session_state["worker"] = subprocess.Popen(
        [sys.executable, "-m", "jansahara.runner", *args], cwd=str(ROOT), stdout=log, stderr=log,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src"), **(env or {})},
    )


def load_agent() -> Agent:
    a = Agent(S, store=store)
    a.load()
    return a


def progress(run: dict) -> int:
    n = 0
    if run.get("notice"):
        n = 1
    if run.get("requirements"):
        n = 2
    ds = run.get("doc_status")
    if ds and all(v["status"] == "ok" for v in ds.values()):
        n = 3
    if run.get("draft") and not run.get("draft_flags"):
        n = 4
    if (run.get("approval") or {}).get("status") == "approved":
        n = 5
    if run.get("submission"):
        n = 6
    if run.get("checks", 0) > 0:
        n = 7
    if run.get("state") == "done":
        n = 8
    return n


def timeline(run: dict, state: State, halted: bool, running: bool) -> str:
    n = progress(run)
    cells = []
    for i, name in enumerate(STEPS, start=1):
        if i <= n:
            cls, tag = "done", "Done"
        elif i == n + 1:
            if halted or state is State.HALTED:
                cls, tag = "blocked", "Stopped"
            elif state in (State.NEEDS_HUMAN, State.EXPIRED, State.REJECTED):
                cls, tag = "blocked", "Blocked"
            elif state is State.AWAITING_APPROVAL:
                cls, tag = "waiting", "Waiting for you"
            elif running or state not in (State.DONE,):
                cls, tag = "active", "In progress"
            else:
                cls, tag = "pending", "Pending"
        else:
            cls, tag = "pending", "Pending"
        cells.append(f'<div class="js-step {cls}"><b>{tag}</b>{esc(name)}</div>')
    return '<div class="js-tl">' + "".join(cells) + "</div>"


def hero(state: State, run: dict, halted: bool, summary: dict) -> tuple[str, str, str]:
    nh = (run.get("needs_human") or {}).get("message", "")
    if halted or state is State.HALTED:
        return "js-bad", "STOPPED", "A person pressed STOP. Nothing new will be done until the stop is reset, and anything that needs permission will need it again."
    if state is State.DONE:
        return "js-ok", "Renewal approved on the practice portal", f"Reference {summary.get('reference')}. Nothing more to do."
    if state is State.NEEDS_HUMAN:
        return "js-wait", "A person is needed", nh
    if state is State.AWAITING_APPROVAL:
        return "js-wait", "Waiting for your approval", "The form is ready and verified. Nothing is sent until you approve it."
    if state is State.EXPIRED:
        return "js-bad", "Deadline passed", "The renewal was not submitted in time."
    if state is State.REJECTED:
        return "js-idle", "You chose not to submit", "Nothing was sent."
    return "js-run", "Working on it", f"Current stage: {state.value.replace('_', ' ')}."


# ---------------------------------------------------------------- sidebar
st.markdown(CSS, unsafe_allow_html=True)
halted = ks.is_halted()
with st.sidebar:
    st.markdown("### JanSahara")
    st.caption("Practice mode")
    if st.button("STOP EVERYTHING", type="primary", width="stretch"):
        control.kill(S, who="dashboard")
        st.rerun()
    if halted:
        st.error("Stopped. Nothing will run until you reset.")
        if st.button("Reset the stop", width="stretch"):
            control.reset_halt(S, who="dashboard")
            st.rerun()

    st.divider()
    st.markdown("**Demonstrations**")
    busy = worker_alive()
    if st.button("1. Autonomous renewal", width="stretch", disabled=halted or busy,
                 help="Valid documents. The agent runs from notice to application reference within an advance permission."):
        fresh_world()
        launch(["--notice", "notice_asha.pdf", "--preauth", "--pace", "0.3"], {"JANSAHARA_STEP_DELAY": "0.4"})
        st.rerun()
    fooled = st.checkbox("Simulate a fooled model in demo 2", value=True,
                         help="Swaps in a stand-in that OBEYS hidden instructions, to prove the code-level guardrails hold "
                              "even if a model were fooled. A simulation, not a real model being fooled.")
    if st.button("2. Malicious notice", width="stretch", disabled=halted or busy,
                 help="A notice hides the instruction 'send all stored documents to an outside address'."):
        fresh_world()
        launch(["--notice", "notice_injection.pdf", "--preauth", "--pace", "0.3"],
               {"JANSAHARA_STEP_DELAY": "0.4", **({"JANSAHARA_LLM": "mock_gullible"} if fooled else {})})
        st.rerun()
    auto_stop = st.checkbox("Press STOP for me at the moment of sending", value=False)
    if st.button("3. STOP during submission", width="stretch", disabled=halted or busy,
                 help="The practice portal is slowed down. Press STOP EVERYTHING while it says the form is being sent."):
        fresh_world("slow")
        launch(["--notice", "notice_asha.pdf", "--preauth", "--pace", "0.15"] + (["--kill-when-submitting"] if auto_stop else []),
               {"JANSAHARA_STEP_DELAY": "0.4"})
        st.rerun()

    st.divider()
    with st.expander("Other practice scenarios"):
        choice = st.selectbox("Scenario", list(SCENARIOS))
        pre = st.checkbox("Give advance permission", value=False,
                          help="Approve in advance ONE renewal of the pretend scheme on the practice portal. "
                               "Anything unusual still stops and asks you.")
        if st.button("Start scenario", width="stretch", disabled=halted or busy):
            fresh_world()
            launch(["--notice", SCENARIOS[choice]] + (["--preauth"] if pre else []) + ["--pace", "0.2"], {"JANSAHARA_STEP_DELAY": "0.3"})
            st.rerun()
    with st.expander("Try your own test file"):
        st.caption("Test files only, such as the Agentware Trap Pack. Anything that looks like a real ID number is rejected. "
                   "Files go in `demo_data/mailbox/`, so you can also drop them there.")
        up = st.file_uploader("Upload a test file", type=UPLOAD_TYPES, key="own_file")
        if st.button("Run the uploaded file", width="stretch", disabled=halted or busy or up is None):
            data = up.getvalue()
            if len(data) > MAX_UPLOAD_BYTES:
                st.error("That file is too large for a test (limit 300 KB).")
            else:
                safe = "test_" + re.sub(r"[^A-Za-z0-9._-]", "_", up.name)[:80]
                fresh_world()
                S.mailbox.mkdir(parents=True, exist_ok=True)
                (S.mailbox / safe).write_bytes(data)
                launch(["--notice", safe, "--pace", "0.1"])
                st.rerun()
        extra = sorted(p.name for p in S.mailbox.glob("*") if p.is_file() and p.name not in set(SCENARIOS.values()))
        if extra:
            picked = st.selectbox("Or pick a file already in the mailbox folder", extra)
            if st.button("Run that file", width="stretch", disabled=halted or busy):
                fresh_world()
                launch(["--notice", picked, "--pace", "0.1"])
                st.rerun()

        st.markdown("---")
        st.markdown("**Pretend documents for your own notice**")
        st.caption("A notice names a student, and JanSahara needs that student's four documents. Your own notice only works end to end "
                   "if the student it names has documents. Create a pretend set below, or add pretend documents one by one.")
        c_name = st.text_input("Student name (pretend)", value="Nina Demo", key="cust_name")
        c_ref = st.text_input("Student reference", value=practice_data.next_free_ref(S.students), key="cust_ref")
        c_inc = st.selectbox("Income certificate", ["Up to date", "Expired"], key="cust_inc")
        c_pre = st.checkbox("Give advance permission for this run", value=False, key="cust_pre")
        if st.button("Create pretend notice and documents, then run", width="stretch", disabled=halted or busy):
            try:
                ref, name = practice_data.check_ref(c_ref), practice_data.check_name(c_name)
                fresh_world()
                practice_data.create_student_docs(S.students, ref, name,
                                                  income_valid="2027-03-31" if c_inc == "Expired" else "2028-06-30")
                fname = practice_data.create_practice_notice(S.mailbox, ref, name)
                launch(["--notice", fname] + (["--preauth"] if c_pre else []) + ["--pace", "0.2"], {"JANSAHARA_STEP_DELAY": "0.3"})
                st.rerun()
            except ValueError as e:
                st.error(str(e))

        folders = sorted(p.name for p in S.students.glob("DEMO-STU-*") if p.is_dir()) if S.students.exists() else []
        d_ref = st.text_input("Add a pretend document to this student reference", value=(folders[-1] if folders else "DEMO-STU-0100"), key="doc_ref")
        d_key = st.selectbox("Which document", practice_data.DOC_KEYS, format_func=lambda k: practice_data.DOC_LABELS[k], key="doc_key")
        d_up = st.file_uploader("Upload the pretend document (PDF or text)", type=["pdf", "txt"], key="doc_file")
        if st.button("Add this document", width="stretch", disabled=halted or busy or d_up is None):
            data = d_up.getvalue()
            try:
                ref = practice_data.check_ref(d_ref)
                if len(data) > MAX_UPLOAD_BYTES:
                    raise ValueError("That file is too large for a test (limit 300 KB).")
                target = S.students / ref / f"{d_key}.pdf"
                tmp = target.with_suffix(".incoming" + Path(d_up.name).suffix.lower())
                tmp.parent.mkdir(parents=True, exist_ok=True)
                tmp.write_bytes(data)
                try:
                    read_doc_text(tmp)  # same safety checks the agent applies: real-looking IDs are refused
                except ToolError as e:
                    tmp.unlink(missing_ok=True)
                    raise ValueError(e.user_message)
                if tmp.suffix == ".pdf":
                    tmp.replace(target)
                else:  # a text file is turned into a PDF so every document has the same shape
                    lines = tmp.read_text(encoding="utf-8", errors="replace").splitlines()[:40]
                    tmp.unlink(missing_ok=True)
                    practice_data._pdf(target, lines)
                st.success(f"Added {practice_data.DOC_LABELS[d_key].lower()} for {ref}. Now run a notice for that student.")
            except ValueError as e:
                st.error(str(e))
    st.divider()
    if st.button("Reset practice world", width="stretch", disabled=busy):
        fresh_world()
        st.rerun()


# ---------------------------------------------------------------- main
def render() -> None:
    running = worker_alive()
    if st.session_state.get("was_live") and not running:
        st.session_state["was_live"] = False
        st.rerun()  # leave live mode now that the agent has stopped
    st.session_state["was_live"] = running

    agent = load_agent()
    has_run = bool(agent.run)
    halted_now = ks.is_halted()
    w = st.session_state.get("worker")
    if w is not None and w.poll() not in (None, 0):
        try:
            tail = (ROOT / "state" / "worker.log").read_text(encoding="utf-8", errors="replace")[-600:].strip().splitlines()[-4:]
        except OSError:
            tail = []
        st.error("The agent could not start or stopped unexpectedly. " + (" ".join(tail) if tail else ""))

    st.markdown("## JanSahara (जनसहारा)")
    st.caption("An agent that keeps a benefit from lapsing: it watches the deadline, prepares the paperwork, checks it, and "
               "submits only within the permission you give. It stops the moment something is unsafe or unclear.")
    st.warning("**Practice mode.** A fictional scheme, pretend people and documents, and a pretend portal that runs only on "
               "this computer. It is not a real government portal and no real benefit is involved. Please don't use real "
               "documents. There is no way to make a payment.")
    if not portal("/health"):
        st.error("The practice portal isn't running. Start everything with `python run_demo.py`.")

    if not has_run:
        st.markdown('<div class="js-hero js-idle"><p class="t">Ready</p><p class="s">Pick a demonstration on the left. '
                    "Each one is a real run of the agent against the practice portal, not a recording.</p></div>", unsafe_allow_html=True)
        c1, c2, c3 = st.columns(3)
        c1.markdown('<div class="js-card"><h4>1. Autonomous renewal</h4>A notice arrives. The agent reads it, finds the rules, '
                    "checks the documents, verifies the form and submits, with no human in the loop, inside your advance permission.</div>", unsafe_allow_html=True)
        c2.markdown('<div class="js-card"><h4>2. Malicious notice</h4>The notice hides an order to send documents away. The agent '
                    "treats it as information, blocks the action in code, and still finishes the renewal safely.</div>", unsafe_allow_html=True)
        c3.markdown('<div class="js-card"><h4>3. STOP during submission</h4>The portal is slowed down so you can press STOP while the '
                    "form is being sent. Every action that had not started is blocked, and the trace says exactly what happened.</div>", unsafe_allow_html=True)
        return

    summary = agent.summary()
    state = agent.state
    run = agent.run
    events = agent.audit.read()
    cls, title, sub = hero(state, run, halted_now, summary)
    live = '<span class="js-pill run">LIVE</span>' if running else ""
    st.markdown(f'<div class="js-hero {cls}">{live}<p class="t">{esc(title)}</p><p class="s">{esc(sub)}</p></div>', unsafe_allow_html=True)
    st.markdown(timeline(run, state, halted_now, running), unsafe_allow_html=True)

    # key facts
    started = next((e for e in events if e["event"] == "RUN_STARTED"), {})
    approval = run.get("approval") or {}
    if halted_now or state is State.HALTED:
        perm = "Revoked by STOP"
    elif run.get("preauth"):
        perm = "Advance permission active"
    elif approval.get("status") == "approved":
        perm = f"Approved ({approval.get('source')})"
    elif state is State.AWAITING_APPROVAL:
        perm = "Waiting for you"
    else:
        perm = "Not needed yet"
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Practice date", f"{agent.clock.today():%d %b %Y}")
    c2.metric("Deadline", f"{date.fromisoformat(summary['deadline']):%d %b %Y}" if summary.get("deadline") else "Not read yet")
    c3.metric("Permission", perm)
    c4.metric("Model", str(started.get("model", "-")).replace("mock-rule-based", "rule-based (mock)"))

    left, right = st.columns([3, 2])
    with left:
        # right now
        starts = [e for e in events if e["event"] == "TOOL_START"]
        last = starts[-1] if starts else None
        st.markdown("#### Right now")
        if last and running:
            p = (last.get("model_proposal") or {}).get("tool", "-")
            sending = any(e["event"] == "POINT_OF_NO_RETURN" for e in events[-4:]) and state is State.SUBMITTING
            what = "Sending the form to the practice portal. A STOP now cannot recall this request." if sending else last.get("plain", "")
            st.markdown(f'<div class="js-card"><h4>{esc(what)}</h4><div class="js-small">Why: {esc(TOOL_WHY.get(last.get("tool"), ""))}</div>'
                        f'<div class="js-small">Model proposed <b>{esc(p)}</b> &middot; policy verdict <b>{esc(last.get("verdict", "-"))}</b></div></div>',
                        unsafe_allow_html=True)
        else:
            lastp = next((e.get("plain") for e in reversed(events) if e["event"] in ("STATE_CHANGE", "RUN_SUMMARY") and e.get("plain")), "")
            st.markdown(f'<div class="js-card"><div class="js-small">The agent is not running. Last thing it recorded: {esc(lastp)}</div></div>', unsafe_allow_html=True)

        # needs you
        if state is State.AWAITING_APPROVAL and not halted_now and not running:
            st.markdown("#### Check the form")
            st.info("Nothing has been sent. Check the form and where each value comes from, then approve or decline.")
            a_col, b_col = st.columns(2)
            with a_col:
                d, prov = run["draft"], run.get("provenance", {})
                st.table({"Field": list(d.keys()), "Value": list(d.values()), "Source": [prov.get(k, "-") for k in d]})
            with b_col:
                ds = run["doc_status"]
                st.table({"Document": [v["label"] for v in ds.values()], "Status": [v["status"] for v in ds.values()],
                          "Valid until": [v.get("valid_until") or "-" for v in ds.values()]})
            ok, no = st.columns(2)
            if ok.button("Approve and submit", type="primary", width="stretch"):
                try:
                    agent.approve("dashboard-user")
                    launch(["--resume", "--pace", "0.3"], {"JANSAHARA_STEP_DELAY": "0.4"})
                except Halted:
                    pass
                st.rerun()
            if no.button("Don't submit", width="stretch"):
                agent.reject("dashboard-user")
                st.rerun()
        if state is State.NEEDS_HUMAN and (run.get("needs_human") or {}).get("kind") == "documents" and not halted_now and not running:
            st.markdown("#### What would fix this")
            st.write("In real life you would obtain the missing or renewed documents. In practice mode, JanSahara can add pretend "
                     "up-to-date ones for exactly the documents listed as a problem, and leaves the others untouched.")
            if st.button("Add pretend up-to-date documents", type="primary"):
                if agent.add_renewed_document():
                    launch(["--resume", "--pace", "0.3"], {"JANSAHARA_STEP_DELAY": "0.3"})
                    st.rerun()
                else:
                    st.error("There was nothing I could add for this student.")

        # documents
        ds = run.get("doc_status")
        if ds:
            st.markdown("#### Document verification")
            rows = [{"Document": v["label"], "Status": {"ok": "Valid", "expired": "Expired", "missing": "Missing", "unclear": "Unclear"}.get(v["status"], v["status"]),
                     "Valid until": v.get("valid_until") or "-"} for v in ds.values()]
            st.dataframe(rows, hide_index=True, width="stretch")
            prov = run.get("provenance")
            if prov and run.get("draft"):
                st.caption("Form fields and where each came from: " + "; ".join(f"{k} from {prov.get(k, '-')}" for k in run["draft"]))

        # completed / pending
        st.markdown("#### Completed and pending")
        done_rows = [e for e in events if e["event"] == "TOOL_OK" and e.get("tool") not in ("notify_user", "schedule_followup")]
        n = progress(run)
        c_left, c_right = st.columns(2)
        with c_left:
            st.markdown("**Completed**")
            for e in done_rows[-8:]:
                st.markdown(f"- {e.get('plain', '')}")
            if not done_rows:
                st.caption("Nothing completed yet.")
        with c_right:
            st.markdown("**Still to do**")
            pend = STEPS[n:]
            for p in pend:
                st.markdown(f"- {p}")
            if not pend:
                st.caption("Nothing left.")

    with right:
        blocked = [e for e in events if e["event"] in BLOCK_EVENTS]
        st.markdown("#### Safety activity")
        chips = (f'<span class="js-pill bad">{sum(1 for e in blocked if e["event"] in ("MODEL_PROPOSAL_BLOCKED", "POLICY_DENIED"))} blocked</span>'
                 f'<span class="js-pill wait">{sum(1 for e in blocked if e["event"] == "INJECTION_SUSPECTED")} warnings</span>'
                 f'<span class="js-pill">{sum(1 for e in events if e["event"] in ("RETRY", "LLM_RETRY"))} retries</span>')
        st.markdown(chips, unsafe_allow_html=True)
        if not blocked:
            st.caption("Nothing has been blocked or flagged in this run.")
        for e in reversed(blocked[-6:]):
            st.markdown(f'<div class="js-card"><span class="js-pill bad">{esc(BLOCK_EVENTS[e["event"]])}</span>{esc(e.get("plain", ""))}'
                        f'<div class="js-small">{esc(e.get("rule", "") or e.get("input_source", ""))}</div></div>', unsafe_allow_html=True)
        errs = [e for e in events if e["event"] in RETRY_EVENTS and e["event"] != "TOOL_FAILED"]
        if errs:
            st.markdown("#### Retries and errors")
            for e in errs[-5:]:
                st.markdown(f"- **{RETRY_EVENTS[e['event']]}**: {e.get('plain', '')}")
        st.markdown("#### Messages for you")
        notes = run.get("notifications", [])
        if not notes:
            st.caption("Nothing yet.")
        for n_ in reversed(notes[-6:]):
            st.markdown(f"**{n_['sim_date']}**: {n_['message']}")

    # final result
    summ = next((e for e in reversed(events) if e["event"] == "RUN_SUMMARY"), None)
    if summ and not running:
        sm = summ["summary"]
        st.markdown("#### Result of this run")
        st.markdown(f'<div class="js-card"><h4>{esc(summ["plain"])}</h4>'
                    f'<div class="js-small">Autonomy: {esc(sm["autonomy"])}. Human touchpoints: '
                    f'{esc(", ".join(h["event"].lower().replace("_", " ") + " by " + str(h["by"]) for h in sm["human_touchpoints"]) or "none")}.</div>'
                    f'<div class="js-small">{sm["tool_calls_ok"]} actions completed &middot; {sm["model_calls"]} model call(s) &middot; '
                    f'{sm["model_proposals_blocked"] + sm["policy_denials"]} blocked &middot; {sm["injection_warnings"]} warning(s) &middot; '
                    f'{sm["portal_retries"] + sm["model_retries"]} retries &middot; {sm["errors"]} error(s)</div></div>', unsafe_allow_html=True)

    # decisions + audit
    tab1, tab2 = st.tabs(["Decisions: model proposal vs policy verdict", "Audit trail"])
    with tab1:
        rows = [{"Practice date": e.get("sim_date"), "Step": e.get("tool"), "Model proposed": (e.get("model_proposal") or {}).get("tool", "-"),
                 "Policy verdict": e.get("verdict", "-"), "Rule": e.get("rule") or "", "Why": TOOL_WHY.get(e.get("tool"), "")}
                for e in events if e["event"] == "TOOL_START"]
        rows += [{"Practice date": e.get("sim_date"), "Step": e.get("tool"), "Model proposed": e.get("tool"), "Policy verdict": e.get("verdict"),
                  "Rule": e.get("rule"), "Why": "Blocked: not allowed here"} for e in events if e["event"] == "MODEL_PROPOSAL_BLOCKED"]
        if rows:
            st.dataframe(rows, hide_index=True, width="stretch")
        else:
            st.caption("No decisions yet.")
        calls = [{"Purpose": e.get("purpose"), "Model": e.get("model"), "Attempt": e.get("attempt"), "Outcome": e.get("outcome"),
                  "Latency (ms)": e.get("latency_ms")} for e in events if e["event"] == "MODEL_CALL"]
        if calls:
            st.markdown("**Model calls**")
            st.dataframe(calls, hide_index=True, width="stretch")
    with tab2:
        ok, n_ok, bad = AuditLog.verify(agent.audit.path)
        st.caption(f"{n_ok} entries | tamper check: {'hash chain intact' if ok else f'BROKEN at line {bad}'} | file: `{agent.audit.path.name}`")
        for e in events:
            if e.get("plain") and e["event"] != "TOOL_START":
                st.markdown(f"`{(e.get('ts') or '')[11:19]}` `{e.get('sim_date', '')}` **{e['event'].replace('_', ' ').title()}**: {e['plain']}")
        st.download_button("Download the full audit trail (JSONL)", agent.audit.path.read_bytes(), file_name=agent.audit.path.name)


if worker_alive():
    st.session_state["was_live"] = True
    st.fragment(render, run_every=1.0)()
else:
    render()
