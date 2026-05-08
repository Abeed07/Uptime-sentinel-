"""
Uptime Sentinel - monitor.py
Performs HTTP and ICMP (ping) checks, tracks consecutive failures,
manages UP/DOWN state transitions, and triggers alerts.
"""

import logging
import socket
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Optional
import threading

import requests

logger = logging.getLogger("sentinel.monitor")


# ─── Enums & Data Structures ─────────────────────────────────────────────────

class ServiceType(str, Enum):
    HTTP = "http"
    PING = "ping"


class ServiceStatus(str, Enum):
    UP = "UP"
    DOWN = "DOWN"
    UNKNOWN = "UNKNOWN"


@dataclass
class CheckResult:
    """Holds the outcome of a single service check."""
    service_name: str
    service_type: ServiceType
    target: str                        # URL or IP
    status: ServiceStatus
    response_time_ms: Optional[float]  # None on hard failure
    status_code: Optional[int]         # HTTP checks only
    error_message: Optional[str]
    checked_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def is_success(self) -> bool:
        return self.status == ServiceStatus.UP


@dataclass
class ServiceState:
    """
    Runtime state for a single monitored service.
    Tracks consecutive failures, current status, and last-alert timestamps
    to implement debouncing and cooldown logic.
    """
    name: str
    target: str
    service_type: ServiceType
    current_status: ServiceStatus = ServiceStatus.UNKNOWN
    consecutive_failures: int = 0
    last_alert_sent_at: Optional[datetime] = None
    down_since: Optional[datetime] = None
    last_check_result: Optional[CheckResult] = None
    response_times: list = field(default_factory=list)  # rolling window for trend


# ─── Individual Checkers ──────────────────────────────────────────────────────

class HttpChecker:
    """Performs an HTTP(S) GET check against a URL."""

    TIMEOUT_SECONDS = 10

    def check(self, service_name: str, url: str) -> CheckResult:
        """
        Send a GET request and evaluate the response.
        Returns a CheckResult with timing, status code, and UP/DOWN status.
        """
        start = time.perf_counter()
        try:
            response = requests.get(
                url,
                timeout=self.TIMEOUT_SECONDS,
                allow_redirects=True,
                headers={"User-Agent": "UptimeSentinel/1.0"},
            )
            elapsed_ms = (time.perf_counter() - start) * 1000

            # Treat 2xx and 3xx as UP; 4xx/5xx as DOWN
            is_up = response.status_code < 400
            return CheckResult(
                service_name=service_name,
                service_type=ServiceType.HTTP,
                target=url,
                status=ServiceStatus.UP if is_up else ServiceStatus.DOWN,
                response_time_ms=round(elapsed_ms, 2),
                status_code=response.status_code,
                error_message=None if is_up else f"HTTP {response.status_code}",
            )

        except requests.exceptions.ConnectionError as e:
            elapsed_ms = (time.perf_counter() - start) * 1000
            return CheckResult(
                service_name=service_name,
                service_type=ServiceType.HTTP,
                target=url,
                status=ServiceStatus.DOWN,
                response_time_ms=round(elapsed_ms, 2),
                status_code=None,
                error_message=f"Connection error: {e}",
            )
        except requests.exceptions.Timeout:
            elapsed_ms = (time.perf_counter() - start) * 1000
            return CheckResult(
                service_name=service_name,
                service_type=ServiceType.HTTP,
                target=url,
                status=ServiceStatus.DOWN,
                response_time_ms=round(elapsed_ms, 2),
                status_code=None,
                error_message=f"Timeout after {self.TIMEOUT_SECONDS}s",
            )
        except Exception as e:
            return CheckResult(
                service_name=service_name,
                service_type=ServiceType.HTTP,
                target=url,
                status=ServiceStatus.DOWN,
                response_time_ms=None,
                status_code=None,
                error_message=f"Unexpected error: {e}",
            )


