"""Settings. Everything has a safe default so a stranger can run with zero setup.

SANDBOX_ONLY is deliberately NOT configurable: this build only ever talks to the
local practice portal and only reads synthetic demo data.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SANDBOX_ONLY = True  # not an environment variable on purpose


def _load_env_file(path: Path | None = None) -> None:
    p = path or ROOT / ".env"
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8-sig").splitlines():  # utf-8-sig: Notepad may add an invisible BOM
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.split(" #", 1)[0].strip()  # drop trailing "# comment" so .env.example works as-is
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1].strip()  # GEMINI_MODEL="gemini-..." with quotes must still work
        os.environ.setdefault(k.strip(), v)


_load_env_file()


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


@dataclass
class Settings:
    llm_mode: str = field(default_factory=lambda: _env("JANSAHARA_LLM", "mock"))  # mock | mock_gullible | gemini | groq | ollama | openai_compat
    gemini_api_key: str = field(default_factory=lambda: _env("GEMINI_API_KEY", ""))
    gemini_model: str = field(default_factory=lambda: _env("GEMINI_MODEL", "gemini-2.5-flash"))
    gemini_timeout: float = field(default_factory=lambda: float(_env("GEMINI_TIMEOUT_SECONDS", "60")))
    groq_api_key: str = field(default_factory=lambda: _env("GROQ_API_KEY", ""))
    llm_base_url: str = field(default_factory=lambda: _env("LLM_BASE_URL", ""))
    llm_api_key: str = field(default_factory=lambda: _env("LLM_API_KEY", ""))
    llm_model: str = field(default_factory=lambda: _env("LLM_MODEL", ""))
    llm_timeout: float = field(default_factory=lambda: float(_env("LLM_TIMEOUT_SECONDS", "120")))
    llm_json_mode: bool = field(default_factory=lambda: _env("LLM_JSON_MODE", "true").lower() == "true")
    browser_mode: str = field(default_factory=lambda: _env("JANSAHARA_BROWSER", "playwright"))  # playwright | http
    headless: bool = field(default_factory=lambda: _env("JANSAHARA_HEADLESS", "true").lower() == "true")
    portal_port: int = field(default_factory=lambda: int(_env("PORTAL_PORT", "5001")))
    max_steps: int = field(default_factory=lambda: int(_env("MAX_STEPS_PER_RUN", "80")))
    max_retries: int = field(default_factory=lambda: int(_env("MAX_RETRIES_PER_TOOL", "3")))
    retry_sleep: float = 0.3
    step_delay: float = field(default_factory=lambda: float(_env("JANSAHARA_STEP_DELAY", "0")))  # slows steps so humans can watch
    root: Path = ROOT
    data_dir: Path = field(default_factory=lambda: Path(_env("JANSAHARA_DATA_DIR", str(ROOT / "demo_data"))))
    traces_dir: Path = field(default_factory=lambda: Path(_env("JANSAHARA_TRACES_DIR", str(ROOT / "traces"))))
    db_path: Path = field(default_factory=lambda: Path(_env("JANSAHARA_DB", str(ROOT / "state" / "jansahara.db"))))

    @property
    def portal_base_url(self) -> str:
        return _env("PORTAL_BASE_URL", f"http://127.0.0.1:{self.portal_port}")

    @property
    def mailbox(self) -> Path:
        return self.data_dir / "mailbox"

    @property
    def students(self) -> Path:
        return self.data_dir / "students"

    @property
    def schemes(self) -> Path:
        return self.data_dir / "scheme"

    @property
    def renewed(self) -> Path:
        return self.data_dir / "renewed"
