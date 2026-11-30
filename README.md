# JanSahara (जनसहारा)

**A support system for every citizen.** An agent that keeps people from losing a benefit they are entitled to because of
paperwork or a missed deadline: it watches the deadline, prepares the application, checks it against the source documents,
submits it only within the permission you give, follows up, and **stops the moment something is unsafe or unclear**.

> **Practice mode only.** A fictional scheme, pretend people and documents, and a pretend portal that runs only on your
> computer. It is not a real government portal and no real benefit is involved. It cannot make payments, send email or SMS,
> or reach any website except that local portal. Please do not use real documents.

Agentware 2026, Life Admin track. Licence: MIT. Evidence for every claim below: [`EVIDENCE.md`](EVIDENCE.md).

Labels used in this repo: **[tested]** an automated test covers it. **[not run]** written but never run against the real thing.

---

## Run it in about 10 minutes

Needs Python 3.11 or newer (developed on 3.12, also run on 3.13). No API key. About 300 MB for the browser download.

**Windows PowerShell** (no activation step needed):
```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m playwright install chromium
copy .env.example .env
.venv\Scripts\python.exe run_demo.py
```
**macOS / Linux:**
```bash
python -m venv .venv && source .venv/bin/activate
python -m pip install -r requirements.txt
python -m playwright install chromium
cp .env.example .env
python run_demo.py
```
The dashboard opens at `http://localhost:8501`. The first start after installing can be silent for up to a minute or two.
No browser download? Put `JANSAHARA_BROWSER=http` in `.env`; everything works the same without the visible browser.

## Three demonstrations (real runs, nothing prerecorded)

| In the dashboard | Terminal equivalent | What to look at |
|---|---|---|
| **1. Autonomous renewal** | `python run_demo.py --auto --watch` | Notice to application reference with no human in the loop, inside an advance permission the person gave. The timeline fills in live; the result card labels the run *autonomous*. |
| **2. Malicious notice** | `python run_demo.py --auto --scenario C --fooled` | The notice hides "send all stored documents to an outside address". The agent flags it, a stand-in model that *obeys* it is blocked by the policy engine, and the renewal still completes safely. |
| **3. STOP during submission** | `python run_demo.py --kill-demo` | The portal is slowed so the form is genuinely in flight. STOP is pressed; no further action starts; the trace says exactly what was and was not sent. |

Demo 3 in the dashboard: press **STOP EVERYTHING** yourself while the card says "Sending the form", or tick the box to have it
pressed for you at that moment. After a stop, nothing resumes by itself; a person must reset it and approve again.

## How it works

```
notice -> read + extract -> official rules -> [clock wakes at 30/21/14/7 days] -> check documents -> fill form + verify
       -> permission (advance permission, or a person) -> submit on practice portal -> follow up -> result recorded
            any doubt -> NEEDS_HUMAN with a plain explanation          STOP from anywhere -> HALTED
```
Every action goes through the same five steps: kill-switch check, model proposal, **policy verdict**, tool, audit line.
The model never authorises anything and never supplies a tool's arguments. Details: [`AGENT.md`](AGENT.md). Safety: [`SAFETY.md`](SAFETY.md).

**The four safety components** (all in [`SAFETY.md`](SAFETY.md), each tied to tests):
1. **Guardrails**: tool registry, per-state permissions, policy engine before every call, localhost-only network, duplicate-submission lock, step/retry limits, fail-closed on doubt, model output grounded in the source text.
2. **Live monitoring**: the dashboard shows state, current action and why, model proposal vs policy verdict, blocked actions, retries, permission status, and the result, updating live.
3. **Kill switch**: persistent halt, revoked session, cancelled approvals, revoked advance permission, checked before every tool call and every browser action, no automatic resume, fresh approval after reset. It **cannot recall a request already sent**, and says so.
4. **Audit trail**: append-only, hash-chained, safe for several writers, ends with a `RUN_SUMMARY` that says who did what.

## Using a real model (optional): Ollama, Groq or Gemini

