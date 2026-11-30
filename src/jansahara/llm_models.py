"""List the model names the configured provider offers, so you can pick a valid LLM_MODEL / GEMINI_MODEL.

    python list_llm_models.py

Works for Groq, Ollama and other OpenAI-compatible servers (and hands over to the Gemini lister for Gemini).
It only lists names; it sends no documents.
"""
from __future__ import annotations

import sys

from .config import Settings
from .llm import LLMError, OpenAICompatLLM

SKIP = ("whisper", "tts", "guard", "embed", "speech", "rerank", "moderation", "image")


def pick(names: list[str]) -> str:
    chat = [n for n in names if not any(w in n.lower() for w in SKIP)] or names
    for wanted in ("70b", "8b", "3b", "llama"):
        for n in chat:
            if wanted in n.lower():
                return n
    return chat[0]


def main(argv: list[str] | None = None, llm: OpenAICompatLLM | None = None) -> int:
    s = Settings()
    if llm is None:
        if s.llm_mode == "gemini":
            from . import gemini_models
            return gemini_models.main(argv)
        if s.llm_mode not in ("groq", "ollama", "openai_compat"):
            print("Set JANSAHARA_LLM in .env to gemini, groq or ollama first (it is 'mock' now, which has no models to list).")
            return 2
        try:
            llm = OpenAICompatLLM.from_settings(s)
        except LLMError as e:
            print(e)
            return 2
    import requests

    try:
        r = requests.get(f"{llm._base}/models", headers=llm._headers(), timeout=min(llm._timeout_s, 30))
    except requests.exceptions.ConnectionError:
        print(f"I can't reach {llm._base}.\nIf you use Ollama, start it first (open the Ollama app, or run:  ollama serve ), then try again.")
        return 1
    except requests.exceptions.Timeout:
        print(f"{llm._base} did not answer in time. Check your internet and try again.")
        return 1
    if r.status_code in (401, 403):
        print("The API key was rejected. Check GROQ_API_KEY / LLM_API_KEY in .env (no quotes, no spaces).")
        return 1
    if r.status_code != 200:
        print(f"The server answered with an error ({r.status_code}): {r.text[:200]}")
        return 1
    try:
        names = sorted(str(m["id"]) for m in r.json()["data"])
    except (ValueError, KeyError, TypeError):
        print("The server's answer was not a model list I understand:\n" + r.text[:200])
        return 1
    if not names:
        print("No models found." + ("\nFor Ollama, download one first, for example:  ollama pull llama3.2" if llm.provider == "ollama" else ""))
        return 1
    print(f"Models available from {llm.provider} ({len(names)}):\n")
    for n in names:
        print(f"  {n}")
    cur = llm._model
    print(f"\nYour .env currently uses: {cur}")
    if cur in names:
        print("That name IS in the list, so the model name is fine.")
    else:
        print(f"That name is NOT in the list. Edit .env and set, for example:\n\n  LLM_MODEL={pick(names)}\n\n(no quotes, no spaces)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
