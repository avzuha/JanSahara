"""One tiny call to the configured real model, timed, with the exact problem printed if it fails.

    python ping_llm.py            # one call
    python ping_llm.py --repeat 3
"""
from __future__ import annotations

import argparse
import sys
import time

from .config import Settings
from .gemini_ping import ADVICE
from .llm import LLMError, RemoteLLM, classify_error, make_llm

ADVICE = {**ADVICE, "unreachable": "Nothing answered at that address. For Ollama: open the Ollama app (or run  ollama serve ) and make sure "
                                   "you downloaded a model (ollama pull llama3.2). For Groq: check your internet connection."}


def main(argv: list[str] | None = None, llm: RemoteLLM | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeat", type=int, default=1)
    args = ap.parse_args(argv)
    s = Settings()
    if llm is None:
        if s.llm_mode in ("mock", "mock_gullible"):
            print("JANSAHARA_LLM is 'mock' in .env, which needs no model. Set it to ollama, groq or gemini to test a real one.")
            return 2
        try:
            llm = make_llm(s)
        except LLMError as e:
            print(e)
            return 2
    print(f"Provider/model: {llm.name} | timeout: {llm._timeout_s:.0f}s | python {sys.version.split()[0]}\n")
    for i in range(1, args.repeat + 1):
        t0 = time.time()
        try:
            text = (llm._call_api('Reply with exactly this JSON: {"ok": true}') or "").strip()
            dt = time.time() - t0
            if not text:
                print(f"Call {i}: answered in {dt:.1f}s but the answer was EMPTY. Try again; if it repeats, send me this line.")
                return 1
            print(f"Call {i}: OK in {dt:.1f}s -> {text[:60]}")
        except Exception as e:
            kind, _ = classify_error(e)
            msg = llm._redact(f"{type(e).__name__}: {e}")
            print(f"Call {i}: FAILED after {time.time() - t0:.1f}s  [{kind}]\n  {msg[:400]}\n\nWhat this usually means: {ADVICE[kind]}")
            return 1
    print("\nThis model works from this computer. Next:  python check_llm.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
