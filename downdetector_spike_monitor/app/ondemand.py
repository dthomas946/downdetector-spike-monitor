"""
Start another Home Assistant app (e.g. FlareSolverr) only while it's needed.

    app = OnDemandApp("db21ed7f_flaresolverr", ready_url="http://db21ed7f-flaresolverr:8191/")
    with app.lease():
        html = flaresolverr.get(url)     # app is guaranteed running here

Rules
- If the app is already running when we need it, we use it and never stop it
  (someone else - you, or another app - may depend on it).
- If we started it, we stop it once no lease has been held for `idle_stop` seconds,
  so back-to-back fetches (directory + homepage) don't start/stop it repeatedly.
- Needs `hassio_api: true` + `hassio_role: manager` in config.yaml; the Supervisor
  token arrives in the SUPERVISOR_TOKEN environment variable. Without it (e.g. running
  outside Home Assistant) the lease is a no-op and the app must already be running.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from contextlib import contextmanager
from typing import Optional

import httpx

log = logging.getLogger("dd.ondemand")

SUPERVISOR_URL = "http://supervisor"


class SupervisorClient:
    def __init__(self, token: Optional[str] = None, base: str = SUPERVISOR_URL, transport=None):
        self.token = token if token is not None else os.environ.get("SUPERVISOR_TOKEN", "")
        self._http = httpx.Client(base_url=base, timeout=120, transport=transport,
                                  headers={"Authorization": f"Bearer {self.token}"})

    @property
    def available(self) -> bool:
        return bool(self.token)

    def state(self, slug: str) -> str:
        r = self._http.get(f"/addons/{slug}/info")
        r.raise_for_status()
        return (r.json().get("data") or {}).get("state", "unknown")

    def start(self, slug: str):
        r = self._http.post(f"/addons/{slug}/start")
        if r.status_code >= 400:
            raise RuntimeError(f"supervisor start {slug}: {r.status_code} {r.text[:200]}")

    def stop(self, slug: str):
        r = self._http.post(f"/addons/{slug}/stop")
        if r.status_code >= 400:
            raise RuntimeError(f"supervisor stop {slug}: {r.status_code} {r.text[:200]}")


class OnDemandApp:
    def __init__(self, slug: str, ready_url: str = "", supervisor: Optional[SupervisorClient] = None,
                 idle_stop: float = 60.0, ready_timeout: float = 120.0, ready_check=None):
        self.slug = slug
        self.ready_url = ready_url
        self.sup = supervisor or SupervisorClient()
        self.idle_stop = idle_stop
        self.ready_timeout = ready_timeout
        self._ready_check = ready_check            # injectable for tests
        self._lock = threading.Lock()
        self._leases = 0
        self._we_started = False
        self._stop_timer: Optional[threading.Timer] = None
        self.last_started: Optional[float] = None
        self.last_stopped: Optional[float] = None

    @property
    def enabled(self) -> bool:
        return bool(self.slug) and self.sup.available

    # ----------------------------------------------------------------- lease
    @contextmanager
    def lease(self):
        if not self.enabled:
            yield
            return
        self._acquire()
        try:
            yield
        finally:
            self._release()

    def _acquire(self):
        with self._lock:
            self._leases += 1
            if self._stop_timer:
                self._stop_timer.cancel()
                self._stop_timer = None
            try:
                state = self.sup.state(self.slug)
            except Exception as e:  # noqa: BLE001
                log.warning("could not read %s state (%s); assuming it is running", self.slug, e)
                return
            if state != "started":
                log.info("starting %s on demand", self.slug)
                self.sup.start(self.slug)
                self._we_started = True
                self.last_started = time.time()
        self._wait_ready()

    def _release(self):
        with self._lock:
            self._leases = max(0, self._leases - 1)
            if self._leases == 0 and self._we_started:
                self._stop_timer = threading.Timer(self.idle_stop, self._stop_if_idle)
                self._stop_timer.daemon = True
                self._stop_timer.start()

    def _stop_if_idle(self):
        with self._lock:
            self._stop_timer = None
            if self._leases or not self._we_started:
                return
            try:
                log.info("stopping %s (idle %.0fs)", self.slug, self.idle_stop)
                self.sup.stop(self.slug)
                self.last_stopped = time.time()
            except Exception as e:  # noqa: BLE001
                log.warning("could not stop %s: %s", self.slug, e)
            self._we_started = False

    def stop_now(self):
        """Used on shutdown: don't leave an app we started running."""
        with self._lock:
            if self._stop_timer:
                self._stop_timer.cancel()
                self._stop_timer = None
            self._leases = 0
        self._stop_if_idle()

    # ----------------------------------------------------------------- ready
    def _is_ready(self) -> bool:
        if self._ready_check:
            return self._ready_check()
        if not self.ready_url:
            return True
        try:
            return httpx.get(self.ready_url, timeout=5).status_code < 500
        except Exception:  # noqa: BLE001
            return False

    def _wait_ready(self):
        deadline = time.time() + self.ready_timeout
        while time.time() < deadline:
            if self._is_ready():
                return
            time.sleep(2)
        raise RuntimeError(f"{self.slug} did not become ready within {self.ready_timeout:.0f}s")

    def status(self) -> dict:
        state = None
        if self.enabled:
            try:
                state = self.sup.state(self.slug)
            except Exception:  # noqa: BLE001
                state = "unknown"
        return {"slug": self.slug, "on_demand": self.enabled, "state": state,
                "started_by_monitor": self._we_started, "leases": self._leases}
