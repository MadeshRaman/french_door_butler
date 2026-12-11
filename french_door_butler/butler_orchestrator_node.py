"""ROS 2 Humble Nav2 orchestrator node for french_door_butler."""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass
from typing import Any, Optional

from action_msgs.msg import GoalStatus
from geometry_msgs.msg import PoseStamped
from lifecycle_msgs.srv import GetState
from nav2_msgs.action import NavigateToPose
import rclpy
from rclpy.action import ActionClient
from rclpy.action.client import ClientGoalHandle
from rclpy.node import Node
from std_msgs.msg import String

from french_door_butler.location_manager import (
    DEFAULT_KITCHEN_TIMEOUT_SEC,
    DEFAULT_LOCATIONS,
    DEFAULT_MAX_NAV_RETRIES,
    DEFAULT_TABLE_TIMEOUT_SEC,
    LocationConfigError,
    LocationManager,
)
from french_door_butler.models import Pose2D
from french_door_butler.state_machine import (
    ButlerStateMachine,
    NavigationDirective,
    OrchestratorState,
    StateEvent,
    TimerDirective,
    TransitionResult,
    parse_cancel_payload,
    parse_confirm_payload,
    parse_order_submission_ex,
    parse_recover_payload,
)


@dataclass
class NavGoalContext:
    """Tracks an active Nav2 goal attempt and its generation guard."""

    generation_id: int
    order_id: str
    target_name: str
    phase: OrchestratorState
    retries_used: int = 0
    goal_dispatched: bool = False
    failure_handled: bool = False


def yaw_to_quaternion(yaw: float) -> tuple[float, float, float, float]:
    """Convert planar yaw angle (rad) to quaternion (x, y, z, w)."""
    half_yaw = 0.5 * float(yaw)
    return (0.0, 0.0, math.sin(half_yaw), math.cos(half_yaw))


