"""Lightweight live terminal dashboard for /butler/status and /butler/events."""

from __future__ import annotations

import argparse
from collections import deque
from datetime import datetime
import json
import sys
from typing import Any, Optional

import rclpy
from rclpy.node import Node
from rclpy.utilities import remove_ros_args
from std_msgs.msg import String


class ButlerStatusMonitor(Node):
    """Subscribes to /butler/status and /butler/events and renders a live dashboard."""

    def __init__(
        self,
        *,
        status_topic: str = "/butler/status",
        events_topic: str = "/butler/events",
        plain_mode: bool = False,
        max_events: int = 8,
    ) -> None:
        super().__init__("butler_status_monitor")
        self._plain_mode = plain_mode
        self._latest_status: Optional[dict[str, Any]] = None
        self._recent_events: deque[dict[str, Any]] = deque(maxlen=max_events)
        self._dirty = True

        self.create_subscription(String, status_topic, self._on_status, 10)
        self.create_subscription(String, events_topic, self._on_event, 50)
        self.create_timer(0.5, self._render_if_needed)

    def _on_status(self, msg: String) -> None:
        try:
            self._latest_status = json.loads(msg.data)
            self._dirty = True
        except json.JSONDecodeError:
            pass

    def _on_event(self, msg: String) -> None:
        try:
            self._recent_events.append(json.loads(msg.data))
            self._dirty = True
        except json.JSONDecodeError:
            pass

    def _render_if_needed(self) -> None:
        if not self._dirty:
            return
        self._dirty = False

        output = self.format_dashboard()
        if not self._plain_mode:
            sys.stdout.write("\033[2J\033[H")
        else:
            sys.stdout.write("\n")
        sys.stdout.write(output + "\n")
        sys.stdout.flush()

    def format_dashboard(self) -> str:
        """Render current status, table states, stats, and recent events as text."""
        lines = [
            "========================================================================",
            "                 FRENCH DOOR BUTLER — LIVE STATUS MONITOR               ",
            "========================================================================",
        ]
        if self._latest_status is None:
            lines.append("Waiting for /butler/status messages...")
        else:
            st = self._latest_status
            dist = st.get("distance_remaining_m")
            dist_str = f"{dist:.2f} m" if isinstance(dist, (int, float)) else "-"
            lines.extend(
                [
                    f"State        : {st.get('state', '-')}",
                    f"Order ID     : {st.get('current_order_id') or '-'} "
                    f"({st.get('current_order_status') or '-'})",
                    f"Target       : {st.get('current_target') or '-'} "
                    f"(remaining: {dist_str})",
                    f"Has Food     : {st.get('has_food', False)} | "
                    f"Require Confirm: {st.get('require_confirmation', False)} | "
                    f"Queued: {st.get('pending_orders_count', 0)}",
                    f"Gen IDs      : nav={st.get('goal_generation_id', 0)}, "
                    f"timer={st.get('timer_generation_id', 0)}",
                ]
            )

            table_statuses = st.get("table_statuses") or {}
            lines.append("-" * 72)
            if table_statuses:
                formatted_tables = ", ".join(
                    f"{tbl}={val}" for tbl, val in table_statuses.items()
                )
                lines.append(f"Table Status : {formatted_tables}")
            else:
                lines.append("Table Status : (no active order)")

            last = st.get("last_completed_order")
            if isinstance(last, dict):
                lines.append(
                    f"Last Order   : {last.get('order_id')} [{last.get('status')}] "
                    f"delivered={last.get('delivered_tables')} "
                    f"cancelled={last.get('cancelled_tables')} "
                    f"timed_out={last.get('timed_out_tables')} "
                    f"return={last.get('return_destination')}"
                )

            stats = st.get("stats") or {}
            lines.append("-" * 72)
            lines.append(
                "Stats        : "
                f"orders={stats.get('total_orders', 0)} "
                f"(done={stats.get('completed_orders', 0)}, "
                f"partial={stats.get('partially_completed_orders', 0)}, "
                f"cancel={stats.get('cancelled_orders', 0)}, "
                f"fail={stats.get('failed_orders', 0)})"
            )
            lines.append(
                "Counters     : "
                f"tables_delivered={stats.get('tables_delivered', 0)}, "
                f"kitchen_timeouts={stats.get('kitchen_timeouts', 0)}, "
                f"kitchen_returns={stats.get('kitchen_returns', 0)}, "
                f"home_returns={stats.get('home_returns', 0)}"
            )

        lines.append("-" * 72)
        lines.append("Recent Events:")
        if not self._recent_events:
            lines.append("  (none yet)")
        else:
            for ev in self._recent_events:
                ts = ev.get("timestamp")
                ts_str = (
                    datetime.fromtimestamp(ts).strftime("%H:%M:%S")
                    if isinstance(ts, (int, float))
                    else "--:--:--"
                )
                oid = ev.get("order_id") or "-"
                tgt = ev.get("target") or "-"
                lines.append(
                    f"  [{ts_str}] {ev.get('event_type', '?'):<28} "
                    f"order={oid} target={tgt}"
                )
        lines.append("=" * 72)
        return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    """CLI entry point for status_monitor."""
    cli_args = remove_ros_args(args=argv if argv is not None else sys.argv)
    parser = argparse.ArgumentParser(
        description="Live terminal status monitor for french_door_butler."
    )
    parser.add_argument(
        "--plain",
        action="store_true",
        help="Disable ANSI screen clearing (auto-enabled when stdout is not a TTY)",
    )
    parsed = parser.parse_args(cli_args[1:])
    plain_mode = parsed.plain or (not sys.stdout.isatty())

    rclpy.init(args=argv)
    monitor: Optional[ButlerStatusMonitor] = None
    try:
        if rclpy.ok():
            monitor = ButlerStatusMonitor(plain_mode=plain_mode)
            rclpy.spin(monitor)
    except KeyboardInterrupt:
        pass
    except Exception:
        if rclpy.ok():
            raise
    finally:
        if monitor is not None:
            monitor.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