class PingChecker:
    """
    Performs an ICMP ping check.
    Uses ping3 if available, falls back to a TCP socket connect on port 80/443.
    """

    TIMEOUT_SECONDS = 5
    FALLBACK_PORT = 80

    def check(self, service_name: str, host: str) -> CheckResult:
        """Ping host via ICMP (ping3) or TCP fallback."""
        # Attempt ping3 first
        try:
            import ping3
            ping3.EXCEPTIONS = True
            start = time.perf_counter()
            rtt = ping3.ping(host, timeout=self.TIMEOUT_SECONDS, unit="ms")
            elapsed_ms = (time.perf_counter() - start) * 1000

            if rtt is None or rtt is False:
                return CheckResult(
                    service_name=service_name,
                    service_type=ServiceType.PING,
                    target=host,
                    status=ServiceStatus.DOWN,
                    response_time_ms=round(elapsed_ms, 2),
                    status_code=None,
                    error_message="No ICMP response (host unreachable or filtered)",
                )

            return CheckResult(
                service_name=service_name,
                service_type=ServiceType.PING,
                target=host,
                status=ServiceStatus.UP,
                response_time_ms=round(float(rtt), 2),
                status_code=None,
                error_message=None,
            )

        except ImportError:
            logger.debug("ping3 not available, using TCP fallback for %s", host)
            return self._tcp_fallback(service_name, host)

        except PermissionError:
            logger.warning(
                "ICMP ping requires root/admin privileges for %s; using TCP fallback.", host
            )
            return self._tcp_fallback(service_name, host)

        except Exception as e:
            return CheckResult(
                service_name=service_name,
                service_type=ServiceType.PING,
                target=host,
                status=ServiceStatus.DOWN,
                response_time_ms=None,
                status_code=None,
                error_message=f"Ping error: {e}",
            )

    def _tcp_fallback(self, service_name: str, host: str) -> CheckResult:
        """TCP connect to port 80 as a connectivity proxy."""
        start = time.perf_counter()
        try:
            with socket.create_connection((host, self.FALLBACK_PORT), timeout=self.TIMEOUT_SECONDS):
                elapsed_ms = (time.perf_counter() - start) * 1000
                return CheckResult(
                    service_name=service_name,
                    service_type=ServiceType.PING,
                    target=host,
                    status=ServiceStatus.UP,
                    response_time_ms=round(elapsed_ms, 2),
                    status_code=None,
                    error_message=None,
                )
        except (socket.timeout, ConnectionRefusedError, OSError) as e:
            elapsed_ms = (time.perf_counter() - start) * 1000
            return CheckResult(
                service_name=service_name,
                service_type=ServiceType.PING,
                target=host,
                status=ServiceStatus.DOWN,
                response_time_ms=round(elapsed_ms, 2),
                status_code=None,
                error_message=f"TCP fallback failed: {e}",
            )


# ─── Main Monitor Orchestrator ────────────────────────────────────────────────

RESPONSE_TIME_WINDOW = 60  # keep last N samples for trend analysis