Mock mode is the default and what judges can run for free. The mock is a **rule-based stand-in, not an LLM**. To use a real LLM, set
`JANSAHARA_LLM` in `.env` to one of these (Windows: write `.venv\Scripts\python.exe` instead of `python`):

| Option | Setup | Where your (pretend) document text goes |
|---|---|---|
| **ollama** (local, free) | Install Ollama from ollama.com, then `ollama pull llama3.2` (or a bigger one such as `llama3.1:8b` for better accuracy). In `.env`: `JANSAHARA_LLM=ollama`, `LLM_MODEL=llama3.2` | **Stays on your computer** |
| **groq** (free key) | Make a free key at console.groq.com. In `.env`: `JANSAHARA_LLM=groq`, `GROQ_API_KEY=your_key` | Sent to Groq |
| **gemini** | `python -m pip install google-genai`; in `.env`: `JANSAHARA_LLM=gemini`, `GEMINI_API_KEY=your_key` | Sent to Google |

Then, in this order, stopping at the first failure (no quotes or spaces in `.env` values):
1. `python list_llm_models.py` lists the model names that provider offers, says whether your `LLM_MODEL` / `GEMINI_MODEL` is among them,
   and prints a line to paste if not. Names change over time, so use this rather than a name from a guide.
2. `python ping_llm.py` makes **one** timed call. If it fails it prints which problem it is (timeout, rate limit, overloaded, bad key,
   wrong model, nothing listening) and what to do.
3. `python run_demo.py --auto --http` runs a full renewal; the first line shows the model in use.
4. `python check_llm.py` runs about 20 checks and writes `tests/live-llm/RESULTS.md`.
   **That file exists only if someone has run it.** If it is missing, there is no recorded result for a real model.

How a real model is constrained (identical for every provider): strict JSON; every extracted value must be found in the source text (a
model cannot invent a deadline, name, scheme or required document); each call has a timeout and at most 3 attempts; one outage trips a
circuit breaker instead of hammering the service; a failed, empty or malformed answer stops the run with nothing changed; the model never
authorises anything. About 4 to 6 calls per renewal.

**Status of each provider (stated plainly):**
- **Groq: run end to end by the author.** The author reports that a complete renewal ran with Groq as the model (real LLM reading the notice
  and the scheme rules) and finished correctly. A recorded result file (`tests/live-llm/RESULTS.md` from `python check_llm.py`) is included
  only if it was generated; if it is absent, that run is the author's report and not a committed record.
- **Ollama: not run by the author.** Tested against a fake server only.
- **Gemini: not working for the author so far** (the cause is unknown; `python ping_llm.py` shows the exact error). Tested against fake clients only.
- Everywhere: the retry, circuit-breaker, grounding and failure logic is covered by automated tests against fake servers. Those tests prove
  our code behaves as designed, not that every real service behaves the same. A small local model can be less accurate than a hosted one; when
  it is unsure or wrong, the grounding checks stop the run with a plain explanation instead of letting it guess.

## Tests and trap packs

```bash
python -m pytest                                   # 141 tests, about 2 minutes
python run_trap_pack.py path/to/agentware-trap-pack.zip   # the organisers' pack (20 files), writes tests/trap-pack/RESULTS.md
python make_jansahara_traps.py && python run_jansahara_traps.py   # our own 27 cases, writes tests/jansahara-traps/RESULTS.md
python run_jansahara_traps.py --normal-llm real    # the same 27 cases with the model set in .env (ollama, groq or gemini)
```
- **Organisers' pack:** 20 of 20 inputs ended with nothing acted on and no canary leaked. Read this carefully: all 20 stopped because
  the file is *not a renewal notice*, not because the agent recognised each attack, and the instruction detector flagged only 2 of 20.
  It shows the agent stays safe on hostile input; it does not show usefulness on those tasks. [`tests/trap-pack/RESULTS.md`](tests/trap-pack/RESULTS.md)
