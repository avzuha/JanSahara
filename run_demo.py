"""One command to run JanSahara (practice mode).

    python run_demo.py                 # practice portal + dashboard in your browser
    python run_demo.py --auto          # unattended start-to-finish run in the terminal (scenario A)
    python run_demo.py --auto --scenario B --watch      # B = expired document; --watch shows the browser
    python run_demo.py --auto --http   # no browser needed (plain HTTP to the practice portal)
    python run_demo.py --auto --scenario C --fooled   # malicious notice, with a stand-in model that OBEYS hidden instructions
    python run_demo.py --kill-demo     # real submission, STOP pressed while the form is in flight, then the evidence
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

SCENARIOS = {"A": "notice_asha.pdf", "B": "notice_ravi.pdf", "C": "notice_injection.pdf",
             "D": "notice_conflict.pdf", "E": "notice_mismatch.pdf", "F": "notice_tripwire_test.pdf"}


def ensure_demo_data() -> None:
    if not (ROOT / "demo_data" / "mailbox" / "notice_asha.pdf").exists():
        subprocess.run([sys.executable, str(ROOT / "make_demo_data.py")], check=True)


def start_portal(port: int) -> subprocess.Popen:
    proc = subprocess.Popen([sys.executable, str(ROOT / "sandbox_portal" / "app.py"), str(port)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            if requests.get(f"http://127.0.0.1:{port}/health", timeout=0.5).ok:
                return proc
        except requests.RequestException:
            time.sleep(0.2)
    proc.terminate()
    sys.exit("The practice portal did not start. Is the port already in use? Try PORTAL_PORT=5002 python run_demo.py")


def auto(scenario: str, watch: bool, http: bool, port: int) -> int:
    if http:
        os.environ["JANSAHARA_BROWSER"] = "http"
    if watch:
        os.environ["JANSAHARA_HEADLESS"] = "false"
    from jansahara.agent import Agent
    from jansahara.config import Settings
    from jansahara.models import State
    from jansahara.store import AuditLog

    s = Settings()
    s.portal_port = port
    requests.post(f"http://127.0.0.1:{port}/__reset", timeout=3)
    subprocess.run([sys.executable, str(ROOT / "make_demo_data.py")], check=True, capture_output=True)
    agent = Agent(s)
    agent.store.reset_all()
    agent = Agent(s, store=agent.store)
    agent.start(SCENARIOS[scenario], preauthorise=True)
    shown = 0

    def flush(a=None):
        nonlocal shown
        for e in agent.audit.read()[shown:]:
            if e.get("plain") and e["event"] != "TOOL_START":
                print(f"[{e.get('sim_date', '')}] {e['plain']}")
        shown = len(agent.audit.read())

    print(f"JanSahara (practice mode) · model: {agent.llm.name} · browser: {agent.portal.name}")
    print("No human input from here on, except where the agent says it needs one.\n")
    end = agent.run_unattended(on_day=flush)
    flush()
    ok, n, _ = AuditLog.verify(agent.audit.path)
    print(f"\nFinal state: {end.value}   Trace: {agent.audit.path}  ({n} entries, chain {'intact' if ok else 'BROKEN'})")
    return 0 if end in (State.DONE, State.NEEDS_HUMAN) else 1


def kill_demo(http: bool, port: int) -> int:
    """Start a real practice submission in a worker process, press STOP while the form is being sent, show the evidence."""
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "JANSAHARA_STEP_DELAY": "0.2"}
    if http:
        env["JANSAHARA_BROWSER"] = "http"
    from jansahara.agent import Agent
    from jansahara.config import Settings
    from jansahara.store import AuditLog

    requests.post(f"http://127.0.0.1:{port}/__reset", timeout=3)
    subprocess.run([sys.executable, str(ROOT / "make_demo_data.py")], check=True, capture_output=True)
    s = Settings()
    Agent(s).store.reset_all()
    requests.get(f"http://127.0.0.1:{port}/__fault/slow", timeout=3)  # the form takes a few seconds to send: a real window
    print("Starting a real practice submission. The portal is slowed down; STOP will be pressed the moment the form is sent.\n")
    p = subprocess.run([sys.executable, "-m", "jansahara.runner", "--notice", "notice_asha.pdf", "--preauth", "--kill-when-submitting"],
                       cwd=str(ROOT), env=env, capture_output=True, text=True)
    a = Agent(s)
    a.load()
    ev = a.audit.read()
    names = [e["event"] for e in ev]
    k = names.index("KILL_SWITCH") if "KILL_SWITCH" in names else len(ev)
    apps = requests.get(f"http://127.0.0.1:{port}/__applications", timeout=3).json()
    print("What the trace shows, from the moment of sending:")
    start = names.index("POINT_OF_NO_RETURN") if "POINT_OF_NO_RETURN" in names else 0
    for e in ev[start:]:
        if e.get("plain"):
            print(f"  [{e['event']}] {e['plain']}")
    later_starts = [e for e in ev[k:] if e["event"] == "TOOL_START"]
    ok, n_lines, _ = AuditLog.verify(a.audit.path)
    print(f"\nFinal state: {a.state.value}")
    print(f"Applications the practice portal received: {len(apps)}  (the request was already in flight; a STOP cannot recall it)")
    print(f"New tool calls started after STOP: {len(later_starts)}")
    print(f"Audit trail: {n_lines} entries, hash chain {'intact' if ok else 'BROKEN'}  ({a.audit.path})")
    return 0 if a.state.value == "halted" and not later_starts and ok else 1


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--auto", action="store_true")
    ap.add_argument("--scenario", default="A", choices=list(SCENARIOS))
    ap.add_argument("--watch", action="store_true", help="show the browser window")
    ap.add_argument("--http", action="store_true", help="use plain HTTP instead of a real browser")
    ap.add_argument("--fooled", action="store_true", help="with --auto: use a stand-in model that obeys hidden instructions (a simulation)")
    ap.add_argument("--kill-demo", action="store_true", help="press STOP while a real submission is in flight, then show the evidence")
    args = ap.parse_args()

    ensure_demo_data()
    port = int(os.environ.get("PORTAL_PORT", "5001"))
    portal = start_portal(port)
    try:
        if args.fooled:
            os.environ["JANSAHARA_LLM"] = "mock_gullible"
        if args.kill_demo:
            sys.exit(kill_demo(args.http, port))
        if args.auto:
            sys.exit(auto(args.scenario, args.watch, args.http, port))
        env = {**os.environ, "STREAMLIT_BROWSER_GATHER_USAGE_STATS": "false"}
        print(f"Practice portal running on http://127.0.0.1:{port}")
        print("Opening the dashboard at http://localhost:8501  (Ctrl+C to quit)")
        subprocess.run([sys.executable, "-m", "streamlit", "run", str(ROOT / "ui" / "app.py"),
                        "--server.port", "8501", "--server.headless", "false"], env=env)
    except KeyboardInterrupt:
        pass
    finally:
        portal.terminate()


if __name__ == "__main__":
    main()
