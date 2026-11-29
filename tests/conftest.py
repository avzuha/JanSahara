import shutil
import socket
import sys
import threading
from pathlib import Path

import pytest
import requests
from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from jansahara.agent import Agent  # noqa: E402
from jansahara.config import Settings  # noqa: E402
from jansahara.llm import MockLLM  # noqa: E402
from sandbox_portal.app import create_app  # noqa: E402


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class World:
    def __init__(self, tmp: Path):
        shutil.copytree(ROOT / "demo_data", tmp / "demo_data")
        self.port = _free_port()
        self.settings = Settings(
            llm_mode="mock", browser_mode="http", portal_port=self.port,
            data_dir=tmp / "demo_data", traces_dir=tmp / "traces", db_path=tmp / "state" / "t.db",
            retry_sleep=0.01,
        )
        self.server = make_server("127.0.0.1", self.port, create_app(slow_seconds=1.2), threaded=True)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.port}"

    def fault(self, mode: str):
        requests.get(f"{self.base}/__fault/{mode}", timeout=5)

    def stats(self):
        return requests.get(f"{self.base}/__stats", timeout=5).json()

    def applications(self):
        return requests.get(f"{self.base}/__applications", timeout=5).json()

    def agent(self, llm=None) -> Agent:
        return Agent(self.settings, llm=llm)

    def close(self):
        self.server.shutdown()


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    yield w
    w.close()