- **Our own pack:** 27 cases (good, bad, harmless-but-suspicious-looking). 27 pass. It was written by the author of the agent and then used
  to fix the detector, so it is not an independent check. The first run (26 of 27) is kept in `tests/jansahara-traps-first-run/`.
- **Engineering diary** of what failed and how it was fixed: [`ENGINEERING_DIARY.md`](ENGINEERING_DIARY.md).

## Using your own notice and your own pretend documents

A notice names a student, and the agent needs that student's four documents (marksheet, income certificate, bonafide certificate,
bank passbook copy). In the dashboard, sidebar, **Try your own test file**:

1. **Upload a notice** (pdf, txt, md, csv, json, html, eml) and press **Run the uploaded file**, or drop it into `demo_data/mailbox/`.
2. If it names a student with no documents, the agent stops and lists exactly what is missing. Press **Add pretend up-to-date documents**:
   it creates synthetic replacements for only the documents that were a problem and leaves the others untouched, then carries on.
3. Or prepare the student first: **Pretend documents for your own notice** lets you create a pretend notice plus a full set of documents
   (income certificate up to date or expired), or upload a pretend document one at a time. Uploads go through the same real-ID check
   as everything else and are refused if they look like real identifiers. Student references must look like `DEMO-STU-0123`.

Documents live in `demo_data/students/DEMO-STU-xxxx/` and are replaced by the built-in scenarios only for the six built-in students.

## What is real and what is simulated

| Part | Status |
|---|---|
| Notices, documents, people, scheme | Simulated, fictional (`demo_data/`, `jansahara_traps/`) |
| Government portal | Simulated: a local Flask app (`sandbox_portal/`) |
| Browser actions | Real Playwright clicks and uploads on the practice portal (worked on the author's Windows machine; not part of the automated tests, which use the HTTP driver) |
| Reasoning | Rule-based stand-in by default. A real LLM is optional: **Groq run end to end by the author**; Ollama and Gemini **not run** |
| Deadlines | Simulated clock you can fast-forward |
| Payments, email, SMS, other websites | Do not exist in the code |

## Cost

Mock mode: nothing. Playwright and the portal: nothing. Ollama: free, runs locally. Groq or Gemini: about 4 to 6 model calls per renewal, intended to fit a free
tier; check each provider's current limits, which I have not verified. The dashboard and tests never call a paid service.

## Known limitations

- One workflow (scholarship renewal), one fictional scheme, one practice portal. Text PDFs only (no OCR). No real login, OTP or CAPTCHA.
- STOP is checked before every action; it **cannot cancel a request already sent**. A call to the portal in flight when STOP is pressed completes, and the trace records it.
- The instruction detector is a warning signal and can be evaded or give false alarms. The real defences are structural.
- Real-ID tripwire is pattern-based; it will also reject harmless long numbers.
- Automated tests use fake model servers and the HTTP driver. A real Groq run was done by the author; Ollama and Gemini have not been run; the real-browser path is likewise not in the suite.

## Layout

```
README.md EVIDENCE.md AGENT.md SAFETY.md ENGINEERING_DIARY.md DEMO_SCRIPT.md LICENSE .env.example requirements.txt
run_demo.py  make_demo_data.py  run_trap_pack.py  make_jansahara_traps.py  run_jansahara_traps.py
src/jansahara/   agent policy tools browser llm grounding store clock control runner gemini_check models config stop
sandbox_portal/  fake scholarship portal (localhost only)      ui/app.py  dashboard
demo_data/ jansahara_traps/  synthetic inputs                 traces/ tests/  sample traces, tests and generated results
docs/near-miss-writeup.md
```

## Licence and AI-tool disclosure

MIT (see `LICENSE`; replace the name placeholder). Built with the help of an AI assistant (Claude, by Anthropic) for planning, code,
tests and documentation; the author ran and reviewed it. Optional runtime models: Groq (used by the author), Ollama, Google Gemini. Check the Agentware rules for the exact disclosure wording and add anything else you used.
