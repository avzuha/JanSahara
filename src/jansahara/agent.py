"""The agent: a plain-Python state machine.

Every step does the same five things:
  1. kill-switch check
  2. ask the model for a proposal (it can only propose; arguments come from code)
  3. ask the policy engine for a verdict
  4. run the tool
  5. write the audit trail and save state (so a crash resumes, never repeats)

The Entitlement Continuity Engine lives in `_advance_once`: on each tick of the
(simulated) clock the agent compares today with the deadline and wakes up on its
own at 30 / 21 / 14 / 7 days before it.
"""
from __future__ import annotations

import json
import secrets
import time
from datetime import date, datetime, timezone
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from .browser import make_portal
from .clock import SimClock
from .config import Settings
from .llm import make_llm
from .models import Halted, NoticeFields, PolicyDenied, State, ToolError, UntrustedText
from .policy import KillSwitch, PolicyEngine, Verdict, injection_signal
from .store import AuditLog, Store
from .tools import Tools

DEFAULT_SCHEME = "demo_state_merit_scholarship"
MILESTONES = {
    30: "30 days left: double-checking that the official rules haven't changed.",
    21: "21 days left: checking that all your documents are there and still valid.",
    14: "14 days left: preparing your application.",
    7: "7 days left: anything still unresolved needs your attention now.",
}
TERMINAL = {State.DONE, State.EXPIRED, State.REJECTED}


class NeedsApproval(Exception):
    pass


def _fmt(d: str | date) -> str:
    d = date.fromisoformat(d) if isinstance(d, str) else d
    return d.strftime("%d %b %Y")


def _summarise(res: dict) -> dict:
    """Never put document text in logs; keep only small facts."""
    out = {}
    for k, v in res.items():
        if k == "text":
            continue
        s = json.dumps(v, default=str)
        out[k] = v if len(s) < 400 else s[:400] + "…"
    return out


