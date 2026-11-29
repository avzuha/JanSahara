"""Grounding checks: nothing a model extracts is trusted unless it can be found in the source text.

A model may normalise formats (30 June 2027 -> 2027-06-30) but may not invent a deadline, a name,
a reference number, a scheme, or drop/add a required document. Anything it cannot back up with the
source text becomes NEEDS_HUMAN, never a guess. These checks run for every model, including the mock.
"""
from __future__ import annotations

import re
from datetime import date

from .models import NoticeFields, Requirements, ToolError

_ORDINAL = re.compile(r"(\d)(st|nd|rd|th)\b", re.IGNORECASE)
_DATE_FORMATS = ["%Y-%m-%d", "%d %B %Y", "%d %b %Y", "%B %d, %Y", "%b %d, %Y", "%B %d %Y", "%b %d %Y",
                 "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y/%m/%d"]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", _ORDINAL.sub(r"\1", text)).lower()


def date_in_text(d: date, text: str) -> bool:
    t = _norm(text)
    for fmt in _DATE_FORMATS:
        s = d.strftime(fmt).lower()
        variants = {s, re.sub(r"\b0(\d)", r"\1", s)}  # also without leading zeros
        if d.strftime("%b") == "Sep":
            variants |= {v.replace("sep", "sept") for v in variants}
        if any(v in t for v in variants):
            return True
    return False


def check_notice(fields: NoticeFields, text: str) -> None:
    t = _norm(text)
    bad = []
    if fields.student_ref.lower() not in t:
        bad.append("student reference")
    if _norm(fields.student_name) not in t:
        bad.append("student name")
    sid = fields.scheme_id.lower()
    if sid not in t and not all(w in t for w in sid.split("_")):
        bad.append("scheme")
    if not date_in_text(fields.deadline, text):
        bad.append("deadline")
    if not date_in_text(fields.received_date, text):
        bad.append("notice date")
    if bad:
        raise ToolError(
            "I couldn't find the " + ", ".join(bad) + " in the notice itself, so I won't use a value I can't confirm. "
            "A person should check the notice.",
            kind="notice",
        )


def check_requirements(reqs: Requirements, text: str) -> None:
    t_lines = text.splitlines()
    listed = re.findall(r"(?m)^\s*[-*]\s*([a-z_]+)\s*:", text)
    got = [i.doc_key for i in reqs.items]
    if listed and sorted(listed) != sorted(got):
        missing, extra = sorted(set(listed) - set(got)), sorted(set(got) - set(listed))
        raise ToolError(
            "The required-documents list I read does not match the scheme rules"
            + (f" (missing: {', '.join(missing)})" if missing else "")
            + (f" (not in the rules: {', '.join(extra)})" if extra else "")
            + ". I won't guess which documents are needed.",
            kind="rules",
        )
    for item in reqs.items:
        lines = [l.lower() for l in t_lines if item.doc_key in l.lower() or item.label.lower() in l.lower()]
        if not lines:
            raise ToolError(f"I couldn't find '{item.label}' in the scheme rules, so I won't require it.", kind="rules")
        says_valid = any("valid on" in l or "valid until" in l or "must be valid" in l for l in lines)
        if says_valid != item.must_be_valid_on_deadline:
            raise ToolError(
                f"I read the validity rule for '{item.label}' differently from what the scheme text says, so I'm stopping.",
                kind="rules",
            )
