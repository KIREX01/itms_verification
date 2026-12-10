"""Circuit breakers for the services CLOSE depends on (ITMS portal, email, central server).

Why: when ITMS is down, every page, sync job and the offline sender used to wait out its own
timeouts and retries (up to ~90 s each), so pages hung and work piled up. A breaker notices the
outage once and makes everyone fail fast until the service is back.

States
- CLOSED:    calls go through. Each failed call (after its own retries) adds one failure.
- OPEN:      after `failure_threshold` failures in a row, calls fail at once with CircuitOpenError
             for `reset_seconds`.
- HALF_OPEN: after the wait, ONE caller is let through as a test. Success closes the breaker;
             failure opens it again. Everyone else keeps failing fast meanwhile.

Only outages count (timeouts, connection errors, HTTP 429/502/503/504). A wrong password, an expired
ITMS sign-in or a validation error is the caller's problem, not an outage.

State lives in this process (production runs one web process with threads; the terminal app and
background processes keep their own). Administrators can see, reset or force-open breakers in
Backoffice > Services; thresholds are settings `breaker.<name>.failure_threshold` / `.reset_seconds`;
the feature flag `resilience.circuit_breakers` turns them all off.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, Optional

import requests

logger = logging.getLogger(__name__)

CLOSED, OPEN, HALF_OPEN = "CLOSED", "OPEN", "HALF_OPEN"

# name -> (label, failure threshold, seconds to wait before a test call)
REGISTRY: Dict[str, tuple] = {
    "itms": ("ITMS portal", 3, 60),
    "email": ("Email (Resend)", 3, 300),
    "central": ("Central server", 3, 120),
}


class CircuitOpenError(requests.exceptions.ConnectionError):
    """Raised instead of calling a service whose breaker is open. Callers that already handle a
    network failure (requests.RequestException / ConnectionError) handle this the same way."""

    def __init__(self, breaker: "CircuitBreaker"):
        self.breaker_name = breaker.name
        self.retry_in = breaker.seconds_until_retry()
        super().__init__(breaker.message())


_enabled_cache = {"value": True, "at": 0.0}


def breakers_enabled() -> bool:
    """Feature flag resilience.circuit_breakers (default on), read at most every 30 s."""
    now = time.time()
    if now - _enabled_cache["at"] > 30:
        try:
            from governance.services import flags
            _enabled_cache["value"] = bool(flags.get_flag("resilience.circuit_breakers", default=True))
        except Exception:
            _enabled_cache["value"] = True
        _enabled_cache["at"] = now
    return _enabled_cache["value"]


class CircuitBreaker:
    def __init__(self, name: str, label: str, failure_threshold: int, reset_seconds: float):
        self.name, self.label = name, label
        self._default_threshold, self._default_reset = failure_threshold, reset_seconds
        self._lock = threading.Lock()
        self.state = CLOSED
        self.failures = 0
        self.open_until = 0.0
        self.opened_at = 0.0
        self.trips = 0
        self.forced_until = 0.0
        self.forced_reason = ""
        self.probe_started = 0.0
        self.last_failure = ""
        self.last_failure_at = 0.0
        self.last_success_at = 0.0

    # ---------------------------------------------------------------- settings
    def _setting(self, suffix: str, default: float) -> float:
        try:
            from core.services import config_service
            return float(config_service.get_setting(f"breaker.{self.name}.{suffix}", default) or default)
        except Exception:
            return float(default)

    @property
    def failure_threshold(self) -> int:
        return max(1, int(self._setting("failure_threshold", self._default_threshold)))

    @property
    def reset_seconds(self) -> float:
        return max(5.0, self._setting("reset_seconds", self._default_reset))

    # ---------------------------------------------------------------- gate
    def allow(self) -> bool:
        """True if a call may go ahead now. In HALF_OPEN only the single test call gets True."""
        if not breakers_enabled():
            return True
        now = time.time()
        with self._lock:
            if self.forced_until > now:
                return False
            if self.state == CLOSED:
                return True
            if self.state == OPEN:
                if now < self.open_until:
                    return False
                self.state, self.probe_started = HALF_OPEN, now
                logger.info("Circuit %s: testing whether %s is back.", self.name, self.label)
                return True
            # HALF_OPEN: one test call at a time; a test that never reported back is replaced.
            if now - self.probe_started > self.reset_seconds:
                self.probe_started = now
                return True
            return False

    def check(self) -> None:
        """Raises CircuitOpenError when a call may not go ahead."""
        if not self.allow():
            raise CircuitOpenError(self)

    def is_open(self) -> bool:
        """Read-only: True while calls are being refused (does not take the test call)."""
        if not breakers_enabled():
            return False
        now = time.time()
        with self._lock:
            return self.forced_until > now or (self.state == OPEN and now < self.open_until) or self.state == HALF_OPEN

    # ---------------------------------------------------------------- results
    def record_success(self) -> None:
        with self._lock:
            if self.state != CLOSED:
                logger.info("Circuit %s closed: %s is answering again.", self.name, self.label)
            self.state, self.failures, self.open_until, self.probe_started = CLOSED, 0, 0.0, 0.0
            self.last_success_at = time.time()

    def record_failure(self, reason: Any = "") -> None:
        now = time.time()
        with self._lock:
            self.failures += 1
            self.last_failure, self.last_failure_at = str(reason)[:300], now
            if self.state == HALF_OPEN or self.failures >= self.failure_threshold:
                if self.state != OPEN:
                    self.trips += 1
                    self.opened_at = now
                    logger.warning("Circuit %s OPEN for %.0fs after %d failure(s): %s",
                                   self.name, self.reset_seconds, self.failures, self.last_failure)
                self.state, self.open_until, self.probe_started = OPEN, now + self.reset_seconds, 0.0

    def release_probe(self) -> None:
        """The test call ended without telling us anything about the service: let another caller test."""
        with self._lock:
            if self.state == HALF_OPEN:
                self.probe_started = 0.0

    # ---------------------------------------------------------------- admin
    def reset(self) -> None:
        with self._lock:
            self.state, self.failures, self.open_until, self.probe_started = CLOSED, 0, 0.0, 0.0
            self.forced_until, self.forced_reason = 0.0, ""

    def force_open(self, minutes: float, reason: str = "") -> None:
        with self._lock:
            self.forced_until = time.time() + max(1.0, float(minutes)) * 60
            self.forced_reason = reason[:200]

    # ---------------------------------------------------------------- reporting
    def seconds_until_retry(self) -> int:
        now = time.time()
        until = max(self.forced_until, self.open_until if self.state == OPEN else 0.0)
        return max(0, int(round(until - now)))

    def message(self) -> str:
        wait = self.seconds_until_retry()
        if self.forced_until > time.time():
            return f"{self.label} is switched off by the administrator for {max(1, wait // 60)} more minute(s)."
        return (f"{self.label} is not responding. CLOSE will try again in {wait} s; "
                f"until then work is kept locally." if wait else f"{self.label} is not responding.")

    def status(self) -> Dict[str, Any]:
        now = time.time()
        forced = self.forced_until > now
        state = "FORCED_OPEN" if forced else (CLOSED if self.state == OPEN and now >= self.open_until else self.state)
        if self.state == OPEN and now >= self.open_until and not forced:
            state = "READY_TO_TEST"
        return {
            "name": self.name, "label": self.label, "state": state,
            "failures": self.failures, "failure_threshold": self.failure_threshold,
            "reset_seconds": int(self.reset_seconds), "retry_in": self.seconds_until_retry(),
            "trips": self.trips, "last_failure": self.last_failure,
            "last_failure_at": _iso(self.last_failure_at), "last_success_at": _iso(self.last_success_at),
            "opened_at": _iso(self.opened_at), "forced_reason": self.forced_reason if forced else "",
            "enabled": breakers_enabled(),
        }


def _iso(ts: float) -> Optional[str]:
    if not ts:
        return None
    from datetime import datetime, timezone as tz
    return datetime.fromtimestamp(ts, tz.utc).isoformat()


_breakers: Dict[str, CircuitBreaker] = {}
_registry_lock = threading.Lock()


def get(name: str) -> CircuitBreaker:
    with _registry_lock:
        if name not in _breakers:
            label, threshold, reset = REGISTRY.get(name, (name, 3, 60))
            _breakers[name] = CircuitBreaker(name, label, threshold, reset)
        return _breakers[name]


def all_status() -> list:
    return [get(name).status() for name in REGISTRY]


OUTAGE_STATUS_CODES = frozenset({429, 502, 503, 504})
OUTAGE_EXCEPTIONS = (requests.exceptions.ConnectionError, requests.exceptions.Timeout,
                     requests.exceptions.ChunkedEncodingError, ConnectionResetError)
