"""Kill switch / reset controls usable from the dashboard, the CLI and tests."""
from __future__ import annotations

from typing import Optional

from .config import Settings
from .policy import KillSwitch
from .store import AuditLog, Store


def _audit_latest(settings: Settings, store: Store, **fields) -> None:
    rid = store.latest_run_id()
    if rid:
        AuditLog(settings.traces_dir / f"{rid}.jsonl").append(run_id=rid, **fields)


def kill(settings: Optional[Settings] = None, who: str = "user") -> int:
    s = settings or Settings()
    store = Store(s.db_path)
    cancelled = KillSwitch(store).trigger(who)
    _audit_latest(s, store, event="KILL_SWITCH", by=who, cancelled_approvals=cancelled,
                  plain="STOP pressed. Pending approvals cancelled, session revoked, all further actions refused.")
    return cancelled


def reset_halt(settings: Optional[Settings] = None, who: str = "user") -> None:
    s = settings or Settings()
    store = Store(s.db_path)
    KillSwitch(store).reset(who)
    rid = store.latest_run_id()
    run = store.load_run(rid) if rid else None
    if run and run.get("preauth"):  # an advance permission never survives a STOP
        run["preauth"] = None
        store.save_run(run)
        _audit_latest(s, store, event="ADVANCE_PERMISSION_REVOKED",
                      plain="Your advance permission was revoked by the stop. A fresh approval will be needed.")
    _audit_latest(s, store, event="KILL_SWITCH_RESET", by=who,
                  plain="A person reset the kill switch. Any approval must be given again.")