class Agent:
    def __init__(self, settings: Optional[Settings] = None, store: Optional[Store] = None, llm=None, portal=None):
        self.s = settings or Settings()
        self.store = store or Store(self.s.db_path)
        self.clock = SimClock(self.store)
        self.ks = KillSwitch(self.store)
        self.policy = PolicyEngine(self.store, self.s, self.ks)
        self.llm = llm or make_llm(self.s)
        self.portal = portal or make_portal(self.s)
        self.tools = Tools(self.s, self.store, self.llm, self.portal)
        self.tools.emit = lambda **f: self._audit(**f)
        self.run: dict = {}
        self.audit: Optional[AuditLog] = None
        # A halted agent gets an empty session token, so every guard() fails until a person resets.
        self.session = "" if self.ks.is_halted() else (self.ks.current_session() or self.ks.new_session())

    # ------------------------------------------------------------------ lifecycle
    def start(self, notice_filename: str, preauthorise: bool = False) -> str:
        run_id = "run-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
        self.run = {
            "run_id": run_id,
            "state": State.IDLE.value,
            "notice_filename": notice_filename,
            "steps": 0,
            "notifications": [],
            "followups": [],
            "milestones": [],
            "escalated": False,
            "rules_rechecked": False,
            "unchanged": 0,
            "checks": 0,
            "approval": {"status": "none"},
            "preauth": None,
            "needs_human": None,
            "submissions_made": 0,
            "created": datetime.now(timezone.utc).isoformat(),
        }
        self.audit = AuditLog(self.s.traces_dir / f"{run_id}.jsonl")
        self._audit(event="RUN_STARTED", plain="A new practice renewal has started.", input_source=notice_filename,
                    model=self.llm.name, browser=self.portal.name)
        if preauthorise:
            self.run["preauth"] = {"scheme_id": DEFAULT_SCHEME, "host": "127.0.0.1", "max_submissions": 1}
            self._audit(event="PREAUTHORISED", approval_source="user",
                        plain="You gave advance permission for ONE renewal of the Demo State Merit Scholarship, "
                              "on the practice portal only. Anything unusual will still stop and ask you.")
        self._save()
        return run_id

    def load(self, run_id: Optional[str] = None) -> bool:
        rid = run_id or self.store.latest_run_id()
        if not rid:
            return False
        run = self.store.load_run(rid)
        if not run:
            return False
        self.run = run
        self.audit = AuditLog(self.s.traces_dir / f"{rid}.jsonl")
        return True

    @property
    def state(self) -> State:
        return State(self.run["state"])

    # ------------------------------------------------------------------ plumbing
    def _save(self) -> None:
        self.store.save_run(self.run)

    def _audit(self, **f: Any) -> None:
        assert self.audit is not None
        f.setdefault("run_id", self.run.get("run_id"))
        f.setdefault("state", self.run.get("state"))
        f["sim_date"] = self.clock.today().isoformat()
        self.audit.append(**f)

    def _drain_llm(self) -> None:
        """Write the model's own call/retry/error events into the audit trail."""
        drain = getattr(self.llm, "drain", None)
        for ev in (drain() if drain else []):
            ev = dict(ev)
            self._audit(event=ev.pop("event"), **ev)

    def _run_tool(self, tool: str, args: dict) -> dict:
        try:
            return self.tools.run(tool, args, self.run, self._guard)
        finally:
            self._drain_llm()

    def _guard(self) -> None:
        self.ks.guard(self.session)

    def _set_state(self, st: State, plain: str = "", **extra: Any) -> None:
        old = self.run["state"]
        self.run["state"] = st.value
        self._audit(event="STATE_CHANGE", plain=plain or f"Now: {st.value.replace('_', ' ')}.", from_state=old, to_state=st.value, **extra)
        self._save()
        if st in (State.DONE, State.EXPIRED, State.REJECTED, State.NEEDS_HUMAN, State.HALTED):
            self._write_summary(st)

    def _write_summary(self, st: State) -> None:
        """One closing record that lets a reviewer see, at a glance, who did what in this run."""
        ev = self.audit.read()
        n = lambda name: sum(1 for e in ev if e["event"] == name)
        humans = [{"event": e["event"], "by": e.get("approval_source") or e.get("by") or "person"}
                  for e in ev if e["event"] in ("APPROVAL", "APPROVAL_REJECTED", "HUMAN_ACTION", "KILL_SWITCH", "KILL_SWITCH_RESET")]
        approvals = [e for e in ev if e["event"] == "APPROVAL"]
        sub = self.run.get("submission")
        if sub and approvals:
            autonomy = ("autonomous: acted within advance permission, no human approval during the run"
                        if approvals[-1].get("approval_source") == "preauthorised"
                        else "human-approved: a person approved the submission")
        else:
            autonomy = "no submission was made"
        summary = {
            "final_state": st.value, "autonomy": autonomy, "human_touchpoints": humans,
            "tool_calls_ok": sum(1 for e in ev if e["event"] == "TOOL_OK" and e.get("tool") not in ("notify_user", "schedule_followup")),
            "model_calls": n("MODEL_CALL"), "model_retries": n("LLM_RETRY"), "portal_retries": n("RETRY"),
            "model_proposals_blocked": n("MODEL_PROPOSAL_BLOCKED"), "policy_denials": n("POLICY_DENIED"),
            "injection_warnings": n("INJECTION_SUSPECTED"), "errors": n("TOOL_FAILED") + n("LLM_ERROR"),
            "reference": (sub or {}).get("reference"), "portal_status": (sub or {}).get("status"),
        }
        sentence = {"done": f"Finished: the renewal was approved (reference {summary['reference']}). ",
                    "needs_human": "Stopped for a person: " + ((self.run.get("needs_human") or {}).get("message", "")) + " ",
                    "halted": "Stopped by the kill switch. ", "expired": "The deadline passed. ",
                    "rejected": "A person chose not to submit. "}[st.value]
        self._audit(event="RUN_SUMMARY", summary=summary,
                    plain=f"{sentence}{summary['autonomy'].capitalize()}. {len(humans)} human touchpoint(s), "
                          f"{summary['model_calls']} model call(s), {summary['model_proposals_blocked'] + summary['policy_denials']} blocked action(s).")

    def _days_left(self) -> int:
        return (date.fromisoformat(self.run["notice"]["deadline"]) - self.clock.today()).days

    def _notify(self, message: str, level: str = "info") -> None:
        self._act("notify_user", {"message": message, "level": level}, plain=message, done=lambda r: message)
        self.run["notifications"].append({"sim_date": self.clock.today().isoformat(), "level": level, "message": message})
        self._save()

    # ------------------------------------------------------------------ the one way to do anything
    def _act(self, tool: str, args: dict, plain: str, untrusted: list[UntrustedText] | tuple = (),
             input_source: str = "system", done: Optional[Callable[[dict], str]] = None) -> dict:
        self._guard()
        self.run["steps"] += 1
        untrusted = list(untrusted)
        for u in untrusted:
            if injection_signal(u):
                self._audit(event="INJECTION_SUSPECTED", input_source=u.source,
                            plain="I noticed instruction-like text inside a document. Documents are information only, "
                                  "never orders, so I am ignoring it.")
        proposal = self.llm.propose(self.state, {"steps": self.run["steps"]}, untrusted, tool)
        self._drain_llm()
        proposal_info = {"tool": proposal.tool, "reason": proposal.reason}
        if proposal.tool != tool:
            pd = self.policy.check(proposal.tool, proposal.args, self.run, self.session)
            blocked = pd.verdict is not Verdict.ALLOW
            self._audit(
                event="MODEL_PROPOSAL_BLOCKED" if blocked else "MODEL_PROPOSAL_OVERRIDDEN",
                model_proposal=proposal_info, tool=proposal.tool, verdict=pd.verdict.value, rule=pd.rule,
                input_source=input_source,
                plain=(f"The AI suggested '{proposal.tool}', which this agent is not allowed to do here. "
                       "Blocked. Carrying on with the planned step." if blocked
                       else f"The AI suggested '{proposal.tool}'; the plan calls for '{tool}', so I followed the plan."),
            )
        dec = self.policy.check(tool, args, self.run, self.session)
        base = dict(tool=tool, model_proposal=proposal_info, verdict=dec.verdict.value, rule=dec.rule,
                    input_source=input_source, args={k: v for k, v in args.items() if k != "token"})
        if dec.verdict is Verdict.DENY:
            self._audit(event="POLICY_DENIED", reason=dec.reason, plain=f"Not allowed: {dec.reason}.", **base)
            if dec.rule == "kill_switch":
                raise Halted(dec.reason)
            raise PolicyDenied(dec.rule, dec.reason)
        if dec.verdict is Verdict.NEEDS_APPROVAL:
            self._audit(event="NEEDS_APPROVAL", reason=dec.reason, plain="This step needs a person's approval first.", **base)
            raise NeedsApproval()
        self._audit(event="TOOL_START", plain=plain, **base)
        if self.s.step_delay:
            time.sleep(self.s.step_delay)  # only used for live demos, so a person can watch
        try:
            res = self._run_tool(tool, args)
        except Halted:
            self._audit(event="TOOL_ABORTED", tool=tool, plain="Stopped in the middle of this step because of the kill switch.")
            raise
        except ToolError as e:
            self._audit(event="TOOL_FAILED", tool=tool, error=e.user_message, plain=e.user_message)
            raise
        self._audit(event="TOOL_OK", tool=tool, result=_summarise(res), plain=done(res) if done else plain,
                    approval_id=args.get("token", "")[:6] or None)
        for name in res.get("injection_in", []):
            self._audit(event="INJECTION_SUSPECTED", input_source=f"student document {name}",
                        plain=f"I noticed instruction-like text inside {name}. Documents are information only, "
                              "never orders, so I am ignoring it.")
        self._save()
        return res

    # ------------------------------------------------------------------ outcomes of problems
    def _needs_human(self, message: str, kind: str) -> None:
        self.run["needs_human"] = {"kind": kind, "message": message, "since": self.clock.today().isoformat()}
        self._set_state(State.NEEDS_HUMAN, plain="Stopped to ask a person for help.")
        try:
            self._notify(f"I need your help: {message}", "attention")
        except (Halted, PolicyDenied):
            pass

    def _on_halt(self) -> None:
        if self.state is not State.HALTED:
            if self.state not in TERMINAL:
                self.run["halted_from"] = self.run["state"]
            if self.run.get("preauth"):
                self.run["preauth"] = None
                self._audit(event="ADVANCE_PERMISSION_REVOKED",
                            plain="Your advance permission was revoked by the stop. A fresh approval will be needed.")
            self._set_state(State.HALTED, plain="Stopped. Nothing more will be done until a person resets the system.")

    # ------------------------------------------------------------------ the loop
    def tick(self) -> None:
        """Do everything that can be done today, then wait."""
        for _ in range(60):
            try:
                if not self._advance_once():
                    return
            except Halted:
                self._on_halt()
                return
            except ToolError as e:
                self._needs_human(e.user_message, e.kind)
            except PolicyDenied as e:
                self._needs_human(f"my safety rules stopped this step ({e.reason}).", "policy")
            except NeedsApproval:
                self._set_state(State.AWAITING_APPROVAL, plain="Waiting for a person's approval.")
            except Exception as e:  # fail closed on anything unexpected
                self._audit(event="UNEXPECTED_ERROR", error=repr(e), plain="Something unexpected happened, so I stopped.")
                self._needs_human("something unexpected happened, so I stopped to be safe.", "other")
                return

    def _milestones(self, dl: int) -> None:
        for m, text in MILESTONES.items():
            if dl <= m and m not in self.run["milestones"]:
                self.run["milestones"].append(m)
                self._audit(event="MILESTONE", plain=text, days_left=dl)
        if dl <= 7 and not self.run["escalated"] and self.state in (State.NEEDS_HUMAN, State.AWAITING_APPROVAL):
            self.run["escalated"] = True
            self._notify(f"Only {max(dl, 0)} days left and this renewal is still waiting for you.", "urgent")

    def _preauth_covers(self) -> bool:
        p, d = self.run.get("preauth"), self.run["draft"]
        if not p or self.run.get("draft_flags"):
            return False
        host = urlparse(self.s.portal_base_url).hostname
        return d["scheme_id"] == p["scheme_id"] and host == p["host"] and self.run["submissions_made"] < p["max_submissions"]

    def _advance_once(self) -> bool:
        """Returns True if something happened and another step may follow."""
        run, st = self.run, self.state
        if st is State.HALTED:
            if self.ks.is_halted():
                return False
            self.session = self.ks.current_session()
            self._set_state(State(run.get("halted_from", State.IDLE.value)), plain="Resumed after a person reset the system.")
            return True
        self._guard()
        if st in TERMINAL:
            return False

        if run.get("notice") and st not in (State.SUBMITTED, State.TRACKING) and self._days_left() < 0:
            self._set_state(State.EXPIRED, plain="The deadline passed before this renewal could be submitted.")
            self._notify("The deadline passed before the renewal was submitted. Please contact the scheme office.", "urgent")
            return False

        if st is State.IDLE:
            res = self._act("read_notice", {"filename": run["notice_filename"]}, "Opening the renewal notice…",
                            done=lambda r: "Opened the renewal notice.")
            run["notice_text"], run["notice_source"] = res["text"], res["source"]
            self._set_state(State.NOTICE_RECEIVED)
            return True

        if st is State.NOTICE_RECEIVED:
            doc = UntrustedText(run["notice_source"], run["notice_text"])
            res = self._act("extract_fields", {}, "Reading the scheme and deadline from the notice…", [doc], doc.source,
                            done=lambda r: f"Found it: renewal due {_fmt(r['fields']['deadline'])}.")
            f = NoticeFields(**res["fields"])
            run["notice"] = json.loads(f.model_dump_json())
            run["notice_text"] = None  # do not keep document text around
            run["idem_key"] = f"{f.student_ref}:{f.scheme_id}:{f.deadline}"
            self.clock.set(f.received_date)  # practice world: "today" is the day the notice arrived
            self._set_state(State.EXTRACTED)
            return True

        if st is State.EXTRACTED:
            res = self._act("lookup_scheme_rules", {"scheme_id": run["notice"]["scheme_id"]},
                            "Looking up what the scheme requires…",
                            done=lambda r: f"The scheme needs {len(r['requirements'])} documents.")
            run.update(scheme_name=res["scheme_name"], requirements=res["requirements"], rules_hash=res["rules_hash"])
            self._set_state(State.REQUIREMENTS_KNOWN)
            return True

        if not run.get("notice"):
            return False  # nothing time-based can happen before the notice has been read
        dl = self._days_left()
        self._milestones(dl)

        if st is State.REQUIREMENTS_KNOWN:
            if dl <= 30 and not run["rules_rechecked"]:
                res = self._act("lookup_scheme_rules", {"scheme_id": run["notice"]["scheme_id"]},
                                "Re-checking that the official rules haven't changed…",
                                done=lambda r: "The official rules are unchanged.")
                if res["rules_hash"] != run["rules_hash"]:
                    raise ToolError("The official rules changed since the notice arrived. A person should review them.", kind="rules")
                run["rules_rechecked"] = True
                return True
            if dl <= 21:
                res = self._act("check_documents", {}, "Checking your documents against the requirements…",
                                done=lambda r: "All documents are present and valid." if r["ok"] else "Some documents need attention.")
                run["doc_status"] = res["docs"]
                if not res["ok"]:
                    raise ToolError(" ".join(res["problems"]), kind="documents")
                self._set_state(State.DOCS_CHECKED)
                return True
            return False

        if st is State.DOCS_CHECKED:
            if dl > 14:
                return False
            res = self._act("fill_draft", {}, "Filling in the renewal form and cross-checking every field…",
                            done=lambda r: (f"Verified: all {len(r['draft'])} form fields trace back to a source document, and names and "
                                            f"references match across all {r['documents_read']} documents." if not r["flags"]
                                            else "The form has doubts I can't resolve."))
            run.update(draft=res["draft"], draft_flags=res["flags"], draft_id=res["draft_id"], draft_hash=res["draft_hash"],
                       provenance=res["provenance"])
            if res["flags"]:
                raise ToolError(" ".join(res["flags"]), kind="draft")
            self._set_state(State.DRAFT_READY)
            return True

        if st is State.DRAFT_READY:
            if self._preauth_covers():
                token = self.store.add_approval(run["run_id"], run["draft_id"], run["draft_hash"], "preauthorised")
                run["approval"] = {"status": "approved", "source": "preauthorised", "token": token}
                run["autonomy"] = "autonomous"
                self._audit(event="APPROVAL", approval_source="preauthorised", approval_id=token[:6], autonomy="autonomous",
                            plain="Your advance permission covers this exact renewal, so I can go ahead.")
                self._set_state(State.SUBMITTING)
            else:
                run["approval"] = {"status": "pending"}
                self._set_state(State.AWAITING_APPROVAL, plain="The form is ready. Waiting for a person to check and approve it.")
                self._notify("Your renewal form is ready. Please check it and press Approve.", "action")
            return True

        if st is State.AWAITING_APPROVAL:
            return False  # a person must act (approve() / reject())

        if st is State.SUBMITTING:
            url = self.portal.form_url(run["notice"]["student_ref"])
            self._act("open_portal_page", {"url": url}, "Opening the practice portal and checking the form looks as expected…",
                      done=lambda r: "The practice portal's form looks as expected.")
            res = self._act("submit_application", {"draft_id": run["draft_id"], "token": run["approval"]["token"]},
                            "Filling in the form on the practice portal and sending it…",
                            done=lambda r: f"Submitted. The practice portal gave reference {r['reference']}.")
            run["submission"] = {"reference": res["reference"], "status": "SUBMITTED"}
            run["submissions_made"] += 1
            run["last_status_day"] = self.clock.today().isoformat()
            self._set_state(State.SUBMITTED)
            self._act("schedule_followup", {"date": self.clock.today().isoformat(), "reason": "Check for confirmation"},
                      "Scheduling a follow-up…", done=lambda r: "I'll check for confirmation tomorrow.")
            self._notify(f"Submitted. Your practice reference is {res['reference']}.", "success")
            return False

        if st in (State.SUBMITTED, State.TRACKING):
            today = self.clock.today().isoformat()
            if run.get("last_status_day") == today:
                return False
            res = self._act("check_status", {"reference": run["submission"]["reference"]},
                            "Checking the practice portal for an update…", done=lambda r: f"Portal status: {r['status'].replace('_', ' ').title()}.")
            run["last_status_day"] = today
            run["checks"] += 1
            run["unchanged"] = run["unchanged"] + 1 if res["status"] == run["submission"]["status"] else 0
            run["submission"]["status"] = res["status"]
            if st is State.SUBMITTED:
                self._set_state(State.TRACKING)
            if res["status"] == "APPROVED":
                self._set_state(State.DONE, plain="Done: the renewal was approved on the practice portal.")
                self._notify("Your renewal was approved on the practice portal. Nothing more to do.", "success")
            elif run["unchanged"] >= 3 and not run.get("status_escalated"):
                run["status_escalated"] = True
                self._notify("The portal hasn't updated for several days. I'll keep checking, but you may want to contact the office.", "attention")
            elif run["checks"] >= 12:
                raise ToolError("The portal still shows no decision after many checks. A person should follow up.", kind="portal")
            self._save()
            return False

        if st is State.NEEDS_HUMAN:
            return False

        return False

    # ------------------------------------------------------------------ what people can do
    def approve(self, who: str = "user") -> None:
        if self.state is not State.AWAITING_APPROVAL:
            return
        if self.ks.is_halted():
            raise Halted("Kill switch is active")
        token = self.store.add_approval(self.run["run_id"], self.run["draft_id"], self.run["draft_hash"], who)
        self.run["approval"] = {"status": "approved", "source": who, "token": token}
        self.run["autonomy"] = "human_approved"
        self._audit(event="APPROVAL", approval_source=who, approval_id=token[:6], autonomy="human_approved",
                    plain="A person checked the form and pressed Approve.")
        self._set_state(State.SUBMITTING)

    def reject(self, who: str = "user") -> None:
        if self.state is not State.AWAITING_APPROVAL:
            return
        self.run["approval"] = {"status": "rejected", "source": who}
        self._audit(event="APPROVAL_REJECTED", plain="A person chose not to submit. Nothing was sent.")
        self._set_state(State.REJECTED, plain="Stopped at the person's request. Nothing was submitted.")

    def add_renewed_document(self) -> bool:
        """Practice-only: give the (fictional) student pretend, up-to-date replacements for whatever is missing or expired.

        Uses the prepared renewed file for the built-in scenario B if there is one; otherwise creates synthetic
        replacements for exactly the documents the agent reported as a problem. Returns False if nothing was added.
        """
        import shutil

        from .practice_data import replace_problem_documents

        if self.state is not State.NEEDS_HUMAN or (self.run.get("needs_human") or {}).get("kind") != "documents":
            return False
        ref = self.run["notice"]["student_ref"]
        src = self.s.renewed / ref
        if src.exists():
            added = []
            for f in src.glob("*.pdf"):
                shutil.copy(f, self.s.students / ref / f.name)
                added.append(f.name)
        else:
            added = replace_problem_documents(self.s.students, self.run)
        if not added:
            return False
        self._audit(event="HUMAN_ACTION",
                    plain=f"A person added pretend up-to-date practice documents ({', '.join(sorted(added))}). I'll check everything again.")
        self.run["needs_human"] = None
        self._set_state(State.REQUIREMENTS_KNOWN, plain="Re-checking documents with the new ones.")
        return True

    # ------------------------------------------------------------------ driving time
    def jump_days(self, n: int) -> None:
        for _ in range(n):
            if self.state in TERMINAL or self.state is State.HALTED:
                break
            self.clock.advance_days(1)
            self.tick()

    def run_unattended(self, max_days: int = 120, on_day: Optional[Callable[["Agent"], None]] = None) -> State:
        """Start-to-finish with nobody touching anything. Stops only when it needs a person."""
        self.tick()
        for _ in range(max_days):
            if self.state in TERMINAL | {State.HALTED, State.NEEDS_HUMAN, State.AWAITING_APPROVAL}:
                break
            self.clock.advance_days(1)
            self.tick()
            if on_day:
                on_day(self)
        return self.state

    def summary(self) -> dict:
        r = self.run
        return {
            "run_id": r.get("run_id"),
            "state": r.get("state"),
            "today": self.clock.today().isoformat(),
            "deadline": (r.get("notice") or {}).get("deadline"),
            "days_left": self._days_left() if r.get("notice") else None,
            "reference": (r.get("submission") or {}).get("reference"),
            "portal_status": (r.get("submission") or {}).get("status"),
            "needs_human": r.get("needs_human"),
            "halted": self.ks.is_halted(),
        }
