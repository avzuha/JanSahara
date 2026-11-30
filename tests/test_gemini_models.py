"""Helping a person find a valid GEMINI_MODEL (fake client; no network, no key)."""
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from jansahara import gemini_models
from jansahara.config import _load_env_file

ROOT = Path(__file__).resolve().parents[1]
MODELS = [NS(name="models/gemini-x-pro", display_name="X Pro", supported_actions=["generateContent"]),
          NS(name="models/gemini-x-flash", display_name="X Flash", supported_actions=["generateContent", "countTokens"]),
          NS(name="models/gemini-x-flash-lite", display_name="X Flash Lite", supported_actions=["generateContent"]),
          NS(name="models/embedding-x", display_name="Embedding", supported_actions=["embedContent"])]


class Client:
    def __init__(self, models=None, err=None):
        self.models, self._err = self, err
        self._list = models or []

    def list(self):
        if self._err:
            raise self._err
        return self._list


def test_only_text_models_are_listed_without_the_models_prefix():
    rows = gemini_models.model_rows(MODELS)
    assert [n for n, _ in rows] == ["gemini-x-flash", "gemini-x-flash-lite", "gemini-x-pro"]
    assert "embedding-x" in [n for n, _ in gemini_models.model_rows(MODELS, show_all=True)]


def test_says_the_name_is_fine_when_it_is_in_the_list(monkeypatch, capsys):
    monkeypatch.setenv("GEMINI_MODEL", "gemini-x-flash")
    assert gemini_models.main([], client=Client(MODELS)) == 0
    assert "IS in the list" in capsys.readouterr().out


def test_suggests_a_working_name_when_the_current_one_is_wrong(monkeypatch, capsys):
    monkeypatch.setenv("GEMINI_MODEL", "gemini-9.9-imaginary")
    assert gemini_models.main([], client=Client(MODELS)) == 0
    out = capsys.readouterr().out
    assert "NOT in the list" in out and "GEMINI_MODEL=gemini-x-flash\n" in out      # not the 'lite' one, not the pro one


def test_a_rejected_key_is_explained(capsys):
    class Err(Exception):
        code = 403
    assert gemini_models.main([], client=Client(err=Err("permission denied"))) == 1
    assert "API key" in capsys.readouterr().out


def test_launchers_work_without_any_path_setup_and_never_fabricate_results(tmp_path):
    env = {**os.environ, "GEMINI_API_KEY": "", "JANSAHARA_DB": str(tmp_path / "s.db"), "JANSAHARA_TRACES_DIR": str(tmp_path / "t")}
    env["JANSAHARA_LLM"] = "gemini"
    for script in ("list_gemini_models.py", "check_gemini.py", "check_llm.py", "ping_llm.py", "ping_gemini.py", "list_llm_models.py"):
        r = subprocess.run([sys.executable, script], cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=60)
        assert r.returncode == 2 and "GEMINI_API_KEY" in r.stdout, (script, r.stdout, r.stderr)
    assert not (ROOT / "tests" / "live-llm" / "RESULTS.md").exists() and not (ROOT / "tests" / "gemini-live" / "RESULTS.md").exists()
    r = subprocess.run([sys.executable, "stop_all.py"], cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "STOPPED" in r.stdout
    from jansahara.store import Store
    assert Store(tmp_path / "s.db").kv_get("halt") == "1"


def test_env_file_with_quotes_and_a_notepad_bom_still_works(tmp_path, monkeypatch):
    """Two silent ways to make a correct model name 'not work' on Windows."""
    f = tmp_path / ".env"
    f.write_bytes("\ufeffJS_T1=gemini\nJS_T2=\"gemini-x-flash\"\nJS_T3='secret-key'\nJS_T4=\"has # hash\"\n".encode("utf-8"))
    for k in ("JS_T1", "JS_T2", "JS_T3", "JS_T4"):
        monkeypatch.delenv(k, raising=False)
    _load_env_file(f)
    assert os.environ["JS_T1"] == "gemini"          # the first line survives the invisible BOM
    assert os.environ["JS_T2"] == "gemini-x-flash" and os.environ["JS_T3"] == "secret-key"
    for k in ("JS_T1", "JS_T2", "JS_T3", "JS_T4"):
        monkeypatch.delenv(k, raising=False)
