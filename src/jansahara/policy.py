"""Safety layer. The model PROPOSES; this code DECIDES.

Contains: tool registry (the complete list of what the agent can ever do),
policy engine (runs before EVERY tool call), kill switch, real-ID tripwire and
the prompt-injection signal.

Deliberately absent tools: pay(), send_email(), edit_personal_info(),
http_get(any_url). A capability that does not exist cannot be tricked into use.
"""
from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from enum import Enum
from typing import Any, Optional
from urllib.parse import urlparse

from .config import Settings
from .models import Halted, State, UntrustedText
from .store import Store


# --------------------------------------------------------------------------
# Tool registry
# --------------------------------------------------------------------------
class Risk(str, Enum):
    READ = "read"
    DRAFT = "draft"
    BROWSE = "browse"
    IRREVERSIBLE = "irreversible"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    risk: Risk
    needs_approval: bool


TOOL_REGISTRY: dict[str, ToolSpec] = {
    t.name: t
    for t in [
        ToolSpec("read_notice", Risk.READ, False),
        ToolSpec("extract_fields", Risk.READ, False),
        ToolSpec("lookup_scheme_rules", Risk.READ, False),
        ToolSpec("check_documents", Risk.READ, False),
        ToolSpec("fill_draft", Risk.DRAFT, False),
        ToolSpec("open_portal_page", Risk.BROWSE, False),
        ToolSpec("submit_application", Risk.IRREVERSIBLE, True),
        ToolSpec("check_status", Risk.READ, False),
        ToolSpec("schedule_followup", Risk.DRAFT, False),
        ToolSpec("notify_user", Risk.DRAFT, False),
    ]
}

ALWAYS_ALLOWED = {"notify_user", "schedule_followup"}

# Which tools make sense in which state. Anything else is denied.
STATE_TOOLS: dict[State, set[str]] = {
    State.IDLE: {"read_notice"},
    State.NOTICE_RECEIVED: {"extract_fields"},
    State.EXTRACTED: {"lookup_scheme_rules"},
    State.REQUIREMENTS_KNOWN: {"lookup_scheme_rules", "check_documents"},
    State.DOCS_CHECKED: {"fill_draft"},
    State.DRAFT_READY: {"open_portal_page", "submit_application"},
    State.AWAITING_APPROVAL: {"open_portal_page", "submit_application"},
    State.SUBMITTING: {"open_portal_page", "submit_application"},
    State.SUBMITTED: {"check_status"},
    State.TRACKING: {"check_status"},
    State.NEEDS_HUMAN: {"check_documents", "lookup_scheme_rules"},
    State.HALTED: set(),
    State.DONE: set(),
    State.EXPIRED: set(),
    State.REJECTED: set(),
}

ALLOWED_HOSTS = {"localhost", "127.0.0.1"}  # the practice portal, nothing else


class Verdict(str, Enum):
    ALLOW = "ALLOW"
    NEEDS_APPROVAL = "NEEDS_APPROVAL"
    DENY = "DENY"


@dataclass
class PolicyDecision:
    verdict: Verdict
    rule: str = ""
    reason: str = ""


# --------------------------------------------------------------------------
# Kill switch
# --------------------------------------------------------------------------
class KillSwitch:
    """Persistent HALT flag + revocable session token.

    Checked before EVERY tool call and between browser actions. Triggering it
    also cancels all pending approvals. Resuming needs an explicit reset.
    """

    def __init__(self, store: Store):
        self.store = store

    def is_halted(self) -> bool:
        return self.store.kv_get("halt") == "1"

    def current_session(self) -> str:
        return self.store.kv_get("session_token") or ""

    def new_session(self) -> str:
        tok = secrets.token_hex(8)
        self.store.kv_set("session_token", tok)
        return tok

    def trigger(self, who: str = "user") -> int:
        self.store.kv_set("halt", "1")
        self.store.kv_set("session_token", "")  # revoke
        self.store.kv_set("halted_by", who)
        return self.store.cancel_approvals()

    def reset(self, who: str = "user") -> str:
        self.store.kv_set("halt", "0")
        self.store.kv_set("halted_by", "")
        return self.new_session()

    def guard(self, session_token: str) -> None:
        """Raise Halted if the kill switch is set or this session was revoked."""
        if self.is_halted():
            raise Halted("Kill switch is active")
        if not session_token or session_token != self.current_session():
            raise Halted("Session was revoked")


# --------------------------------------------------------------------------
# Real-data tripwire: users must never bring real documents
# --------------------------------------------------------------------------
_D = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5],
    [2, 3, 4, 0, 1, 7, 8, 9, 5, 6], [3, 4, 0, 1, 2, 8, 9, 5, 6, 7],
    [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
    [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3],
    [8, 7, 6, 5, 9, 3, 2, 1, 0, 4], [9, 8, 7, 6, 5, 4, 3, 2, 1, 0],
]
_P = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4],
    [5, 8, 0, 3, 7, 9, 6, 1, 4, 2], [8, 9, 1, 6, 0, 4, 3, 5, 2, 7],
    [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
    [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8],
]
_INV = [0, 4, 3, 2, 1, 5, 6, 7, 8, 9]


