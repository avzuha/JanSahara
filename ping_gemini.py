"""Convenience launcher so you can run this from the project folder without any path setup:  python ping_gemini.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from jansahara import gemini_ping  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(gemini_ping.main())
