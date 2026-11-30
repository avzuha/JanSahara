# My kill switch passed its test. The test never pressed the switch.

*A small engineering lesson from building an agent for a hackathon. Built with an AI coding assistant (Claude); the experiments below were run on the real code. Author: edit to match your voice, and add what you saw yourself.*

I was building JanSahara, an agent that helps people renew a benefit before a deadline: it reads the notice, checks the documents,
fills the form and submits it to a (fictional, local) portal. The hackathon rewarded a proper kill switch, so I built one: a persistent
halt flag, a revoked session, cancelled approvals, and a check before every tool call and every browser action. I wrote a test for it.
It passed. I believed it.

## The test that proved less than I thought

The test was called "kill switch stops mid-form and nothing is sent". Reading it again, I had wrapped the portal's submit function so
that the STOP was triggered *just before* calling the real one. It proved that the guard refuses to act once STOP is set. It did not prove that
STOP interrupts a run that is already in progress. Those are different claims, and my docs made the second one.

So I rebuilt the test properly. The agent now runs in its own process (which the dashboard needed anyway, so the screen stays live), the
practice portal can be told to respond slowly, and STOP is pressed from a *different* process while the agent is genuinely in the middle of
submitting. That created two real windows: STOP while the form page is loading, and STOP while the form is already on its way.

## What the honest version showed

**STOP before the form is sent:** nothing reaches the portal, the duplicate lock is not taken, no "point of no return" is recorded.

**STOP after the form is sent:** the portal receives it anyway. One application, exactly. The agent cannot recall a request that has left
the building. What it can do is stop everything that has not started, and tell the truth: the trace shows the moment of no return, then
the STOP, then the reference number the portal returned, and no tool call starts after the STOP. I rewrote the docs to say that plainly
instead of implying a kill switch can undo what it cannot.

## The bug the better test went looking for

Writing the requirement "after a reset, the agent needs a fresh approval" made me ask what *approval* meant for a run that had been given
an advance permission (the user approves one renewal in advance so it can run unattended). STOP cancelled approvals that already existed.
But a standing permission would simply mint a new one.

I did not want to assert that, so I put the old behaviour back in a scratch copy and ran it: press STOP early in the run, reset, and let it
carry on.

```
old code: state = done | applications sent = 1     (nobody approved anything after the reset)
new code: state = awaiting_approval | applications sent = 0
```

The old agent finished the renewal by itself after the human had pressed STOP. The fix is two lines: STOP and reset both revoke the
advance permission. The regression test fails on the old code and passes on the new.

## A smaller one: retries that multiply

While testing how the real-model integration behaves when the service is down, a test that expected three attempts saw six model calls. The
planning call and the extraction call each retried three times, so a failing service was hit twice as hard as I intended. I added a
circuit breaker. The breaker then hid the useful error ("check your model name") behind a vaguer one, and three tests failed, so it now
keeps the original reason. The retry and breaker logic is tested with fake clients and servers; I have not forced real outages. I later ran a full renewal against Groq and it worked, but Gemini kept failing for me for a reason I never pinned down, and I have said so in the README.

## What I take from it

1. **Name what your test actually does.** "STOP mid-form" and "the guard refuses after STOP" are different tests.
2. **Run your new test against the old code.** A test that cannot fail on the broken version is decoration. Two of mine failed against the old code, which is the only reason I trust them.
3. **A kill switch has a boundary. Say where it is.** Mine stops everything that has not started. It cannot recall a request in flight, and the audit trail records that moment so nobody has to guess.
4. **Standing permissions are the quiet hole.** Cancel the approvals that exist, and also revoke the ones that could be created.

What is still imperfect: a request in flight still completes; the instruction detector is a heuristic that can be evaded (the structural
defences are what hold); and only one real model provider (Groq) has been exercised end to end by me; Ollama and Gemini have not. The full list of what failed, and how each thing was found,
is in the project's `ENGINEERING_DIARY.md`.
