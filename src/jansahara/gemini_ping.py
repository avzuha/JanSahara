"""One tiny Gemini call, timed, with the exact problem printed if it fails.

    python ping_gemini.py              # one call
    python ping_gemini.py --repeat 3   # three calls, to see whether it is slow or just flaky
    python ping_gemini.py --timeout 120

Use this BEFORE the longer check. It sends no documents and uses one request.
"""
from __future__ import annotations

import argparse
import sys
import time

from .config import Settings
from .llm import classify_error

ADVICE = {
    "timeout": "No answer in time. Usually the network: try again, turn off a VPN or proxy, and check you can open "
               "https://generativelanguage.googleapis.com in a browser. If it is only slow, set GEMINI_TIMEOUT_SECONDS=120 in .env.",
    "rate_limited": "You hit the free tier's rate or quota limit. Wait a minute and try again. For the long check use  python check_gemini.py --pause 8",
    "service_unavailable": "Google's side is overloaded (503). Try again in a few minutes.",
    "bad_key": "The key was rejected. Check GEMINI_API_KEY in .env (no quotes, no spaces) or make a new key in AI Studio.",
    "model_not_found": "That model name is not available to this key. Run  python list_gemini_models.py",
    "bad_request": "Google rejected the request itself. Send me the full message above.",
    "unknown": "Unclear cause. Send me the full message above.",
}


def _redact(text: str, key: str) -> str:
    return text.replace(key, "[key hidden]") if key else text


def main(argv: list[str] | None = None, client=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--timeout", type=float, default=None, help="seconds (default: GEMINI_TIMEOUT_SECONDS, else 60)")
    args = ap.parse_args(argv)
    s = Settings()
    timeout = args.timeout or s.gemini_timeout
    if client is None:
        if not s.gemini_api_key:
            print("No GEMINI_API_KEY found. Put it in .env (GEMINI_API_KEY=your_key_here, no quotes or spaces) and try again.")
            return 2
        try:
            from google import genai  # type: ignore
        except ImportError:
            print("The Gemini package is missing. Run:  python -m pip install google-genai")
            return 2
        try:
            client = genai.Client(api_key=s.gemini_api_key, http_options={"timeout": int(timeout * 1000)})
        except Exception:
            client = genai.Client(api_key=s.gemini_api_key)
    try:
        from importlib.metadata import version
        sdk = version("google-genai")
    except Exception:
        sdk = "unknown"
    print(f"Model: {s.gemini_model} | timeout: {timeout:.0f}s | python {sys.version.split()[0]} | google-genai {sdk}\n")
    for i in range(1, args.repeat + 1):
        t0 = time.time()
        try:
            resp = client.models.generate_content(
                model=s.gemini_model, contents='Reply with exactly this JSON: {"ok": true}',
                config={"response_mime_type": "application/json", "temperature": 0, "max_output_tokens": 4096})
            dt = time.time() - t0
            text = (getattr(resp, "text", None) or "").strip()
            if not text:
                print(f"Call {i}: the service answered in {dt:.1f}s but the answer was EMPTY. Try again; if it repeats, send me this line.")
                return 1
            print(f"Call {i}: OK in {dt:.1f}s -> {text[:60]}")
        except Exception as e:
            dt = time.time() - t0
            kind, _ = classify_error(e)
            msg = _redact(f"{type(e).__name__}: {e}", s.gemini_api_key)
            print(f"Call {i}: FAILED after {dt:.1f}s  [{kind}]\n  {msg[:400]}\n\nWhat this usually means: {ADVICE[kind]}")
            return 1
    print("\nGemini works from this computer. Next:  python check_gemini.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
