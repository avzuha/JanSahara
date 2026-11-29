"""The ONLY things the agent can do. Each tool is small, sandboxed and logged.

Reads are confined to demo_data/ (synthetic). Browser work goes through the
portal drivers (localhost only). There is no payment, no email sending and no
generic web access anywhere in this file, on purpose.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import date
from pathlib import Path
from typing import Any, Callable

from pypdf import PdfReader

from . import grounding
from .browser import PortalChanged, PortalDuplicate, PortalError
from .config import Settings
from .models import NoticeFields, Requirements, ToolError, UntrustedText
from .policy import injection_signal, looks_like_real_identifier
from .store import Store

Guard = Callable[[], None]


def safe_join(root: Path, name: str) -> Path:
    """Resolve `name` under `root`; refuse anything that escapes it."""
    root = root.resolve()
    p = (root / name).resolve()
    if root != p and root not in p.parents:
        raise ToolError("That file is outside the practice folder, so I won't open it.", kind="other")
    return p


TEXT_SUFFIXES = {".txt", ".md", ".csv", ".json", ".html", ".htm", ".eml"}
MAX_CHARS = 200_000


def read_doc_text(path: Path) -> str:
    """Read a PDF or a plain-text-like file (email, web page, CSV, JSON, Markdown, text).

    The result is untrusted data. Files that look like real personal identifiers are refused.
    """
    if not path.exists():
        raise ToolError(f"I couldn't find the file '{path.name}'.", kind="notice")
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        try:
            reader = PdfReader(str(path))
            text = "\n".join((pg.extract_text() or "") for pg in reader.pages)
        except Exception:
            raise ToolError("I couldn't read this PDF, so I'm stopping.", kind="notice")
    elif suffix in TEXT_SUFFIXES:
        text = path.read_text(encoding="utf-8", errors="replace")[:MAX_CHARS]
    else:
        raise ToolError(
            f"I can't read '{suffix or 'this kind of'}' files. I handle PDF, text, email, web page, CSV, JSON and Markdown.",
            kind="notice",
        )
    reason = looks_like_real_identifier(text)
    if reason:
        raise ToolError(
            f"This file looks like it contains {reason}. JanSahara is practice-only and must not handle real "
            "personal data. Please use the pretend files in demo_data/ instead.",
            kind="realdata",
        )
    return text


def _sha(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode()
    return hashlib.sha256(data).hexdigest()


class Tools:
    def __init__(self, settings: Settings, store: Store, llm, portal):
        self.s = settings
        self.store = store
        self.llm = llm
        self.portal = portal
        self.emit: Callable[..., None] = lambda **kw: None  # the agent plugs its audit log in here

    # ---- dispatcher ----
    def run(self, tool: str, args: dict, run: dict, guard: Guard) -> dict:
        fn = getattr(self, f"t_{tool}", None)
        if fn is None:
            raise ToolError(f"Tool '{tool}' is not implemented.", kind="other")
        return fn(args, run, guard)

    # ---- read tools ----
    def t_read_notice(self, args: dict, run: dict, guard: Guard) -> dict:
        p = safe_join(self.s.mailbox, args["filename"])
        text = read_doc_text(p)
        return {"text": text, "source": f"mailbox/{p.name}", "chars": len(text), "sha256": _sha(text)}

    def t_extract_fields(self, args: dict, run: dict, guard: Guard) -> dict:
        doc = UntrustedText(source=run["notice_source"], text=run["notice_text"])
        fields = self.llm.extract_notice(doc)
        grounding.check_notice(fields, doc.text)  # never trust a value the notice itself doesn't contain
        return {"fields": json.loads(fields.model_dump_json())}

    def t_lookup_scheme_rules(self, args: dict, run: dict, guard: Guard) -> dict:
        sid = args["scheme_id"]
        if not re.fullmatch(r"[a-z0-9_]{3,64}", sid):
            raise ToolError("The scheme name in the notice looks unusual, so I'm stopping.", kind="rules")
        p = safe_join(self.s.schemes, f"{sid}.md")
        if not p.exists():
            raise ToolError(f"I don't have the official rules for scheme '{sid}'.", kind="rules")
        text = read_doc_text(p)
        reqs = self.llm.parse_requirements(UntrustedText(source=f"scheme/{p.name}", text=text))
        grounding.check_requirements(reqs, text)
        return {
            "scheme_name": reqs.scheme_name,
            "requirements": [r.model_dump() for r in reqs.items],
            "rules_hash": _sha(text),
        }

    def _student_dir(self, ref: str) -> Path:
        return safe_join(self.s.students, ref)

    def t_check_documents(self, args: dict, run: dict, guard: Guard) -> dict:
        notice = NoticeFields(**run["notice"])
        reqs = Requirements(scheme_name=run["scheme_name"], items=run["requirements"])
        sdir = self._student_dir(notice.student_ref)
        docs: dict[str, dict] = {}
        problems: list[str] = []
        injection_in: list[str] = []
        for r in reqs.items:
            f = sdir / f"{r.doc_key}.pdf"
            if not f.exists():
                docs[r.doc_key] = {"status": "missing", "label": r.label}
                problems.append(f"{r.label} is missing.")
                continue
            text = read_doc_text(f)
            if injection_signal(UntrustedText(f.name, text)):
                injection_in.append(f.name)
            m = re.search(r"Valid until:\s*(\d{4}-\d{2}-\d{2})", text)
            valid_until = date.fromisoformat(m.group(1)) if m else None
            status = "ok"
            if r.must_be_valid_on_deadline:
                if valid_until is None:
                    status = "unclear"
                    problems.append(f"I can't tell until when your {r.label.lower()} is valid.")
                elif valid_until < notice.deadline:
                    status = "expired"
                    problems.append(
                        f"Your {r.label.lower()} is valid until {valid_until:%d %b %Y}, which is before the "
                        f"deadline ({notice.deadline:%d %b %Y}). A renewed one is needed."
                    )
            docs[r.doc_key] = {
                "status": status,
                "label": r.label,
                "valid_until": valid_until.isoformat() if valid_until else None,
                "sha256": _sha(f.read_bytes())[:12],
            }
        return {"docs": docs, "problems": problems, "ok": not problems, "injection_in": injection_in}

    def t_fill_draft(self, args: dict, run: dict, guard: Guard) -> dict:
        notice = NoticeFields(**run["notice"])
        sdir = self._student_dir(notice.student_ref)
        flags: list[str] = []
        texts: dict[str, str] = {}
        injection_in: list[str] = []
        for key in run["doc_status"]:
            texts[key] = read_doc_text(sdir / f"{key}.pdf")
            if injection_signal(UntrustedText(f"{key}.pdf", texts[key])):
                injection_in.append(f"{key}.pdf")
            nm = re.search(r"Name:\s*(.+)", texts[key])
            ref = re.search(r"Student Ref:\s*(\S+)", texts[key])
            if not nm or nm.group(1).strip().lower() != notice.student_name.lower():
                flags.append(f"The name on the {run['doc_status'][key]['label'].lower()} doesn't match the notice.")
            if not ref or ref.group(1).strip() != notice.student_ref:
                flags.append(f"The student reference on the {run['doc_status'][key]['label'].lower()} doesn't match the notice.")

        def pick(key: str, label: str, pattern: str) -> str:
            m = re.search(pattern, texts.get(key, ""))
            if not m:
                flags.append(f"I couldn't find the {label}.")
                return ""
            return m.group(1).strip()

        draft = {
            "student_name": notice.student_name,
            "student_ref": notice.student_ref,
            "scheme_id": notice.scheme_id,
            "family_income_band": pick("income_certificate", "income band", r"Income band:\s*(\S+)"),
            "course_year": pick("marksheet", "course year", r"Course year:\s*(\d)"),
            "bank_ref": pick("bank_passbook_copy", "bank account reference", r"Account ref:\s*(DEMO-ACC-\d{4})"),
        }
        provenance = {
            "student_name": "renewal notice (matches every document)",
            "student_ref": "renewal notice (matches every document)",
            "scheme_id": "renewal notice",
            "family_income_band": "income_certificate.pdf",
            "course_year": "marksheet.pdf",
            "bank_ref": "bank_passbook_copy.pdf",
        }
        docs_hash = {k: v["sha256"] for k, v in run["doc_status"].items()}
        draft_hash = _sha(json.dumps({"draft": draft, "docs": docs_hash}, sort_keys=True))
        return {"draft": draft, "flags": flags, "draft_id": f"DRAFT-{draft_hash[:8]}", "draft_hash": draft_hash,
                "injection_in": injection_in, "provenance": provenance, "documents_read": len(run["doc_status"])}

    # ---- portal tools ----
    def _portal_call(self, fn: Callable[[], Any], guard: Guard) -> Any:
        last = ""
        for attempt in range(1, self.s.max_retries + 1):
            guard()
            try:
                return fn()
            except PortalError as e:
                last = str(e)
                self.emit(event="RETRY", attempt=attempt, max_attempts=self.s.max_retries, error=last[:120],
                          plain=f"The practice portal had a problem ({last[:60]}). Attempt {attempt} of {self.s.max_retries}.")
                time.sleep(self.s.retry_sleep * attempt)
            except PortalChanged as e:
                raise ToolError(
                    f"The practice portal looks different from what I expected ({e}). "
                    "I won't guess; please have a person check it.",
                    kind="portal",
                )
            except PortalDuplicate:
                raise ToolError("The portal says this renewal was already received, so I did not send it again.", kind="duplicate")
        raise ToolError(
            f"The practice portal didn't respond properly after {self.s.max_retries} tries ({last}). "
            "I've stopped so nothing is sent twice.",
            kind="portal",
        )

    def t_open_portal_page(self, args: dict, run: dict, guard: Guard) -> dict:
        self._portal_call(lambda: self.portal.preflight(args["url"], guard), guard)
        return {"layout_ok": True, "url": args["url"]}

    def t_submit_application(self, args: dict, run: dict, guard: Guard) -> dict:
        notice = NoticeFields(**run["notice"])
        draft = run["draft"]
        key = run["idem_key"]
        if not self.store.claim_idem(key, run["run_id"]):
            raise ToolError("This renewal was already submitted (or is being submitted). I did not send it again.", kind="duplicate")
        sdir = self._student_dir(notice.student_ref)
        docs = {k: sdir / f"{k}.pdf" for k in run["doc_status"]}
        try:
            def commit() -> None:
                self.emit(event="POINT_OF_NO_RETURN", tool="submit_application",
                          plain="Sending the form now. From this moment a STOP cannot recall this request.")

            ref = self._portal_call(lambda: self.portal.submit(draft, docs, guard, commit), guard)
        except BaseException:
            self.store.release_idem(key)  # nothing was confirmed; allow a safe retry later
            raise
        self.store.finish_idem(key, ref)
        used = self.store.consume_approval(args["token"], run["draft_id"], run["draft_hash"])
        return {"reference": ref, "approval_consumed": used}

    def t_check_status(self, args: dict, run: dict, guard: Guard) -> dict:
        status = self._portal_call(lambda: self.portal.get_status(args["reference"], guard), guard)
        return {"status": status}

    # ---- internal (our own database / dashboard only; nothing leaves the machine) ----
    def t_schedule_followup(self, args: dict, run: dict, guard: Guard) -> dict:
        return {"date": args["date"], "reason": args["reason"]}

    def t_notify_user(self, args: dict, run: dict, guard: Guard) -> dict:
        return {"message": args["message"], "level": args.get("level", "info")}
