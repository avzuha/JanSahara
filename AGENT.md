# AGENT.md: JanSahara

[tested] = covered by an automated test. [not run] = written but not run against the real thing.

## Job
Keep a citizen's entitlement (a scholarship renewal, in practice mode) from lapsing, by carrying the task from the first
trigger to a recorded outcome. One workflow, done end to end.

**Trigger:** a renewal notice arrives, then the simulated clock reaches milestone dates. **Result:** an application on the practice
portal, a reference number, the status followed to a decision, and a closing `RUN_SUMMARY` in the audit trail.

## Models and tools

| Piece | Choice | Why |
|---|---|---|
| Language | Python 3.11+ | Solo build; strong PDF and browser libraries |
| Reasoning | **Mock** (default, rule-based, not an LLM) [tested]; **Ollama** (local), **Groq** or any OpenAI-compatible server, or **Gemini** (optional) [fake-server and fake-client tests; **Groq run end to end by the author**; Ollama and Gemini not run] | Judges can run everything free. The model name is recorded in every trace |
| Control | Hand-written state machine, `agent.py` [tested] | Rules live in code, not in prompts |
| Validation | `pydantic` schemas + `grounding.py` | Model output must match a schema **and** be found in the source text |
| PDF | `pypdf` | Text PDFs only |
| Browser | Playwright Chromium (worked on the author's machine; not in automated tests) and an HTTP driver [tested] | Real clicks on the practice portal; both call the kill-switch guard before every action |
| Practice portal | Flask [tested], with fault switches (500s, renamed fields, slow form, slow submit, stuck status) | A fake site we control, so failures can be rehearsed |
| State / audit | SQLite; hash-chained JSONL with a cross-process lock [tested] | Zero setup; tamper-evident; dashboard and worker can both write |
| Dashboard | Streamlit [rendering tested with Streamlit's harness] | Live view; the agent runs in a **separate worker process** (`runner.py`) so STOP works mid-run |
| Tests | pytest, 141 tests | See `EVIDENCE.md` |
| AI assistants used | Claude (Anthropic, free tier): code, tests, docs(customized trap packs) | Disclosed as the rules require; add anything else you used |

## The loop

```
IDLE > NOTICE_RECEIVED > EXTRACTED > REQUIREMENTS_KNOWN > DOCS_CHECKED > DRAFT_READY > (AWAITING_APPROVAL) > SUBMITTING
     > SUBMITTED > TRACKING > DONE        side exits: NEEDS_HUMAN, HALTED, EXPIRED, REJECTED
```
Every action goes through `Agent._act`:
1. kill-switch and session check;
2. the model **proposes** a tool (it cannot supply arguments);
3. the policy engine returns ALLOW, NEEDS_APPROVAL or DENY (it also re-checks any different tool the model proposed);
4. the tool runs, with arguments built by code;
5. audit line written, state saved, so a crash resumes and never repeats a completed step.

A proposal that differs from the plan is logged (`MODEL_PROPOSAL_BLOCKED` or `_OVERRIDDEN`) and the planned step runs instead.

## Nothing is invented (grounding) [tested]
After the model reads a notice, every value must be found in the notice text itself (student reference, name, scheme, deadline, notice
date; dates may be reformatted but not invented). After it reads the scheme rules, the required-document list must match the list in
the rules exactly, and each document's "must be valid on the deadline" flag must agree with the rule text. Otherwise: `NEEDS_HUMAN`
with the reason. These checks run for every model, including the mock.

## Entitlement Continuity Engine

| Days before the deadline | What the agent does on its own |
|---|---|
| notice day | Reads notice, extracts fields, learns the rules |
| 30 | Re-reads the official rules; stops if they changed |
| 21 | Checks every document is present and valid on the deadline |
| 14 | Fills the form, verifies each field against its source document, cross-checks names and references |
| 7 | If still waiting on a person, sends an urgent reminder |
| after submit | One status check per day; escalates after 3 unchanged checks |
| past deadline | Marks EXPIRED and alerts |

(Configurable examples, not real government deadlines.)

## Tools: the complete list

| Tool | Risk | Approval | Notes |
|---|---|---|---|
| `read_notice` | read | no | Only inside `demo_data/mailbox/`; real-ID tripwire; PDF, text, email, HTML, CSV, JSON, Markdown |
| `extract_fields` | read | no | Untrusted text; grounded |
| `lookup_scheme_rules` | read | no | Local fictional scheme file; grounded |
| `check_documents` | read | no | Present / missing / expired; scans for hidden instructions |
| `fill_draft` | draft | no | Cross-checks names and references; records where each field came from |
| `open_portal_page` | browse | no | localhost only; checks the form layout |
| `submit_application` | **irreversible** | **yes** | One-time token bound to the exact draft, or an advance permission |
| `check_status` | read | no | Practice portal |
| `schedule_followup`, `notify_user` | draft | no | Own database and dashboard only; nothing is emailed or texted |

**Absent on purpose:** payments, email/SMS sending, editing personal information, general web access.

## Autonomous vs human-approved (stated plainly)
- Everything up to the draft needs no human. There is **no artificial checkpoint** on ordinary safe steps.
- Submitting is irreversible, so it needs permission: either a person presses Approve (`human_approved`), or the person gave an
  **advance permission** before the run (`autonomous`): one renewal, of one named scheme, on the practice portal.
- An advance permission never covers anything unusual (a flagged draft is refused even with it) and **is revoked by STOP**.
- The audit trail labels it: the `APPROVAL` event carries `autonomy`, and `RUN_SUMMARY` states who did what and counts the human touchpoints.

## Failure handling [tested]

| Situation | Behaviour |
|---|---|
| Model API error (429/503/timeout) | At most 3 attempts with backoff, each logged (`LLM_RETRY`); then stop, nothing changed |
| Permanent error (bad key, unknown model) | No retry; says which `.env` setting to fix |
| One outage, several steps | Circuit breaker: later steps do not call the service again for a while |
| Empty, truncated or wrongly shaped model answer | Rejected; stop; nothing advances |
| Model invents or drops a fact | Grounding check; `NEEDS_HUMAN` |
| Portal 5xx / network | Up to 3 retries (`RETRY` events), then stop and release the duplicate lock |
| Portal form changed | Stop; never guess |
| Two deadlines, unknown scheme, missing/expired document, name mismatch, real-looking ID | Stop with a plain explanation |
| Same notice twice | Idempotency lock; the portal also answers 409 |
| STOP | Nothing new starts; see `SAFETY.md` |
| Anything unexpected | Fail closed: `NEEDS_HUMAN` |

## Reading a trace
`traces/<run>.jsonl`: one line per event (`ts`, `sim_date`, `event`, `state`, `tool`, `input_source`, `model_proposal`, `verdict`,
`rule`, `result` summary, `approval_id`, `plain`, `prev_hash`, `hash`). Key events: `RUN_STARTED`, `PREAUTHORISED`, `MODEL_CALL`,
`TOOL_START`/`TOOL_OK`/`TOOL_FAILED`, `MODEL_PROPOSAL_BLOCKED`, `POLICY_DENIED`, `INJECTION_SUSPECTED`, `RETRY`, `LLM_RETRY`,
`LLM_ERROR`, `APPROVAL`, `POINT_OF_NO_RETURN`, `KILL_SWITCH`, `ADVANCE_PERMISSION_REVOKED`, `RUN_SUMMARY`. Document text is never logged.
Samples are in `traces/sample_*.jsonl`.

## Not built
Real portals, OCR, real login/OTP/CAPTCHA, payments, email/SMS, multiple schemes.
