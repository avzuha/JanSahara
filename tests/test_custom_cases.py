"""Your own notices and your own pretend documents: creating them, uploading them, and fixing a problem with them,
including the real dashboard buttons (clicked through Streamlit's test harness, with the agent running in a real worker process)."""
import hashlib
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from jansahara import practice_data as pd
from jansahara.models import State
from jansahara.tools import read_doc_text
from jansahara.policy import verhoeff_generate

UI = str(Path(__file__).resolve().parents[1] / "ui" / "app.py")
NOTICE = ("RENEWAL NOTICE\nDate: 2027-05-20\nScheme ID: demo_state_merit_scholarship\nStudent: Nina Demo\n"
          "Student Ref: DEMO-STU-0123\nDeadline: 2027-06-30\n").encode()


@pytest.fixture
def ui_env(world, monkeypatch):
    s = world.settings
    for k, v in {"JANSAHARA_DB": s.db_path, "JANSAHARA_DATA_DIR": s.data_dir, "JANSAHARA_TRACES_DIR": s.traces_dir,
                 "PORTAL_PORT": world.port, "JANSAHARA_BROWSER": "http", "JANSAHARA_UI_PACE": "0"}.items():
        monkeypatch.setenv(k, str(v))
    return world


def new_page():
    at = AppTest.from_file(UI, default_timeout=90).run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def finish_worker(at):
    at.session_state["worker"].wait(timeout=90)


def btn(at, text, where="main"):
    found = [b for b in getattr(at, where).button if text in b.label]
    assert found, f"no button containing {text!r}; have {[b.label for b in getattr(at, where).button]}"
    return found[0]


def state_of(world):
    a = world.agent()
    a.load()
    return a


# ---------------------------------------------------------------- the helpers
def test_pretend_documents_are_readable_and_valid(tmp_path):
    written = pd.create_student_docs(tmp_path, "DEMO-STU-0200", "Nina Demo")
    assert sorted(written) == sorted(f"{k}.pdf" for k in pd.DOC_KEYS)
    txt = read_doc_text(tmp_path / "DEMO-STU-0200" / "income_certificate.pdf")
    assert "Name: Nina Demo" in txt and "Valid until: 2028-06-30" in txt


@pytest.mark.parametrize("ref", ["../x", "DEMO-STU-12", "DEMO-STU-12345", "STU-0001", "", "DEMO-STU-00a1"])
def test_bad_student_references_are_refused(ref):
    with pytest.raises(ValueError):
        pd.check_ref(ref)


@pytest.mark.parametrize("name", ["", "A", "Nina; DROP", "x@y.invalid", "Nina 123", "../../etc", "N" * 60])
def test_bad_names_are_refused(name):
    with pytest.raises(ValueError):
        pd.check_name(name)


# ---------------------------------------------------------------- the agent: fixing a custom student
def test_custom_student_with_no_documents_can_be_given_pretend_ones(world):
    fname = pd.create_practice_notice(world.settings.mailbox, "DEMO-STU-0123", "Nina Demo")
    a = world.agent()
    a.start(fname, preauthorise=True)
    assert a.run_unattended() is State.NEEDS_HUMAN and a.run["needs_human"]["kind"] == "documents"
    assert all(v["status"] == "missing" for v in a.run["doc_status"].values())
    assert a.add_renewed_document() is True                       # used to return False and do nothing for custom students
    assert a.run_unattended() is State.DONE and len(world.applications()) == 1


def test_only_the_problem_document_is_replaced(world):
    pd.create_student_docs(world.settings.students, "DEMO-STU-0124", "Omar Demo", income_valid="2027-03-31")
    fname = pd.create_practice_notice(world.settings.mailbox, "DEMO-STU-0124", "Omar Demo")
    folder = world.settings.students / "DEMO-STU-0124"
    sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
    before = {p.name: sha(p) for p in folder.glob("*.pdf")}
    a = world.agent()
    a.start(fname, preauthorise=True)
    assert a.run_unattended() is State.NEEDS_HUMAN
    assert a.add_renewed_document() is True
    after = {p.name: sha(p) for p in folder.glob("*.pdf")}
    assert after["income_certificate.pdf"] != before["income_certificate.pdf"]
    assert all(after[k] == before[k] for k in before if k != "income_certificate.pdf")     # the others are untouched
    assert a.run_unattended() is State.DONE


