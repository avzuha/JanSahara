"""Convenience launcher so you can run this from the project folder without any path setup:  python list_llm_models.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from jansahara import llm_models  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(llm_models.main())
