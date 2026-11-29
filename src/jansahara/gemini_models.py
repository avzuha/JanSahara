"""Show which Gemini models YOUR key can use, so you can pick a valid GEMINI_MODEL.

    python list_gemini_models.py            # models that can generate text
    python list_gemini_models.py --all      # everything the key can see

It only lists model names. It sends no documents and costs nothing.
"""
from __future__ import annotations

import argparse
import sys

from .config import Settings


def model_rows(models, show_all: bool = False) -> list[tuple[str, str]]:
    """(name, note) for each model. Names are shown without the 'models/' prefix."""
    rows = []
    for m in models:
        name = str(getattr(m, "name", "")).removeprefix("models/")
        actions = list(getattr(m, "supported_actions", None) or getattr(m, "supported_generation_methods", None) or [])
        can_text = (not actions) or any("generatecontent" in str(a).lower() for a in actions)
        if name and (show_all or can_text):
            rows.append((name, str(getattr(m, "display_name", "") or "")))
    return sorted(rows)


def main(argv: list[str] | None = None, client=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true", help="show every model, not only those that can generate text")
    args = ap.parse_args(argv)
    s = Settings()
    if client is None:
        if not s.gemini_api_key:
            print("No GEMINI_API_KEY found. Put it in .env (a line like  GEMINI_API_KEY=your_key_here  with no spaces or quotes), then try again.")
            return 2
        try:
            from google import genai  # type: ignore
        except ImportError:
            print("The Gemini package is missing. Run:  python -m pip install google-genai")
            return 2
        client = genai.Client(api_key=s.gemini_api_key)
    try:
        rows = model_rows(list(client.models.list()), args.all)
    except Exception as e:  # network, bad key, ...
        code = getattr(e, "code", None)
        if code in (401, 403) or "api key" in str(e).lower():
            print("Google rejected the API key. Check GEMINI_API_KEY in .env (no quotes, no spaces; copy it again from AI Studio).")
        else:
            print(f"Could not list models: {str(e)[:200]}\nCheck your internet connection and your key, then try again.")
        return 1
    if not rows:
        print("The service returned no models for this key.")
        return 1
    names = [n for n, _ in rows]
    print(f"Models your key can use ({len(rows)}):\n")
    for n, d in rows:
        print(f"  {n}" + (f"   ({d})" if d else ""))
    cur = s.gemini_model
    print(f"\nYour .env currently says GEMINI_MODEL={cur}")
    if cur in names:
        print("That name IS in the list above, so the model name is fine. If it still fails, the cause is something else; send me the exact error text.")
    else:
        pick = next((n for n in names if "flash" in n and "lite" not in n and "preview" not in n and "image" not in n), names[0])
        print(f"That name is NOT in the list. Edit .env and set, for example:\n\n  GEMINI_MODEL={pick}\n\n(no quotes, no spaces)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
