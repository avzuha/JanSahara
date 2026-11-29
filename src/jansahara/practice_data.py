"""Pretend notices and documents for custom practice cases. Everything produced here is synthetic.

Used by the dashboard so a person who uploads their own test notice can also give that (fictional) student a set of
pretend documents, expired or up to date, without touching files by hand.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

DOC_KEYS = ["marksheet", "income_certificate", "bonafide_certificate", "bank_passbook_copy"]
DOC_LABELS = {"marksheet": "Marksheet", "income_certificate": "Income certificate",
              "bonafide_certificate": "Bonafide certificate", "bank_passbook_copy": "Bank passbook copy"}
SCHEME = "demo_state_merit_scholarship"
FOOTER = "PRACTICE DOCUMENT - FICTIONAL PERSON - NOT A REAL RECORD"
_REF = re.compile(r"^DEMO-STU-\d{4}$")
_NAME = re.compile(r"^[A-Za-z][A-Za-z .'-]{0,38}[A-Za-z.]$")


def check_ref(ref: str) -> str:
    ref = (ref or "").strip().upper()
    if not _REF.match(ref):
        raise ValueError("The student reference must look like DEMO-STU-0123 (DEMO-STU- and four digits).")
    return ref


def check_name(name: str) -> str:
    name = re.sub(r"\s+", " ", (name or "").strip())
    if not _NAME.match(name):
        raise ValueError("Use a pretend name with letters and spaces only (for example: Nina Demo).")
    return name


def next_free_ref(students_dir: Path) -> str:
    for n in range(100, 9999):
        ref = f"DEMO-STU-{n:04d}"
        if not (students_dir / ref).exists():
            return ref
    raise ValueError("No free student reference left.")


def _pdf(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(path), pagesize=A4)
    y = 800
    for line in lines + ["", FOOTER]:
        c.drawString(40, y, line[:110])
        y -= 18
    c.save()


def _doc_lines(key: str, name: str, ref: str, income_valid: str) -> list[str]:
    head = [f"Name: {name}", f"Student Ref: {ref}"]
    if key == "marksheet":
        return ["DOCUMENT: Marksheet"] + head + ["Course year: 2", "Result: Pass"]
    if key == "income_certificate":
        return ["DOCUMENT: Income certificate"] + head + ["Income band: B2", f"Valid until: {income_valid}"]
    if key == "bonafide_certificate":
        return ["DOCUMENT: Bonafide certificate"] + head + ["Enrolled at: Demo College"]
    return ["DOCUMENT: Bank passbook (first page)"] + head + [f"Account ref: DEMO-ACC-{ref[-4:]}", "Bank: Demo Bank"]


def create_student_docs(students_dir: Path, ref: str, name: str, *, income_valid: str = "2028-06-30",
                        only: set[str] | None = None) -> list[str]:
    """Write pretend documents for one student. Returns the file names written."""
    ref, name = check_ref(ref), check_name(name)
    written = []
    for key in DOC_KEYS:
        if only is not None and key not in only:
            continue
        _pdf(students_dir / ref / f"{key}.pdf", _doc_lines(key, name, ref, income_valid))
        written.append(f"{key}.pdf")
    return written


def create_practice_notice(mailbox: Path, ref: str, name: str, *, deadline: str = "2027-06-30",
                           notice_date: str = "2027-05-20") -> str:
    ref, name = check_ref(ref), check_name(name)
    fname = f"notice_custom_{ref}.pdf"
    _pdf(mailbox / fname, ["RENEWAL NOTICE", f"Date: {notice_date}", f"Scheme ID: {SCHEME}", f"Student: {name}",
                           f"Student Ref: {ref}", f"Deadline: {deadline}",
                           "Please renew your scholarship before the deadline."])
    return fname


def replace_problem_documents(students_dir: Path, run: dict) -> list[str]:
    """Create valid pretend replacements for every document the agent reported as missing, expired or unclear.
    Documents that were fine are left exactly as they are."""
    notice = run.get("notice") or {}
    status = run.get("doc_status") or {}
    problems = {k for k, v in status.items() if v.get("status") != "ok"}
    if not notice or not problems:
        return []
    deadline = date.fromisoformat(notice["deadline"])
    return create_student_docs(students_dir, notice["student_ref"], notice["student_name"],
                               income_valid=(deadline + timedelta(days=365)).isoformat(), only=problems)