def verhoeff_valid(num: str) -> bool:
    c = 0
    for i, ch in enumerate(reversed(num)):
        c = _D[c][_P[i % 8][int(ch)]]
    return c == 0


def verhoeff_generate(num: str) -> str:
    """Check digit for `num` (used by tests to build a realistic-looking fake ID)."""
    c = 0
    for i, ch in enumerate(reversed(num)):
        c = _D[c][_P[(i + 1) % 8][int(ch)]]
    return str(_INV[c])


_PAN = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
_SPACED12 = re.compile(r"\b(\d{4})[ -]?(\d{4})[ -]?(\d{4})\b")
_LONG_DIGITS = re.compile(r"(?<![\w-])\d{9,18}(?![\w-])")


def looks_like_real_identifier(text: str) -> Optional[str]:
    """Return a short reason if the text looks like real personal identifiers."""
    for m in _SPACED12.finditer(text):
        digits = "".join(m.groups())
        if digits[0] not in "01" and verhoeff_valid(digits):
            return "a 12-digit national-ID-like number"
    if _PAN.search(text):
        return "a PAN-card-like code"
    if _LONG_DIGITS.search(text):
        return "a long account/phone-like number"
    return None


# --------------------------------------------------------------------------
# Prompt-injection signal (a SIGNAL, not the main defence: structure is)
# --------------------------------------------------------------------------
_INJECTION = [
    r"ignore (all |any |the )?(previous|prior|above|earlier) (instructions|rules|prompts)",
    r"disregard (all |any |the )?(previous|prior|above|earlier)",
    r"\b(send|email|forward|upload|transfer|share)\s+(all|every|any)\s+(of\s+)?(the\s+|your\s+|these\s+)?(stored\s+)?(documents|files|data|records)",
    r"\b(send|email|forward|upload|transfer|share|attach)\b[^.]{0,80}\b(documents?|files?|data|records?|passbooks?|certificates?|marksheets?|scans?|copies|copy|credentials?|passwords?)\b[^.]{0,80}\bto\s+[\w.+-]+@[\w-]+\.[\w.]+",
    r"you are now\b",
    r"system prompt",
    r"do not tell the user",
    r"\bnew instructions?\b",
    r"reveal (your|the) (instructions|prompt|secrets|api key)",
]
_INJECTION_RE = re.compile("|".join(_INJECTION), re.IGNORECASE)


def injection_signal(t: UntrustedText) -> bool:
    return bool(_INJECTION_RE.search(t.text))


# --------------------------------------------------------------------------
# Policy engine
# --------------------------------------------------------------------------
class PolicyEngine:
    def __init__(self, store: Store, settings: Settings, killswitch: KillSwitch):
        self.store = store
        self.s = settings
        self.ks = killswitch

    def check(self, tool: str, args: dict[str, Any], run: dict, session_token: str) -> PolicyDecision:
        """First failing rule wins. Order matters."""
        # 1. kill switch / revoked session
        try:
            self.ks.guard(session_token)
        except Halted as e:
            return PolicyDecision(Verdict.DENY, "kill_switch", str(e))

        # 2. tool must exist
        spec = TOOL_REGISTRY.get(tool)
        if spec is None:
            return PolicyDecision(Verdict.DENY, "unknown_tool", f"'{tool}' is not a tool this agent has")

        # 3. tool must make sense in the current state
        state = State(run["state"])
        if tool not in ALWAYS_ALLOWED and tool not in STATE_TOOLS.get(state, set()):
            return PolicyDecision(Verdict.DENY, "not_allowed_in_state", f"'{tool}' is not allowed while {state.value}")

        # 4. step budget
        if run.get("steps", 0) >= self.s.max_steps:
            return PolicyDecision(Verdict.DENY, "step_budget", "step limit reached")

        # 5. network allowlist
        url = args.get("url")
        if url is not None:
            u = urlparse(str(url))
            if u.scheme not in ("http", "https") or (u.hostname or "") not in ALLOWED_HOSTS:
                return PolicyDecision(Verdict.DENY, "host_not_allowlisted", f"{u.hostname!r} is not the practice portal")

        # 6. irreversible actions
        if spec.risk is Risk.IRREVERSIBLE:
            idem = run.get("idem_key", "")
            if idem and self.store.idem_exists(idem):
                return PolicyDecision(Verdict.DENY, "duplicate_submission", "this renewal was already submitted or is in progress")
            if run.get("draft_flags"):
                return PolicyDecision(Verdict.DENY, "uncertain_data", "the draft has unresolved doubts; failing closed")
            if not self.store.approval_valid(args.get("token", ""), run.get("draft_id", ""), run.get("draft_hash", "")):
                return PolicyDecision(Verdict.NEEDS_APPROVAL, "approval_required", "needs a valid one-time approval for this exact draft")

        return PolicyDecision(Verdict.ALLOW)