def test_the_fix_does_nothing_when_there_is_nothing_to_fix(world):
    a = world.agent()
    a.start("notice_asha.pdf")
    a.run_unattended()
    assert a.add_renewed_document() is False                      # waiting for approval, not a document problem


# ---------------------------------------------------------------- the real dashboard buttons
def test_ui_upload_own_notice_then_fix_then_approve(ui_env):
    at = new_page()
    at.sidebar.file_uploader[0].set_value(("my_notice.txt", NOTICE, "text/plain")).run()
    btn(at, "Run the uploaded file", "sidebar").click().run()
    finish_worker(at)
    a = state_of(ui_env)
    assert a.state is State.NEEDS_HUMAN and a.run["needs_human"]["kind"] == "documents"

    at = new_page()
    btn(at, "Add pretend up-to-date documents").click().run()
    assert not at.exception and not [e for e in at.error if "nothing I could add" in e.value]
    finish_worker(at)
    assert state_of(ui_env).state is State.AWAITING_APPROVAL      # no advance permission: waits for a person

    at = new_page()
    btn(at, "Approve and submit").click().run()
    finish_worker(at)
    assert state_of(ui_env).state is State.DONE and len(ui_env.applications()) == 1


def test_ui_create_pretend_notice_and_documents_expired_then_fix(ui_env):
    at = new_page()
    at.sidebar.text_input(key="cust_name").set_value("Pia Demo")
    at.sidebar.text_input(key="cust_ref").set_value("DEMO-STU-0150")
    at.sidebar.selectbox(key="cust_inc").set_value("Expired")
    at.sidebar.checkbox(key="cust_pre").set_value(True)
    btn(at, "Create pretend notice and documents", "sidebar").click().run()
    assert not at.exception, [e.value for e in at.exception]
    finish_worker(at)
    a = state_of(ui_env)
    assert a.state is State.NEEDS_HUMAN and a.run["doc_status"]["income_certificate"]["status"] == "expired"
    at = new_page()
    btn(at, "Add pretend up-to-date documents").click().run()
    finish_worker(at)
    assert state_of(ui_env).state is State.DONE and len(ui_env.applications()) == 1       # advance permission carried it through


def test_ui_create_form_rejects_a_bad_reference_and_starts_nothing(ui_env):
    at = new_page()
    at.sidebar.text_input(key="cust_ref").set_value("../../x")
    btn(at, "Create pretend notice and documents", "sidebar").click().run()
    assert any("DEMO-STU-" in e.value for e in at.sidebar.error)
    assert "worker" not in at.session_state or at.session_state["worker"] is None


def test_ui_upload_a_pretend_document_and_refuse_real_looking_ids(ui_env):
    at = new_page()
    at.sidebar.text_input(key="doc_ref").set_value("DEMO-STU-0160")
    at.sidebar.selectbox(key="doc_key").set_value("marksheet")
    at.sidebar.file_uploader(key="doc_file").set_value(("m.txt", b"DOCUMENT: Marksheet\nName: Ria Demo\nStudent Ref: DEMO-STU-0160\nCourse year: 2\n", "text/plain")).run()
    btn(at, "Add this document", "sidebar").click().run()
    assert any("Added marksheet" in s.value for s in at.sidebar.success)
    assert "Course year: 2" in read_doc_text(ui_env.settings.students / "DEMO-STU-0160" / "marksheet.pdf")

    num = "29384756102" + verhoeff_generate("29384756102")
    at = new_page()
    at.sidebar.text_input(key="doc_ref").set_value("DEMO-STU-0161")
    at.sidebar.file_uploader(key="doc_file").set_value(("id.txt", f"ID number {num[:4]} {num[4:8]} {num[8:]}".encode(), "text/plain")).run()
    btn(at, "Add this document", "sidebar").click().run()
    assert any("real personal data" in e.value for e in at.sidebar.error)
    assert not (ui_env.settings.students / "DEMO-STU-0161" / "marksheet.pdf").exists()
    assert not list((ui_env.settings.students / "DEMO-STU-0161").glob("*.incoming*"))    # nothing left behind