class ButlerOrchestratorNode(Node):
    """Coordinates delivery orders with Nav2 NavigateToPose without blocking callbacks."""

    def __init__(self) -> None:
        super().__init__("butler_orchestrator")

        self._declare_parameters()
        self._location_manager = self._build_location_manager()

        self._submit_order_topic: str = self.get_parameter("submit_order_topic").value
        self._confirm_order_topic: str = self.get_parameter("confirm_order_topic").value
        self._cancel_order_topic: str = self.get_parameter("cancel_order_topic").value
        self._recover_order_topic: str = self.get_parameter("recover_order_topic").value
        self._status_topic: str = self.get_parameter("status_topic").value
        self._events_topic: str = self.get_parameter("events_topic").value
        self._navigate_action_name: str = self.get_parameter(
            "navigate_action_name"
        ).value
        self._map_frame: str = self.get_parameter("map_frame").value
        self._require_confirmation: bool = bool(
            self.get_parameter("require_confirmation").value
        )
        self._wait_for_nav2_active: bool = bool(
            self.get_parameter("wait_for_nav2_active").value
        )
        self._bt_navigator_state_service: str = str(
            self.get_parameter("bt_navigator_state_service").value
        )
        self._nav2_readiness_timeout_sec: float = float(
            self.get_parameter("nav2_readiness_timeout_sec").value
        )
        self._status_publish_rate_hz: float = float(
            self.get_parameter("status_publish_rate_hz").value
        )

        self._state_machine = ButlerStateMachine(
            location_manager=self._location_manager,
            require_confirmation=self._require_confirmation,
        )
        self._active_goal_handle: Optional[ClientGoalHandle] = None
        self._active_nav_context: Optional[NavGoalContext] = None
        self._pending_nav_retry_timer = None
        self._active_confirmation_timer = None
        self._last_feedback_distance: Optional[float] = None
        self._nav2_active: bool = False
        self._bt_state_probe_in_flight: bool = False
        self._nav2_wait_started_at: Optional[float] = None
        self._last_wait_event_at: Optional[float] = None
        self._shutting_down: bool = False

        self._status_pub = self.create_publisher(String, self._status_topic, 10)
        self._events_pub = self.create_publisher(String, self._events_topic, 10)
        self._order_sub = self.create_subscription(
            String,
            self._submit_order_topic,
            self._on_order_submit,
            10,
        )
        self._confirm_sub = self.create_subscription(
            String,
            self._confirm_order_topic,
            self._on_order_confirm,
            10,
        )
        self._cancel_sub = self.create_subscription(
            String,
            self._cancel_order_topic,
            self._on_order_cancel,
            10,
        )
        self._recover_sub = self.create_subscription(
            String,
            self._recover_order_topic,
            self._on_order_recover,
            10,
        )
        self._nav_client: ActionClient = ActionClient(
            self,
            NavigateToPose,
            self._navigate_action_name,
        )
        self._bt_state_client = self.create_client(
            GetState, self._bt_navigator_state_service
        )

        period = (
            1.0 / self._status_publish_rate_hz
            if self._status_publish_rate_hz > 0.0
            else 1.0
        )
        self._status_timer = self.create_timer(period, self._publish_status)

        self.get_logger().info(
            "ButlerOrchestratorNode ready "
            f"(submit={self._submit_order_topic}, confirm={self._confirm_order_topic}, "
            f"cancel={self._cancel_order_topic}, nav={self._navigate_action_name}, "
            f"require_confirmation={self._require_confirmation})"
        )
        self._publish_event(
            "NODE_STARTED",
            details={"locations": self._location_manager.list_locations()},
        )
        self._publish_status()

    def _declare_parameters(self) -> None:
        self.declare_parameter("submit_order_topic", "/butler/orders/submit")
        self.declare_parameter("confirm_order_topic", "/butler/orders/confirm")
        self.declare_parameter("cancel_order_topic", "/butler/orders/cancel")
        self.declare_parameter("recover_order_topic", "/butler/orders/recover")
        self.declare_parameter("status_topic", "/butler/status")
        self.declare_parameter("events_topic", "/butler/events")
        self.declare_parameter("navigate_action_name", "/navigate_to_pose")
        self.declare_parameter("wait_for_nav2_active", True)
        self.declare_parameter("bt_navigator_state_service", "/bt_navigator/get_state")
        self.declare_parameter("nav2_readiness_timeout_sec", 30.0)
        self.declare_parameter("map_frame", "map")
        self.declare_parameter("require_confirmation", False)
        self.declare_parameter("kitchen_timeout_sec", DEFAULT_KITCHEN_TIMEOUT_SEC)
        self.declare_parameter("table_timeout_sec", DEFAULT_TABLE_TIMEOUT_SEC)
        self.declare_parameter("max_nav_retries", DEFAULT_MAX_NAV_RETRIES)
        self.declare_parameter("status_publish_rate_hz", 1.0)

        for name, pose in DEFAULT_LOCATIONS.items():
            self.declare_parameter(f"locations.{name}.x", float(pose.x))
            self.declare_parameter(f"locations.{name}.y", float(pose.y))
            self.declare_parameter(f"locations.{name}.yaw", float(pose.yaw))

    def _build_location_manager(self) -> LocationManager:
        locations: dict[str, Pose2D] = {}
        for name, default_pose in DEFAULT_LOCATIONS.items():
            x = float(self.get_parameter(f"locations.{name}.x").value)
            y = float(self.get_parameter(f"locations.{name}.y").value)
            yaw = float(self.get_parameter(f"locations.{name}.yaw").value)
            locations[name] = Pose2D(x=x, y=y, yaw=yaw)

        kitchen_timeout = float(self.get_parameter("kitchen_timeout_sec").value)
        table_timeout = float(self.get_parameter("table_timeout_sec").value)
        max_retries = int(self.get_parameter("max_nav_retries").value)

        try:
            return LocationManager(
                locations=locations,
                kitchen_timeout_sec=kitchen_timeout,
                table_timeout_sec=table_timeout,
                max_nav_retries=max_retries,
            )
        except LocationConfigError as exc:
            self.get_logger().error(
                f"Invalid location/timeout parameters ({exc}); falling back to defaults"
            )
            return LocationManager.default()

    @property
    def _state(self) -> OrchestratorState:
        return self._state_machine.state

    @property
    def _goal_generation_id(self) -> int:
        return self._state_machine.goal_generation_id

    @property
    def _queue_manager(self):
        return self._state_machine.queue_manager

    def _destroy_confirmation_timer_handle(self) -> None:
        if self._active_confirmation_timer is not None:
            self._active_confirmation_timer.cancel()
            try:
                self.destroy_timer(self._active_confirmation_timer)
            except Exception:  # pragma: no cover - defensive cleanup
                pass
            self._active_confirmation_timer = None

    def cancel_active_timer(self) -> None:
        """Cancel and destroy any active confirmation timer and invalidate stale callbacks."""
        self._state_machine.cancel_active_timer()
        self._destroy_confirmation_timer_handle()

    def _cancel_pending_retry_timer(self) -> None:
        if self._pending_nav_retry_timer is not None:
            self._pending_nav_retry_timer.cancel()
            try:
                self.destroy_timer(self._pending_nav_retry_timer)
            except Exception:  # pragma: no cover - defensive cleanup
                pass
            self._pending_nav_retry_timer = None

    def _start_confirmation_timer(self, directive: TimerDirective) -> None:
        self.cancel_active_timer()
        token = self._state_machine.timer_generation_id
        self._active_confirmation_timer = self.create_timer(
            directive.timeout_sec,
            lambda tg=token, d=directive: self._on_confirmation_timeout(tg, d),
        )
        self.get_logger().info(
            f"[timer={token}] Started confirmation timer ({directive.timeout_sec:.1f}s) "
            f"for {directive.expected_state.value}"
        )

    def _on_confirmation_timeout(
        self, timer_gen: int, directive: TimerDirective
    ) -> None:
        if (
            timer_gen != self._state_machine.timer_generation_id
            or self._state_machine.state != directive.expected_state
        ):
            return

        self.get_logger().warning(
            f"[timer={timer_gen}] Confirmation timeout in state {directive.expected_state.value} "
            f"(order={directive.order_id}, table={directive.table_id})"
        )
        # Destroy the ROS timer handle first without bumping timer_generation_id;
        # state_machine.on_confirmation_timeout validates timer_gen and then bumps it.
        self._destroy_confirmation_timer_handle()
        result = self._state_machine.on_confirmation_timeout(
            timer_generation_id=timer_gen,
            expected_state=directive.expected_state,
            order_id=directive.order_id,
            table_id=directive.table_id,
        )
        self._apply_transition_result(result)

    def _publish_event(
        self,
        event_type: str,
        order_id: Optional[str] = None,
        target: Optional[str] = None,
        details: Optional[dict[str, Any]] = None,
    ) -> None:
        payload = {
            "timestamp": time.time(),
            "event_type": event_type,
            "state": self._state.value,
            "order_id": order_id,
            "target": target,
            "goal_generation_id": self._goal_generation_id,
            "details": details or {},
        }
        msg = String()
        msg.data = json.dumps(payload)
        self._events_pub.publish(msg)

    def _emit_events(self, events: list[StateEvent]) -> None:
        for ev in events:
            self._publish_event(
                ev.event_type,
                order_id=ev.order_id,
                target=ev.target,
                details=ev.details,
            )

    def _publish_status(self) -> None:
        current = self._queue_manager.current_order
        stats = self._queue_manager.get_stats()
        completed = self._queue_manager.completed_orders
        last_completed = (
            self._queue_manager.get_order_summary(completed[-1].order_id)
            if completed
            else None
        )
        payload: dict[str, Any] = {
            "timestamp": time.time(),
            "state": self._state.value,
            "goal_generation_id": self._goal_generation_id,
            "timer_generation_id": self._state_machine.timer_generation_id,
            "current_order_id": current.order_id if current else None,
            "current_order_status": current.status.value if current else None,
            "current_target": (
                self._active_nav_context.target_name
                if self._active_nav_context
                else self._state_machine.waiting_table_id
            ),
            "has_food": current.has_food if current else False,
            "error_reason": self._state_machine.error_reason,
            "food_recovery_disposition": (
                current.food_recovery_disposition if current else None
            ),
            "active_tables": (
                [s.table_id for s in current.active_stops] if current else []
            ),
            "delivered_tables": (
                [s.table_id for s in current.delivered_stops] if current else []
            ),
            "cancelled_tables": (
                [s.table_id for s in current.cancelled_stops] if current else []
            ),
            "timed_out_tables": (
                [s.table_id for s in current.timed_out_stops] if current else []
            ),
            "table_statuses": (
                {s.table_id: s.status.value for s in current.stops} if current else {}
            ),
            "pending_orders_count": len(self._queue_manager.pending_orders),
            "distance_remaining_m": self._last_feedback_distance,
            "require_confirmation": (
                current.require_confirmation
                if current and current.require_confirmation is not None
                else self._require_confirmation
            ),
            "last_completed_order": (
                {
                    "order_id": last_completed.order_id,
                    "status": last_completed.status.value,
                    "delivered_tables": last_completed.delivered_tables,
                    "cancelled_tables": last_completed.cancelled_tables,
                    "timed_out_tables": last_completed.timed_out_tables,
                    "skipped_tables": last_completed.skipped_tables,
                    "return_destination": (
                        last_completed.return_destination.value
                        if last_completed.return_destination
                        else None
                    ),
                    "food_recovery_disposition": (
                        last_completed.food_recovery_disposition
                    ),
                }
                if last_completed
                else None
            ),
            "stats": {
                "total_orders": stats.total_orders,
                "completed_orders": stats.completed_orders,
                "partially_completed_orders": stats.partially_completed_orders,
                "cancelled_orders": stats.cancelled_orders,
                "failed_orders": stats.failed_orders,
                "tables_delivered": stats.tables_delivered,
                "tables_cancelled": stats.tables_cancelled,
                "tables_timed_out": stats.tables_timed_out,
                "tables_skipped": stats.tables_skipped,
                "kitchen_timeouts": stats.kitchen_timeouts,
                "kitchen_returns": stats.kitchen_returns,
                "manually_cleared_orders": stats.manually_cleared_orders,
                "home_returns": stats.home_returns,
            },
        }
        msg = String()
        msg.data = json.dumps(payload)
        self._status_pub.publish(msg)

    def _apply_transition_result(self, result: TransitionResult) -> None:
        if result.cancel_active_timer:
            self.cancel_active_timer()
        if result.cancel_active_nav_goal:
            self._cancel_active_nav_handle()

        self._emit_events(result.events)

        if result.start_timer is not None:
            self._start_confirmation_timer(result.start_timer)

        if result.next_navigation is not None:
            self._dispatch_navigation(result.next_navigation)
        else:
            self._publish_status()

    def _on_order_submit(self, msg: String) -> None:
        try:
            parsed = parse_order_submission_ex(msg.data)
        except ValueError as exc:
            self.get_logger().warning(f"Rejected order submission '{msg.data}': {exc}")
            self._publish_event(
                "ORDER_REJECTED",
                details={"raw": msg.data, "error": str(exc)},
            )
            return

        result = self._state_machine.submit_order(
            tables=parsed.tables,
            order_id=parsed.order_id,
            items_by_table=parsed.items_by_table,
            require_confirmation=parsed.require_confirmation,
        )
        if not result.accepted:
            self.get_logger().warning(
                f"Rejected order submission '{msg.data}': {result.error}"
            )
        else:
            self.get_logger().info(f"Accepted order submission for tables={parsed.tables}")
        self._apply_transition_result(result)

    def _on_order_confirm(self, msg: String) -> None:
        try:
            cmd = parse_confirm_payload(msg.data)
        except ValueError as exc:
            self.get_logger().warning(f"Invalid confirm payload '{msg.data}': {exc}")
            self._publish_event(
                "CONFIRM_REJECTED",
                details={"raw": msg.data, "error": str(exc)},
            )
            return

        result = self._state_machine.confirm(
            location=cmd.location, order_id=cmd.order_id
        )
        if not result.accepted:
            self.get_logger().warning(
                f"Ignored confirmation '{msg.data}': {result.error}"
            )
        else:
            self.get_logger().info(
                f"Confirmed location={cmd.location or 'current'} "
                f"(next_state={self._state.value})"
            )
        self._apply_transition_result(result)

    def _on_order_cancel(self, msg: String) -> None:
        try:
            cmd = parse_cancel_payload(msg.data)
        except ValueError as exc:
            self.get_logger().warning(f"Invalid cancel payload '{msg.data}': {exc}")
            self._publish_event(
                "CANCEL_REJECTED",
                details={"raw": msg.data, "error": str(exc)},
            )
            return

        result = self._state_machine.cancel(
            scope=cmd.scope,
            table_id=cmd.table_id,
            order_id=cmd.order_id,
            reason=cmd.reason,
        )
        if not result.accepted:
            self.get_logger().warning(
                f"Ignored cancellation '{msg.data}': {result.error}"
            )
        else:
            self.get_logger().info(
                f"Processed cancellation scope={cmd.scope.value}, table={cmd.table_id}, "
                f"state={self._state.value}"
            )
        self._apply_transition_result(result)

    def _on_order_recover(self, msg: String) -> None:
        try:
            cmd = parse_recover_payload(msg.data)
        except ValueError as exc:
            self.get_logger().warning(f"Invalid recover payload '{msg.data}': {exc}")
            self._publish_event(
                "RECOVER_REJECTED",
                details={"raw": msg.data, "error": str(exc)},
            )
            return

        result = self._state_machine.recover(action=cmd.action, reason=cmd.reason)
        if not result.accepted:
            self.get_logger().warning(
                f"Rejected recovery '{msg.data}': {result.error}"
            )
        else:
            self.get_logger().info(
                f"Applied recovery action={cmd.action} (next_state={self._state.value})"
            )
        self._apply_transition_result(result)

    def _dispatch_navigation(
        self, directive: NavigationDirective, retries_used: int = 0
    ) -> None:
        self._cancel_pending_retry_timer()
        self._last_feedback_distance = None
        self._nav2_wait_started_at = None
        self._last_wait_event_at = None
        self._active_nav_context = NavGoalContext(
            generation_id=directive.generation_id,
            order_id=directive.order_id,
            target_name=directive.target_name,
            phase=directive.phase,
            retries_used=retries_used,
        )
        self._publish_status()
        self._send_nav_goal(self._active_nav_context)

    def _send_nav_goal(self, ctx: NavGoalContext) -> None:
        if (
            self._shutting_down
            or ctx is not self._active_nav_context
            or ctx.generation_id != self._goal_generation_id
            or ctx.goal_dispatched
        ):
            return

        action_ready = self._nav_client.server_is_ready()
        lifecycle_required = self._wait_for_nav2_active
        lifecycle_srv_ready = (
            self._bt_state_client.service_is_ready() if lifecycle_required else True
        )
        nav2_ready = self._nav2_active if lifecycle_required else True

        if not action_ready or not lifecycle_srv_ready or not nav2_ready:
            now = time.monotonic()
            if self._nav2_wait_started_at is None:
                self._nav2_wait_started_at = now
            elapsed = now - self._nav2_wait_started_at

            if (
                self._nav2_readiness_timeout_sec > 0.0
                and elapsed >= self._nav2_readiness_timeout_sec
            ):
                self._nav2_wait_started_at = None
                self._last_wait_event_at = None
                self._cancel_pending_retry_timer()
                self.get_logger().error(
                    f"[gen={ctx.generation_id}] Timed out waiting for Nav2 readiness "
                    f"({elapsed:.1f}s) before sending goal to '{ctx.target_name}'"
                )
                self._handle_navigation_failure(
                    ctx, reason="nav2_not_active_timeout"
                )
                return

            if (
                self._last_wait_event_at is None
                or (now - self._last_wait_event_at) >= 5.0
            ):
                self._last_wait_event_at = now
                self.get_logger().info(
                    f"Waiting for Nav2 readiness (action_ready={action_ready}, "
                    f"lifecycle_srv_ready={lifecycle_srv_ready}, "
                    f"nav2_active={nav2_ready}, elapsed={elapsed:.1f}s) "
                    f"before sending goal to '{ctx.target_name}'"
                )
                self._publish_event(
                    "NAV2_NOT_READY",
                    order_id=ctx.order_id,
                    target=ctx.target_name,
                    details={
                        "action_ready": action_ready,
                        "lifecycle_srv_ready": lifecycle_srv_ready,
                        "nav2_active": nav2_ready,
                        "elapsed_sec": round(elapsed, 2),
                    },
                )

            self._cancel_pending_retry_timer()
            self._pending_nav_retry_timer = self.create_timer(
                0.5,
                lambda gid=ctx.generation_id: self._retry_send_if_ready(gid),
            )
            if (
                lifecycle_required
                and lifecycle_srv_ready
                and not self._nav2_active
                and not self._bt_state_probe_in_flight
            ):
                self._bt_state_probe_in_flight = True
                try:
                    probe_future = self._bt_state_client.call_async(
                        GetState.Request()
                    )
                    probe_future.add_done_callback(
                        lambda fut, gid=ctx.generation_id: self._on_bt_state_response(
                            fut, gid
                        )
                    )
                except Exception as exc:
                    self._bt_state_probe_in_flight = False
                    self.get_logger().warning(
                        f"Failed to query '{self._bt_navigator_state_service}': {exc}"
                    )
            return

        self._nav2_wait_started_at = None
        self._last_wait_event_at = None

        pose = self._location_manager.get_pose(ctx.target_name)
        qx, qy, qz, qw = yaw_to_quaternion(pose.yaw)

        goal_msg = NavigateToPose.Goal()
        goal_msg.pose = PoseStamped()
        goal_msg.pose.header.frame_id = self._map_frame
        goal_msg.pose.header.stamp = self.get_clock().now().to_msg()
        goal_msg.pose.pose.position.x = pose.x
        goal_msg.pose.pose.position.y = pose.y
        goal_msg.pose.pose.position.z = 0.0
        goal_msg.pose.pose.orientation.x = qx
        goal_msg.pose.pose.orientation.y = qy
        goal_msg.pose.pose.orientation.z = qz
        goal_msg.pose.pose.orientation.w = qw

        self.get_logger().info(
            f"[gen={ctx.generation_id}] Sending Nav2 goal -> {ctx.target_name} "
            f"({pose.x:.2f}, {pose.y:.2f}, yaw={pose.yaw:.2f})"
        )
        self._publish_event(
            "NAV_GOAL_SENT",
            order_id=ctx.order_id,
            target=ctx.target_name,
            details={"pose": pose.to_dict(), "retry": ctx.retries_used},
        )

        ctx.goal_dispatched = True
        try:
            send_future = self._nav_client.send_goal_async(
                goal_msg,
                feedback_callback=lambda fb, gid=ctx.generation_id: self._on_nav_feedback(
                    fb, gid
                ),
            )
            send_future.add_done_callback(
                lambda fut, gid=ctx.generation_id: self._on_goal_response(fut, gid)
            )
        except Exception as exc:
            self._nav2_active = False
            self.get_logger().error(
                f"[gen={ctx.generation_id}] Failed to send Nav2 goal to '{ctx.target_name}': {exc}"
            )
            self._handle_navigation_failure(ctx, reason=f"send_goal_error: {exc}")

    def _retry_send_if_ready(self, generation_id: int) -> None:
        self._cancel_pending_retry_timer()
        if (
            self._shutting_down
            or generation_id != self._goal_generation_id
            or self._active_nav_context is None
            or self._active_nav_context.generation_id != generation_id
        ):
            return
        self._send_nav_goal(self._active_nav_context)

    def _on_bt_state_response(self, future: Any, generation_id: int) -> None:
        self._bt_state_probe_in_flight = False
        if self._shutting_down:
            return
        try:
            response = future.result()
            state_id = int(response.current_state.id)
            # PRIMARY_STATE_ACTIVE (3) verifies the startup lifecycle condition of bt_navigator.
            self._nav2_active = state_id == 3
        except Exception:
            self._nav2_active = False

        ctx = self._active_nav_context
        if (
            self._nav2_active
            and ctx is not None
            and generation_id == self._goal_generation_id
            and ctx.generation_id == generation_id
            and not ctx.goal_dispatched
            and self._nav_client.server_is_ready()
        ):
            self._cancel_pending_retry_timer()
            self._send_nav_goal(ctx)

    def _on_nav_feedback(self, feedback_msg: Any, generation_id: int) -> None:
        if generation_id != self._goal_generation_id:
            return
        feedback = getattr(feedback_msg, "feedback", None)
        if feedback is not None and hasattr(feedback, "distance_remaining"):
            self._last_feedback_distance = float(feedback.distance_remaining)

    def _on_goal_response(self, future: Any, generation_id: int) -> None:
        try:
            goal_handle = future.result()
        except Exception as exc:  # pragma: no cover - defensive ROS future guard
            self.get_logger().error(
                f"Goal response exception (gen={generation_id}): {exc}"
            )
            ctx = self._active_nav_context
            if (
                not self._shutting_down
                and generation_id == self._goal_generation_id
                and ctx is not None
                and ctx.generation_id == generation_id
            ):
                self._nav2_active = False
                self._handle_navigation_failure(
                    ctx, reason=f"goal_response_error: {exc}"
                )
            return

        ctx = self._active_nav_context
        if (
            self._shutting_down
            or generation_id != self._goal_generation_id
            or ctx is None
            or ctx.generation_id != generation_id
        ):
            if goal_handle is not None and getattr(goal_handle, "accepted", False):
                self.get_logger().warning(
                    f"Cancelling late-accepted stale Nav2 goal (gen={generation_id}, "
                    f"current={self._goal_generation_id})"
                )
                self._publish_event(
                    "STALE_GOAL_CANCELLED",
                    target=getattr(ctx, "target_name", None),
                    details={"stale_generation_id": generation_id},
                )
                stale_cancel_future = goal_handle.cancel_goal_async()
                stale_cancel_future.add_done_callback(
                    lambda fut, gid=generation_id: self._on_cancel_goal_done(fut, gid)
                )
            return

        if not goal_handle.accepted:
            self._nav2_active = False
            self.get_logger().warning(
                f"[gen={generation_id}] Nav2 goal to '{ctx.target_name}' rejected"
            )
            self._publish_event(
                "NAV_GOAL_REJECTED",
                order_id=ctx.order_id,
                target=ctx.target_name,
            )
            self._handle_navigation_failure(ctx, reason="goal_rejected")
            return

        self._active_goal_handle = goal_handle
        self._publish_event(
            "NAV_GOAL_ACCEPTED",
            order_id=ctx.order_id,
            target=ctx.target_name,
        )
        goal_ctx = ctx
        result_future = goal_handle.get_result_async()
        result_future.add_done_callback(
            lambda fut, gid=generation_id, gctx=goal_ctx: self._on_goal_result(
                fut, gid, gctx
            )
        )

    def _on_goal_result(
        self,
        future: Any,
        generation_id: int,
        goal_ctx: Optional[NavGoalContext] = None,
    ) -> None:
        if (
            goal_ctx is None
            or generation_id != self._goal_generation_id
            or goal_ctx is not self._active_nav_context
            or goal_ctx.generation_id != generation_id
        ):
            self.get_logger().debug(
                f"Ignoring stale goal result for gen={generation_id} "
                f"(current={self._goal_generation_id})"
            )
            return

        self._active_goal_handle = None

        try:
            wrapped_result = future.result()
        except Exception as exc:  # pragma: no cover - defensive ROS future guard
            self._nav2_active = False
            self.get_logger().error(f"Goal result exception: {exc}")
            self._handle_navigation_failure(
                goal_ctx, reason=f"goal_result_error: {exc}"
            )
            return

        status = wrapped_result.status
        if status == GoalStatus.STATUS_SUCCEEDED:
            self.get_logger().info(
                f"[gen={generation_id}] Arrived at '{goal_ctx.target_name}' "
                f"for order {goal_ctx.order_id}"
            )
            self._active_nav_context = None
            self._last_feedback_distance = 0.0
            result = self._state_machine.on_nav_succeeded(generation_id)
            self._apply_transition_result(result)
            return

        if status == GoalStatus.STATUS_CANCELED:
            self._nav2_active = False
            self.get_logger().warning(
                f"[gen={generation_id}] Nav2 goal to '{goal_ctx.target_name}' "
                "externally canceled"
            )
            self._publish_event(
                "NAV_GOAL_EXTERNAL_CANCELED",
                order_id=goal_ctx.order_id,
                target=goal_ctx.target_name,
            )
            self._handle_navigation_failure(
                goal_ctx, reason="nav2_external_canceled"
            )
            return

        self._nav2_active = False
        self.get_logger().warning(
            f"[gen={generation_id}] Nav2 goal to '{goal_ctx.target_name}' "
            f"failed with status={status}"
        )
        self._handle_navigation_failure(goal_ctx, reason=f"nav2_status_{status}")

    def _handle_navigation_failure(self, ctx: NavGoalContext, reason: str) -> None:
        if (
            ctx is None
            or ctx.failure_handled
            or ctx is not self._active_nav_context
            or ctx.generation_id != self._goal_generation_id
        ):
            return

        ctx.failure_handled = True
        self._active_nav_context = None

        max_retries = self._location_manager.max_nav_retries
        if ctx.retries_used < max_retries:
            next_attempt = ctx.retries_used + 1
            self.get_logger().warning(
                f"Retrying navigation to '{ctx.target_name}' "
                f"({next_attempt}/{max_retries}) due to {reason}"
            )
            self._publish_event(
                "NAV_GOAL_RETRYING",
                order_id=ctx.order_id,
                target=ctx.target_name,
                details={
                    "attempt": next_attempt,
                    "max_retries": max_retries,
                    "reason": reason,
                },
            )
            self._cancel_pending_retry_timer()
            self._state_machine.goal_generation_id += 1
            new_gen = self._state_machine.goal_generation_id
            retry_ctx = NavGoalContext(
                generation_id=new_gen,
                order_id=ctx.order_id,
                target_name=ctx.target_name,
                phase=ctx.phase,
                retries_used=next_attempt,
            )
            self._active_nav_context = retry_ctx
            self._pending_nav_retry_timer = self.create_timer(
                1.0,
                lambda gid=new_gen: self._execute_delayed_retry(gid),
            )
            return

        self.get_logger().error(
            f"Navigation to '{ctx.target_name}' failed after {ctx.retries_used} retries ({reason})"
        )
        self._active_nav_context = None
        result = self._state_machine.on_nav_failed(ctx.generation_id, reason=reason)
        self._apply_transition_result(result)

    def _execute_delayed_retry(self, generation_id: int) -> None:
        self._cancel_pending_retry_timer()
        if (
            self._shutting_down
            or generation_id != self._goal_generation_id
            or self._active_nav_context is None
        ):
            return
        self._send_nav_goal(self._active_nav_context)

    def _cancel_active_nav_handle(self) -> None:
        self._cancel_pending_retry_timer()
        self._active_nav_context = None
        self._nav2_wait_started_at = None
        self._last_wait_event_at = None
        if self._active_goal_handle is not None:
            goal_handle = self._active_goal_handle
            self._active_goal_handle = None
            cancelled_gen = self._goal_generation_id
            cancel_future = goal_handle.cancel_goal_async()
            cancel_future.add_done_callback(
                lambda fut, gid=cancelled_gen: self._on_cancel_goal_done(fut, gid)
            )

    def _on_cancel_goal_done(self, future: Any, generation_id: int) -> None:
        try:
            response = future.result()
            goals_canceling = getattr(response, "goals_canceling", [])
            self.get_logger().info(
                f"Async Nav2 cancel completed (gen={generation_id}, canceling={len(goals_canceling)})"
            )
        except Exception as exc:  # pragma: no cover - defensive ROS future guard
            self.get_logger().warning(
                f"Async Nav2 cancel callback failed (gen={generation_id}): {exc}"
            )


    def shutdown(self) -> None:
        """Cancel owned timers and issue best-effort async cancellation for any active goal."""
        self._shutting_down = True
        self.cancel_active_timer()
        self._cancel_pending_retry_timer()
        if self._status_timer is not None:
            self._status_timer.cancel()
            try:
                self.destroy_timer(self._status_timer)
            except Exception:  # pragma: no cover - defensive cleanup
                pass
            self._status_timer = None
        if self._active_goal_handle is not None:
            self._state_machine.goal_generation_id += 1
            self.get_logger().info(
                "Shutdown requested: issuing best-effort async Nav2 goal cancellation "
                "(cancel_goal_async is asynchronous and may not complete before process exit)"
            )
        self._cancel_active_nav_handle()


def main(args: Optional[list[str]] = None) -> None:
    """Entry point for butler_orchestrator_node."""
    rclpy.init(args=args)
    node = ButlerOrchestratorNode()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.shutdown()
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    main()
