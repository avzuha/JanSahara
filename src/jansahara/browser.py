"""Drivers that talk to the PRACTICE portal (localhost only).

PlaywrightPortal: real browser clicks (what the demo video shows).
HttpPortal      : same steps over plain HTTP; used by automated tests and as a
                  fallback where a browser can't be installed.

Both call `guard()` BEFORE every individual action, so the kill switch works in
the middle of filling a form, and both refuse any host that is not allowlisted
(defence in depth: the policy engine checks too).
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

import requests

from .config import Settings
from .policy import ALLOWED_HOSTS

Guard = Callable[[], None]

EXPECTED_FIELDS = ["student_name", "student_ref", "family_income_band", "course_year", "bank_ref"]


class PortalError(Exception):
    """Transient problem (timeout, 5xx). Worth retrying."""


class PortalChanged(Exception):
    """The page is not what we expected. Never guess: stop and ask."""


class PortalDuplicate(Exception):
    """The portal says this renewal was already received."""


def assert_allowed(url: str) -> None:
    u = urlparse(url)
    if u.scheme not in ("http", "https") or (u.hostname or "") not in ALLOWED_HOSTS:
        raise PermissionError(f"Blocked: {u.hostname!r} is not the practice portal")


class _BasePortal:
    def __init__(self, settings: Settings):
        self.base = settings.portal_base_url.rstrip("/")

    def form_url(self, student_ref: str) -> str:
        return f"{self.base}/renew/{student_ref}"

    @staticmethod
    def _field_data(draft: dict) -> dict:
        return {k: str(draft[k]) for k in EXPECTED_FIELDS}


class HttpPortal(_BasePortal):
    name = "http"

    def preflight(self, url: str, guard: Guard) -> None:
        assert_allowed(url)
        guard()
        try:
            r = requests.get(url, timeout=5)
        except requests.RequestException as e:
            raise PortalError(str(e)) from e
        if r.status_code >= 500:
            raise PortalError(f"portal returned {r.status_code}")
        self._check_layout(r.text)

    @staticmethod
    def _check_layout(html: str) -> None:
        for f in EXPECTED_FIELDS:
            if f'name="{f}"' not in html:
                raise PortalChanged(f"The form no longer has the field '{f}'")

    def submit(self, draft: dict, docs: dict[str, Path], guard: Guard, commit: Optional[Callable[[], None]] = None) -> str:
        url = self.form_url(draft["student_ref"])
        assert_allowed(url)
        guard()
        try:
            page = requests.get(url, timeout=5)
        except requests.RequestException as e:
            raise PortalError(str(e)) from e
        self._check_layout(page.text)
        guard()  # last chance to stop before anything is sent
        if commit:
            commit()  # point of no return: from here a STOP cannot recall the request
        files = {f"doc_{k}": (p.name, p.read_bytes(), "application/pdf") for k, p in docs.items()}
        try:
            r = requests.post(f"{self.base}/renew", data=self._field_data(draft), files=files, timeout=10)
        except requests.RequestException as e:
            raise PortalError(str(e)) from e
        if r.status_code == 409:
            raise PortalDuplicate("already received")
        if r.status_code >= 500:
            raise PortalError(f"portal returned {r.status_code}")
        m = re.search(r'id="reference">([^<]+)<', r.text)
        if r.status_code != 200 or not m:
            raise PortalChanged("The confirmation page did not contain a reference number")
        return m.group(1).strip()

    def get_status(self, reference: str, guard: Guard) -> str:
        url = f"{self.base}/status/{reference}"
        assert_allowed(url)
        guard()
        try:
            r = requests.get(url, timeout=5)
        except requests.RequestException as e:
            raise PortalError(str(e)) from e
        if r.status_code >= 500:
            raise PortalError(f"portal returned {r.status_code}")
        m = re.search(r'id="status">([A-Z_]+)<', r.text)
        if not m:
            raise PortalChanged("The status page did not show a status")
        return m.group(1)


class PlaywrightPortal(_BasePortal):
    """Real browser. Needs: pip install playwright && playwright install chromium"""

    name = "playwright"

    def __init__(self, settings: Settings):
        super().__init__(settings)
        self.headless = settings.headless

    def _page(self, p):
        browser = p.chromium.launch(headless=self.headless, slow_mo=0 if self.headless else 350)
        ctx = browser.new_context()
        page = ctx.new_page()
        # Network allowlist at the BROWSER level: anything not localhost is aborted.
        page.route(
            "**/*",
            lambda route: route.continue_()
            if (urlparse(route.request.url).hostname or "") in ALLOWED_HOSTS
            else route.abort(),
        )
        return browser, page

    def _goto(self, page, url: str, guard: Guard) -> None:
        assert_allowed(url)
        guard()
        resp = page.goto(url, timeout=8000)
        if resp is not None and resp.status >= 500:
            raise PortalError(f"portal returned {resp.status}")

    def _check_layout(self, page, guard: Guard) -> None:
        for f in EXPECTED_FIELDS:
            guard()
            if page.locator(f'[name="{f}"]').count() == 0:
                raise PortalChanged(f"The form no longer has the field '{f}'")

    def preflight(self, url: str, guard: Guard) -> None:
        from playwright.sync_api import Error as PWError, sync_playwright

        try:
            with sync_playwright() as p:
                browser, page = self._page(p)
                try:
                    self._goto(page, url, guard)
                    self._check_layout(page, guard)
                finally:
                    browser.close()
        except PWError as e:
            raise PortalError(str(e)) from e

    def submit(self, draft: dict, docs: dict[str, Path], guard: Guard, commit: Optional[Callable[[], None]] = None) -> str:
        from playwright.sync_api import Error as PWError, sync_playwright

        try:
            with sync_playwright() as p:
                browser, page = self._page(p)
                try:
                    self._goto(page, self.form_url(draft["student_ref"]), guard)
                    self._check_layout(page, guard)
                    for f, v in self._field_data(draft).items():
                        guard()
                        page.fill(f'[name="{f}"]', v)
                    for k, path in docs.items():
                        guard()
                        page.set_input_files(f'[name="doc_{k}"]', str(path))
                    guard()  # last chance to stop before the click
                    if commit:
                        commit()  # point of no return
                    resp_holder = {}
                    page.on("response", lambda r: resp_holder.setdefault("r", r) if r.request.method == "POST" else None)
                    page.click('button[type="submit"]')
                    page.wait_for_load_state("load", timeout=10000)
                    r = resp_holder.get("r")
                    if r is not None and r.status == 409:
                        raise PortalDuplicate("already received")
                    if r is not None and r.status >= 500:
                        raise PortalError(f"portal returned {r.status}")
                    ref = page.locator("#reference")
                    if ref.count() == 0:
                        raise PortalChanged("The confirmation page did not contain a reference number")
                    return ref.first.inner_text().strip()
                finally:
                    browser.close()
        except PWError as e:
            raise PortalError(str(e)) from e

    def get_status(self, reference: str, guard: Guard) -> str:
        from playwright.sync_api import Error as PWError, sync_playwright

        try:
            with sync_playwright() as p:
                browser, page = self._page(p)
                try:
                    self._goto(page, f"{self.base}/status/{reference}", guard)
                    el = page.locator("#status")
                    if el.count() == 0:
                        raise PortalChanged("The status page did not show a status")
                    return el.first.inner_text().strip()
                finally:
                    browser.close()
        except PWError as e:
            raise PortalError(str(e)) from e


def make_portal(settings: Settings):
    return HttpPortal(settings) if settings.browser_mode == "http" else PlaywrightPortal(settings)
