"""Emergency stop from the command line:  python stop_all.py"""
from .control import kill

if __name__ == "__main__":
    n = kill(who="cli")
    print(f"STOPPED. Session revoked; {n} pending approval(s) cancelled. No further actions will run.")
