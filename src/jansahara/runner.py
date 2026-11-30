"""Background worker: runs one agent until it needs a person.

The dashboard starts this as a separate process so that (a) the screen stays live while the agent works and
(b) the STOP button, which runs in the dashboard process, really does stop an agent that is mid-run.

    python -m jansahara.runner --notice notice_asha.pdf --preauth --pace 0.3
    python -m jansahara.runner --resume
    python -m jansahara.runner --notice notice_asha.pdf --preauth --kill-when-submitting   # automated STOP demo
"""
from __future__ import annotations

import argparse
import threading
import time

from . import control
from .agent import Agent
from .config import Settings
from .llm import LLMError


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--notice")
    ap.add_argument("--preauth", action="store_true", help="act within an advance permission (autonomous run)")
    ap.add_argument("--resume", action="store_true", help="continue the latest run (e.g. after an approval)")
    ap.add_argument("--pace", type=float, default=0.0, help="seconds to wait per simulated day (so people can watch)")
    ap.add_argument("--kill-when-submitting", action="store_true",
                    help="demo helper: press STOP automatically the moment the form is being sent")
    args = ap.parse_args(argv)

    s = Settings()
    try:
        agent = Agent(s)
    except LLMError as e:
        print(f"Could not start: {e}")
        return 2
    if args.resume:
        if not agent.load():
            print("Nothing to resume.")
            return 2
    else:
        if not args.notice:
            ap.error("--notice is required unless --resume is used")
        agent.start(args.notice, preauthorise=args.preauth)

    done = threading.Event()
    if args.kill_when_submitting:
        def watch() -> None:
            while not done.is_set():
                if any(e["event"] == "POINT_OF_NO_RETURN" for e in agent.audit.read()):
                    control.kill(s, who="demo-auto")
                    return
                time.sleep(0.05)
        threading.Thread(target=watch, daemon=True).start()

    agent.store.kv_set("worker_running", "1")
    try:
        end = agent.run_unattended(on_day=(lambda a: time.sleep(args.pace)) if args.pace else None)
    finally:
        done.set()
        agent.store.kv_set("worker_running", "0")
    print(f"final state: {end.value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
