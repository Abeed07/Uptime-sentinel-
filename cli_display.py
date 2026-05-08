"""
Uptime Sentinel - cli_display.py
Renders a live status table in the terminal using Rich (if available)
or falls back to a plain-text renderer.
Refreshed every 10 seconds from the main loop.
"""

import logging
import os
from datetime import datetime, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from monitor import ServiceMonitor

logger = logging.getLogger("sentinel.cli")


# ─── Rich renderer ────────────────────────────────────────────────────────────

class RichCLIDisplay:
    """Uses the Rich library for a polished terminal table."""

    def __init__(self, monitor: "ServiceMonitor"):
        from rich.console import Console
        from rich.table import Table
        from rich.live import Live
        self._monitor = monitor
        self._console = Console()

    def render(self):
        from rich.table import Table
        from rich.text import Text

        table = Table(
            title=f"🛡️  Uptime Sentinel — {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}",
            show_header=True,
            header_style="bold cyan",
            border_style="bright_black",
            expand=True,
        )
        table.add_column("Service", style="bold white", min_width=20)
        table.add_column("Type", justify="center", min_width=6)
        table.add_column("Target", style="dim", min_width=30)
        table.add_column("Status", justify="center", min_width=8)
        table.add_column("RT (ms)", justify="right", min_width=8)
        table.add_column("Failures", justify="center", min_width=8)
        table.add_column("Avg RT (ms)", justify="right", min_width=10)

        states = self._monitor.get_all_states()
        for state in sorted(states, key=lambda s: s.name):
            result = state.last_check_result

            # Status badge
            if state.current_status.value == "UP":
                status_text = Text("● UP", style="bold green")
            elif state.current_status.value == "DOWN":
                status_text = Text("● DOWN", style="bold red")
            else:
                status_text = Text("● ???", style="dim yellow")

            # Response time
            if result and result.response_time_ms is not None:
                rt = f"{result.response_time_ms:.1f}"
                rt_style = "green" if result.response_time_ms < 500 else \
                           "yellow" if result.response_time_ms < 1500 else "red"
                rt_text = Text(rt, style=rt_style)
            else:
                rt_text = Text("—", style="dim")

            # Avg RT from rolling window
            trend = self._monitor.get_response_time_trend(state.name)
            avg_rt = f"{trend['avg_ms']:.1f}" if trend else "—"

            # Failures
            failures = str(state.consecutive_failures)
            fail_style = "red bold" if state.consecutive_failures >= 3 else \
                         "yellow" if state.consecutive_failures > 0 else "dim"

            table.add_row(
                state.name,
                state.service_type.value.upper(),
                state.target,
                status_text,
                rt_text,
                Text(failures, style=fail_style),
                avg_rt,
            )

        # Clear terminal and print fresh table
        self._console.clear()
        self._console.print(table)
        self._console.print(
            "[dim]Refreshing every 10s  |  Press Ctrl+C to quit[/dim]"
        )


# ─── Plain-text fallback ──────────────────────────────────────────────────────

class PlainCLIDisplay:
    """Simple terminal output when Rich is not installed."""

    def __init__(self, monitor: "ServiceMonitor"):
        self._monitor = monitor

    def render(self):
        states = self._monitor.get_all_states()
        os.system("cls" if os.name == "nt" else "clear")
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        print(f"{'='*70}")
        print(f"  Uptime Sentinel — {now}")
        print(f"{'='*70}")
        fmt = "{:<22} {:<6} {:<8} {:>8}ms  {:>8}"
        print(fmt.format("SERVICE", "TYPE", "STATUS", "RT", "FAILURES"))
        print("-" * 70)

        for state in sorted(states, key=lambda s: s.name):
            result = state.last_check_result
            rt = (
                f"{result.response_time_ms:.1f}"
                if result and result.response_time_ms is not None
                else "N/A"
            )
            print(fmt.format(
                state.name[:21],
                state.service_type.value.upper()[:5],
                state.current_status.value,
                rt,
                str(state.consecutive_failures),
            ))

        print(f"{'='*70}")
        print("Refreshing every 10s | Ctrl+C to quit")


# ─── Factory ──────────────────────────────────────────────────────────────────

class CLIDisplay:
    """
    Public wrapper that auto-selects Rich or plain-text renderer.
    Delegates .render() to whichever is available.
    """

    def __init__(self, monitor: "ServiceMonitor"):
        try:
            import rich  # noqa: F401
            self._display = RichCLIDisplay(monitor)
            logger.debug("Using Rich CLI renderer.")
        except ImportError:
            self._display = PlainCLIDisplay(monitor)
            logger.debug("Rich not installed; using plain CLI renderer.")

    def render(self):
        try:
            self._display.render()
        except Exception as e:
            logger.warning("CLI render error (non-fatal): %s", e)
