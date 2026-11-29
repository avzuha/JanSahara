"""Convenience launcher so you can run this from the project folder without any path setup:  python stop_all.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from jansahara import stop  # noqa: E402

if __name__ == "__main__":
    from jansahara.control import kill
    n = kill(who="cli")
    print(f"STOPPED. Session revoked; {n} pending approval(s) cancelled. No further actions will run.")
    raise SystemExit(0)