class ServiceMonitor:
    """
    Orchestrates all service checks, manages state machines per service,
    applies failure thresholds, and triggers alerts.

    Failure logic:
      - Failures 1 and 2: silently increment counter
      - Failure 3+:       mark DOWN, send alert (subject to cooldown)
      - Recovery:         mark UP,   send recovery alert, reset counter
    """

    def __init__(
        self,
        services: list[dict],
        db,
        alert_manager,
        failure_threshold: int = 3,
        alert_cooldown_seconds: int = 300,
    ):
        self.failure_threshold = failure_threshold
        self.alert_cooldown_seconds = alert_cooldown_seconds
        self.db = db
        self.alert_manager = alert_manager
        self._lock = threading.Lock()

        self._http_checker = HttpChecker()
        self._ping_checker = PingChecker()

        # Build state objects for every configured service
        self._states: dict[str, ServiceState] = {}
        for svc in services:
            stype = ServiceType(svc.get("type", "http").lower())
            self._states[svc["name"]] = ServiceState(
                name=svc["name"],
                target=svc["target"],
                service_type=stype,
            )

        logger.info(
            "ServiceMonitor initialised with %d service(s), threshold=%d, cooldown=%ds",
            len(self._states),
            self.failure_threshold,
            self.alert_cooldown_seconds,
        )

    # ── Public API ────────────────────────────────────────────────────────────

    def run_all_checks(self):
        """
        Entry point called by the scheduler.
        Runs checks concurrently using threads for speed, then processes results
        serially to avoid race conditions on shared state.
        """
        logger.info("─── Running checks for %d service(s) ───", len(self._states))
        results: list[CheckResult] = []
        threads = []

        def _do_check(state: ServiceState):
            result = self._perform_check(state)
            results.append(result)

        # Kick off all checks in parallel
        for state in self._states.values():
            t = threading.Thread(target=_do_check, args=(state,), daemon=True)
            threads.append(t)
            t.start()

        for t in threads:
            t.join(timeout=30)  # never block forever

        # Process results serially
        for result in results:
            self._process_result(result)

    def get_all_states(self) -> list[ServiceState]:
        """Return a snapshot of all service states (for CLI / dashboard)."""
        with self._lock:
            return list(self._states.values())

    def get_response_time_trend(self, service_name: str) -> dict:
        """
        Return basic response-time statistics for a service.
        Used by the dashboard and CLI.
        """
        state = self._states.get(service_name)
        if not state or not state.response_times:
            return {}
        times = state.response_times
        return {
            "samples": len(times),
            "avg_ms": round(sum(times) / len(times), 2),
            "min_ms": round(min(times), 2),
            "max_ms": round(max(times), 2),
            "last_ms": round(times[-1], 2),
        }

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _perform_check(self, state: ServiceState) -> CheckResult:
        """Dispatch to the correct checker based on service type."""
        try:
            if state.service_type == ServiceType.HTTP:
                return self._http_checker.check(state.name, state.target)
            elif state.service_type == ServiceType.PING:
                return self._ping_checker.check(state.name, state.target)
            else:
                raise ValueError(f"Unknown service type: {state.service_type}")
        except Exception as e:
            # Safety net — should never reach here, but log and return DOWN
            logger.exception("Unhandled exception checking %s", state.name)
            return CheckResult(
                service_name=state.name,
                service_type=state.service_type,
                target=state.target,
                status=ServiceStatus.DOWN,
                response_time_ms=None,
                status_code=None,
                error_message=f"Internal monitor error: {e}",
            )

    def _process_result(self, result: CheckResult):
        """
        Core state machine:
          - Update response-time rolling window
          - Persist the raw check result to the DB
          - Apply failure/recovery logic and send alerts where warranted
        """
        with self._lock:
            state = self._states[result.service_name]
            state.last_check_result = result

            # Update rolling response-time window
            if result.response_time_ms is not None:
                state.response_times.append(result.response_time_ms)
                if len(state.response_times) > RESPONSE_TIME_WINDOW:
                    state.response_times.pop(0)

            # Persist to DB
            self.db.insert_check_log(result)

            # Log to file/stdout
            self._log_result(result, state)

            # ── State machine ────────────────────────────────────────────────
            if result.is_success():
                self._handle_success(state, result)
            else:
                self._handle_failure(state, result)

    def _handle_success(self, state: ServiceState, result: CheckResult):
        """Process a successful check. Send recovery alert if previously DOWN."""
        was_down = state.current_status == ServiceStatus.DOWN

        state.consecutive_failures = 0
        state.current_status = ServiceStatus.UP

        if was_down:
            downtime_seconds = None
            if state.down_since:
                downtime_seconds = int(
                    (result.checked_at - state.down_since).total_seconds()
                )
            state.down_since = None
            logger.info("✅ RECOVERY: %s is back UP (downtime: %ss)",
                        state.name, downtime_seconds)
            self.db.update_service_status(state.name, ServiceStatus.UP)
            self.alert_manager.send_recovery_alert(state, result, downtime_seconds)
            state.last_alert_sent_at = datetime.now(timezone.utc)

    def _handle_failure(self, state: ServiceState, result: CheckResult):
        """
        Process a failed check.
        Only alert after failure_threshold consecutive failures.
        Respect cooldown to avoid alert spam.
        """
        state.consecutive_failures += 1
        logger.warning(
            "⚠️  FAILURE #%d for %s: %s",
            state.consecutive_failures,
            state.name,
            result.error_message,
        )

        if state.consecutive_failures >= self.failure_threshold:
            # Mark as DOWN (might already be, but be explicit)
            first_confirmed_down = state.current_status != ServiceStatus.DOWN
            state.current_status = ServiceStatus.DOWN

            if first_confirmed_down:
                state.down_since = result.checked_at
                self.db.update_service_status(state.name, ServiceStatus.DOWN)

            # Check alert cooldown
            if self._should_send_alert(state):
                logger.error(
                    "🔴 ALERT: %s is DOWN (consecutive failures: %d). Error: %s",
                    state.name,
                    state.consecutive_failures,
                    result.error_message,
                )
                self.alert_manager.send_down_alert(state, result)
                state.last_alert_sent_at = datetime.now(timezone.utc)
            else:
                logger.info(
                    "Alert suppressed for %s (cooldown active, %ds remaining)",
                    state.name,
                    self._cooldown_remaining(state),
                )
        else:
            logger.info(
                "Service %s failed (%d/%d); not yet alerting.",
                state.name,
                state.consecutive_failures,
                self.failure_threshold,
            )

    def _should_send_alert(self, state: ServiceState) -> bool:
        """Return True if enough time has elapsed since the last alert."""
        if state.last_alert_sent_at is None:
            return True
        elapsed = (
            datetime.now(timezone.utc) - state.last_alert_sent_at
        ).total_seconds()
        return elapsed >= self.alert_cooldown_seconds

    def _cooldown_remaining(self, state: ServiceState) -> int:
        if state.last_alert_sent_at is None:
            return 0
        elapsed = (
            datetime.now(timezone.utc) - state.last_alert_sent_at
        ).total_seconds()
        return max(0, int(self.alert_cooldown_seconds - elapsed))

    @staticmethod
    def _log_result(result: CheckResult, state: ServiceState):
        icon = "✅" if result.is_success() else "❌"
        rt = f"{result.response_time_ms}ms" if result.response_time_ms is not None else "N/A"
        code = f" [{result.status_code}]" if result.status_code else ""
        logger.info(
            "%s %s (%s)%s  rt=%s  failures=%d",
            icon,
            result.service_name,
            result.target,
            code,
            rt,
            state.consecutive_failures,
        )
