"""Pure-Python orchestrator state machine and topic payload parsers for french_door_butler."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

from french_door_butler.location_manager import LocationManager
from french_door_butler.models import (
    CancellationScope,
    Order,
    OrderStatus,
    ReturnDestination,
)
from french_door_butler.order_queue_manager import (
    OrderQueueError,
    OrderQueueManager,
)


class OrchestratorState(str, Enum):
    """High-level execution states for the butler orchestrator."""

    IDLE = "idle"
    NAVIGATING_TO_KITCHEN = "navigating_to_kitchen"
    WAITING_KITCHEN_CONFIRMATION = "waiting_kitchen_confirmation"
    NAVIGATING_TO_TABLE = "navigating_to_table"
    WAITING_TABLE_CONFIRMATION = "waiting_table_confirmation"
    RETURNING_TO_KITCHEN = "returning_to_kitchen"
    RETURNING_HOME = "returning_home"
    ERROR = "error"


@dataclass(frozen=True)
class ConfirmCommand:
    """Parsed payload from /butler/orders/confirm."""

    location: Optional[str] = None
    order_id: Optional[str] = None


@dataclass(frozen=True)
class CancelCommand:
    """Parsed payload from /butler/orders/cancel."""

    scope: CancellationScope
    table_id: Optional[str] = None
    order_id: Optional[str] = None
    reason: str = "user_cancelled"


@dataclass(frozen=True)
class RecoverCommand:
    """Parsed payload from /butler/orders/recover."""

    action: str
    reason: str = "operator_recovery"


@dataclass(frozen=True)
class StateEvent:
    """Discrete transition/lifecycle event emitted for /butler/events."""

    event_type: str
    order_id: Optional[str] = None
    target: Optional[str] = None
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class NavigationDirective:
    """Instruction to dispatch a new Nav2 goal."""

    generation_id: int
    order_id: str
    target_name: str
    phase: OrchestratorState


@dataclass(frozen=True)
class TimerDirective:
    """Instruction to start a confirmation timeout timer."""

    timer_generation_id: int
    timeout_sec: float
    expected_state: OrchestratorState
    order_id: str
    table_id: Optional[str] = None


@dataclass
class TransitionResult:
    """Side effects produced by a state machine step."""

    accepted: bool = True
    error: str = ""
    cancel_active_timer: bool = False
    cancel_active_nav_goal: bool = False
    next_navigation: Optional[NavigationDirective] = None
    start_timer: Optional[TimerDirective] = None
    events: list[StateEvent] = field(default_factory=list)


@dataclass(frozen=True)
class OrderSubmission:
    """Parsed payload from /butler/orders/submit."""

    tables: list[str]
    order_id: Optional[str] = None
    items_by_table: Optional[dict[str, list[str]]] = None
    require_confirmation: Optional[bool] = None


def parse_order_submission_ex(raw_text: str) -> OrderSubmission:
    """Parse /butler/orders/submit payload including optional require_confirmation."""
    text = raw_text.strip()
    if not text:
        raise ValueError("Order submission payload is empty")

    if text[0] in ("{", "["):
        try:
            payload: Any = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON order payload: {exc}") from exc

        if isinstance(payload, list):
            tables = [str(item).strip() for item in payload if str(item).strip()]
            if not tables:
                raise ValueError("JSON array order payload has no tables")
            return OrderSubmission(tables=tables)

        if isinstance(payload, dict):
            order_id_raw = payload.get("order_id")
            order_id = str(order_id_raw).strip() if order_id_raw is not None else None

            if "tables" in payload:
                raw_tables = payload["tables"]
                if isinstance(raw_tables, str):
                    tables = [t.strip() for t in raw_tables.split(",") if t.strip()]
                elif isinstance(raw_tables, list):
                    tables = [str(t).strip() for t in raw_tables if str(t).strip()]
                else:
                    raise ValueError("'tables' must be a list or string")
            elif "table" in payload:
                single = str(payload["table"]).strip()
                tables = [single] if single else []
            else:
                raise ValueError("JSON order object must include 'tables' or 'table'")

            if not tables:
                raise ValueError("No valid table names found in order payload")

            items_raw = payload.get("items_by_table")
            items_by_table: Optional[dict[str, list[str]]] = None
            if items_raw is not None:
                if not isinstance(items_raw, dict):
                    raise ValueError("'items_by_table' must be a mapping")
                items_by_table = {}
                for k, vals in items_raw.items():
                    if isinstance(vals, (str, bytes)) or not isinstance(vals, list):
                        raise ValueError(
                            f"'items_by_table[{k!r}]' must be a list of item strings"
                        )
                    items_by_table[str(k).strip()] = [str(v) for v in vals]

            req_conf_raw = payload.get("require_confirmation")
            req_conf: Optional[bool] = None
            if req_conf_raw is not None:
                if not isinstance(req_conf_raw, bool):
                    raise ValueError("'require_confirmation' must be a boolean")
                req_conf = req_conf_raw

            return OrderSubmission(
                tables=tables,
                order_id=order_id,
                items_by_table=items_by_table,
                require_confirmation=req_conf,
            )

        raise ValueError("JSON order payload must be an object or array")

    tables = [part.strip() for part in text.split(",") if part.strip()]
    if not tables:
        raise ValueError("No valid table names found in order text")
    return OrderSubmission(tables=tables)


def parse_order_submission(
    raw_text: str,
) -> tuple[list[str], Optional[str], Optional[dict[str, list[str]]]]:
    """Parse an incoming /butler/orders/submit String payload."""
    parsed = parse_order_submission_ex(raw_text)
    return parsed.tables, parsed.order_id, parsed.items_by_table


def parse_confirm_payload(raw_text: str) -> ConfirmCommand:
    """Parse an incoming /butler/orders/confirm String payload.

    Supports JSON objects such as {"location": "kitchen"}, {"location": "table1"},
    {"table": "table1"}, or plain strings like "kitchen", "table1", or "confirm".
    """
    text = raw_text.strip()
    if not text:
        raise ValueError("Confirmation payload is empty")

    if text[0] in ("{", "["):
        try:
            payload: Any = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON confirmation payload: {exc}") from exc
        if not isinstance(payload, dict):
            raise ValueError("JSON confirmation payload must be an object")

        raw_loc = payload.get("location") or payload.get("target") or payload.get("table")
        location = str(raw_loc).strip() if raw_loc is not None and str(raw_loc).strip() else None
        raw_oid = payload.get("order_id")
        order_id = str(raw_oid).strip() if raw_oid is not None and str(raw_oid).strip() else None
        if location is None:
            raise ValueError("JSON confirmation object must include 'location'")
        return ConfirmCommand(location=location, order_id=order_id)

    lowered = text.lower()
    if lowered in {"confirm", "ok", "yes"}:
        return ConfirmCommand(location=None, order_id=None)
    return ConfirmCommand(location=text, order_id=None)


def parse_cancel_payload(raw_text: str) -> CancelCommand:
    """Parse an incoming /butler/orders/cancel String payload.

    Supports JSON objects such as {"scope": "ORDER"} and
    {"scope": "TABLE", "table_id": "table2"}, as well as simple string fallbacks
    ("ORDER", "table2", "TABLE:table2").
    """
    text = raw_text.strip()
    if not text:
        raise ValueError("Cancellation payload is empty")

    if text[0] in ("{", "["):
        try:
            payload: Any = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON cancellation payload: {exc}") from exc
        if not isinstance(payload, dict):
            raise ValueError("JSON cancellation payload must be an object")

        raw_scope = payload.get("scope")
        if raw_scope is None:
            raise ValueError("JSON cancellation object must include 'scope'")
        scope_str = str(raw_scope).strip().lower()
        try:
            scope = CancellationScope(scope_str)
        except ValueError as exc:
            raise ValueError(f"Unsupported cancellation scope '{raw_scope}'") from exc

        raw_table = (
            payload.get("table_id")
            or payload.get("table")
            or payload.get("target_table")
        )
        table_id = str(raw_table).strip() if raw_table is not None and str(raw_table).strip() else None
        if scope == CancellationScope.TABLE and not table_id:
            raise ValueError("TABLE cancellation requires 'table_id'")

        raw_oid = payload.get("order_id")
        order_id = str(raw_oid).strip() if raw_oid is not None and str(raw_oid).strip() else None
        reason = str(payload.get("reason", "user_cancelled")).strip() or "user_cancelled"
        return CancelCommand(
            scope=scope,
            table_id=table_id,
            order_id=order_id,
            reason=reason,
        )

    lowered = text.lower()
    if lowered in {"order", "cancel", "all"}:
        return CancelCommand(scope=CancellationScope.ORDER)

    if ":" in text:
        prefix, target = text.split(":", 1)
        if prefix.strip().lower() == "table" and target.strip():
            return CancelCommand(
                scope=CancellationScope.TABLE,
                table_id=target.strip(),
            )
        raise ValueError(f"Invalid cancellation string '{text}'")

    return CancelCommand(scope=CancellationScope.TABLE, table_id=text)


def parse_recover_payload(raw_text: str) -> RecoverCommand:
    """Parse an incoming /butler/orders/recover String payload."""
    text = raw_text.strip()
    if not text:
        raise ValueError("Recovery payload is empty")

    reason = "operator_recovery"
    if text[0] in ("{", "["):
        try:
            payload: Any = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON recovery payload: {exc}") from exc
        if not isinstance(payload, dict):
            raise ValueError("JSON recovery payload must be an object")
        raw_action = payload.get("action") or payload.get("mode")
        if raw_action is None:
            raise ValueError("JSON recovery object must include 'action'")
        action = str(raw_action).strip().lower()
        if payload.get("reason") is not None:
            reason = str(payload.get("reason")).strip() or reason
    else:
        action = text.lower()

    if action not in {"return_kitchen", "food_cleared", "reset"}:
        raise ValueError(
            f"Unsupported recovery action '{action}'; "
            "expected 'return_kitchen', 'food_cleared', or 'reset'"
        )
    return RecoverCommand(action=action, reason=reason)


class ButlerStateMachine:
    """Coordinates delivery state transitions, timeouts, cancellations, and routing."""

    def __init__(
        self,
        location_manager: Optional[LocationManager] = None,
        *,
        require_confirmation: bool = False,
    ) -> None:
        self.location_manager = location_manager or LocationManager.default()
        self.queue_manager = OrderQueueManager(self.location_manager)
        self.require_confirmation = bool(require_confirmation)

        self.state: OrchestratorState = OrchestratorState.IDLE
        self.goal_generation_id: int = 0
        self.timer_generation_id: int = 0
        self.active_nav_target: Optional[str] = None
        self.active_nav_phase: Optional[OrchestratorState] = None
        self.waiting_table_id: Optional[str] = None
        self.error_reason: str = ""

    def cancel_active_timer(self) -> int:
        """Invalidate any pending confirmation timer callback and return new generation id."""
        self.timer_generation_id += 1
        return self.timer_generation_id

    def _begin_navigation(
        self, order_id: str, target_name: str, events: list[StateEvent]
    ) -> TransitionResult:
        current = self.queue_manager.current_order
        if target_name == "kitchen":
            if current is not None and (current.kitchen_confirmed or current.status.is_terminal):
                phase = OrchestratorState.RETURNING_TO_KITCHEN
            else:
                phase = OrchestratorState.NAVIGATING_TO_KITCHEN
        elif target_name == ReturnDestination.HOME.value:
            phase = OrchestratorState.RETURNING_HOME
        else:
            phase = OrchestratorState.NAVIGATING_TO_TABLE
            self.queue_manager.begin_table_delivery(target_name, order_id=order_id)

        self.cancel_active_timer()
        self.goal_generation_id += 1
        self.active_nav_target = target_name
        self.active_nav_phase = phase
        self.waiting_table_id = None
        self.state = phase

        return TransitionResult(
            accepted=True,
            cancel_active_timer=True,
            next_navigation=NavigationDirective(
                generation_id=self.goal_generation_id,
                order_id=order_id,
                target_name=target_name,
                phase=phase,
            ),
            events=events,
        )

    def _order_requires_confirmation(self, order: Order) -> bool:
        if order.require_confirmation is not None:
            return order.require_confirmation
        return self.require_confirmation

    def submit_order(
        self,
        tables: list[str],
        order_id: Optional[str] = None,
        items_by_table: Optional[dict[str, list[str]]] = None,
        require_confirmation: Optional[bool] = None,
    ) -> TransitionResult:
        """Accept a new delivery order and start navigation if currently IDLE."""
        was_idle = (
            self.queue_manager.current_order is None
            and self.state == OrchestratorState.IDLE
        )
        try:
            order = self.queue_manager.submit_order(
                tables=tables,
                order_id=order_id,
                items_by_table=items_by_table,
                auto_start=was_idle,
                require_confirmation=require_confirmation,
            )
        except (ValueError, OrderQueueError) as exc:
            return TransitionResult(
                accepted=False,
                error=str(exc),
                events=[
                    StateEvent(
                        event_type="ORDER_REJECTED",
                        details={"tables": tables, "error": str(exc)},
                    )
                ],
            )

        events = [
            StateEvent(
                event_type="ORDER_SUBMITTED",
                order_id=order.order_id,
                details={"tables": order.table_ids, "queued": not was_idle},
            )
        ]
        if not was_idle:
            return TransitionResult(accepted=True, events=events)

        events.append(
            StateEvent(
                event_type="ORDER_STARTED",
                order_id=order.order_id,
                details={"tables": order.table_ids},
            )
        )
        next_target = self.queue_manager.get_next_target(order.order_id)
        return self._begin_navigation(order.order_id, next_target, events)

    def on_nav_succeeded(self, generation_id: int) -> TransitionResult:
        """Advance state machine when the active Nav2 goal succeeds."""
        if generation_id != self.goal_generation_id or self.active_nav_phase is None:
            return TransitionResult(accepted=False, error="stale_goal_generation")

        order = self.queue_manager.current_order
        if order is None:
            return TransitionResult(accepted=False, error="no_active_order")

        phase = self.active_nav_phase
        target_name = self.active_nav_target or ""
        self.active_nav_target = None
        self.active_nav_phase = None

        events = [
            StateEvent(
                event_type="NAV_GOAL_SUCCEEDED",
                order_id=order.order_id,
                target=target_name,
            )
        ]

        if phase == OrchestratorState.NAVIGATING_TO_KITCHEN:
            if self._order_requires_confirmation(order):
                self.cancel_active_timer()
                self.state = OrchestratorState.WAITING_KITCHEN_CONFIRMATION
                events.append(
                    StateEvent(
                        event_type="WAITING_KITCHEN_CONFIRMATION",
                        order_id=order.order_id,
                        target="kitchen",
                        details={
                            "timeout_sec": self.location_manager.kitchen_timeout_sec
                        },
                    )
                )
                return TransitionResult(
                    accepted=True,
                    cancel_active_timer=True,
                    start_timer=TimerDirective(
                        timer_generation_id=self.timer_generation_id,
                        timeout_sec=self.location_manager.kitchen_timeout_sec,
                        expected_state=OrchestratorState.WAITING_KITCHEN_CONFIRMATION,
                        order_id=order.order_id,
                    ),
                    events=events,
                )
            return self._confirm_kitchen_internal(order, events)

        if phase == OrchestratorState.NAVIGATING_TO_TABLE:
            self.queue_manager.arrive_at_table(target_name, order_id=order.order_id)
            if self._order_requires_confirmation(order):
                self.cancel_active_timer()
                self.waiting_table_id = target_name
                self.state = OrchestratorState.WAITING_TABLE_CONFIRMATION
                events.append(
                    StateEvent(
                        event_type="WAITING_TABLE_CONFIRMATION",
                        order_id=order.order_id,
                        target=target_name,
                        details={
                            "timeout_sec": self.location_manager.table_timeout_sec
                        },
                    )
                )
                return TransitionResult(
                    accepted=True,
                    cancel_active_timer=True,
                    start_timer=TimerDirective(
                        timer_generation_id=self.timer_generation_id,
                        timeout_sec=self.location_manager.table_timeout_sec,
                        expected_state=OrchestratorState.WAITING_TABLE_CONFIRMATION,
                        order_id=order.order_id,
                        table_id=target_name,
                    ),
                    events=events,
                )
            return self._confirm_table_internal(order, target_name, events)

        if phase == OrchestratorState.RETURNING_TO_KITCHEN:
            self.queue_manager.complete_kitchen_return(order.order_id)
            events.append(
                StateEvent(
                    event_type="KITCHEN_RETURN_UNLOADED",
                    order_id=order.order_id,
                    target="kitchen",
                    details={"has_food": order.has_food},
                )
            )
            events.append(
                StateEvent(
                    event_type="RETURN_ROUTED",
                    order_id=order.order_id,
                    target=ReturnDestination.HOME.value,
                    details={"has_food": order.has_food},
                )
            )
            return self._begin_navigation(
                order.order_id, ReturnDestination.HOME.value, events
            )

        if phase == OrchestratorState.RETURNING_HOME:
            finished = self.queue_manager.complete_home_return(order.order_id)
            events.append(
                StateEvent(
                    event_type="RETURNED_HOME",
                    order_id=order.order_id,
                    target="home",
                )
            )
            if finished is not None:
                summary = self.queue_manager.get_order_summary(finished.order_id)
                events.append(
                    StateEvent(
                        event_type="ORDER_COMPLETED",
                        order_id=finished.order_id,
                        details={
                            "status": summary.status.value,
                            "delivered_tables": summary.delivered_tables,
                            "skipped_tables": summary.skipped_tables,
                            "cancelled_tables": summary.cancelled_tables,
                            "timed_out_tables": summary.timed_out_tables,
                        },
                    )
                )
            return self._advance_or_idle(events)

        return TransitionResult(accepted=False, error=f"unexpected_phase:{phase.value}")

    def _confirm_kitchen_internal(
        self, order: Order, events: list[StateEvent]
    ) -> TransitionResult:
        self.cancel_active_timer()
        self.queue_manager.confirm_kitchen_pickup(order.order_id)
        events.append(
            StateEvent(
                event_type="KITCHEN_PICKUP_CONFIRMED",
                order_id=order.order_id,
                target="kitchen",
                details={"has_food": order.has_food},
            )
        )
        next_target = self.queue_manager.get_next_target(order.order_id)
        return self._begin_navigation(order.order_id, next_target, events)

    def _confirm_table_internal(
        self, order: Order, table_id: str, events: list[StateEvent]
    ) -> TransitionResult:
        self.cancel_active_timer()
        self.waiting_table_id = None
        stop = self.queue_manager.confirm_table_delivery(table_id, order_id=order.order_id)
        events.append(
            StateEvent(
                event_type="TABLE_DELIVERED",
                order_id=order.order_id,
                target=stop.table_id,
                details={"has_food": order.has_food},
            )
        )
        return self._route_next_or_return(order, events)

    def _route_next_or_return(
        self, order: Order, events: list[StateEvent]
    ) -> TransitionResult:
        next_target = self.queue_manager.get_next_target(order.order_id)
        if next_target in (ReturnDestination.KITCHEN.value, ReturnDestination.HOME.value):
            events.append(
                StateEvent(
                    event_type="RETURN_ROUTED",
                    order_id=order.order_id,
                    target=next_target,
                    details={"has_food": order.has_food},
                )
            )
        return self._begin_navigation(order.order_id, next_target, events)

    def confirm(
        self, location: Optional[str] = None, order_id: Optional[str] = None
    ) -> TransitionResult:
        """Handle /butler/orders/confirm when awaiting kitchen or table confirmation."""
        order = self.queue_manager.current_order
        if order is None:
            return TransitionResult(
                accepted=False,
                error="No active order to confirm",
                events=[
                    StateEvent(
                        event_type="CONFIRM_IGNORED",
                        details={"reason": "no_active_order", "location": location},
                    )
                ],
            )
        if order_id is not None and order_id != order.order_id:
            return TransitionResult(
                accepted=False,
                error=f"Order '{order_id}' is not the active order '{order.order_id}'",
                events=[
                    StateEvent(
                        event_type="CONFIRM_IGNORED",
                        order_id=order_id,
                        details={"reason": "order_not_active"},
                    )
                ],
            )

        loc = location.strip() if location is not None else None
        if self.state == OrchestratorState.WAITING_KITCHEN_CONFIRMATION:
            if loc is not None and loc != "kitchen":
                return TransitionResult(
                    accepted=False,
                    error=f"Expected confirmation for 'kitchen', got '{loc}'",
                    events=[
                        StateEvent(
                            event_type="CONFIRM_IGNORED",
                            order_id=order.order_id,
                            target=loc,
                            details={"reason": "unexpected_location", "expected": "kitchen"},
                        )
                    ],
                )
            return self._confirm_kitchen_internal(order, [])

        if self.state == OrchestratorState.WAITING_TABLE_CONFIRMATION:
            expected_table = self.waiting_table_id
            if loc is not None and loc != expected_table:
                return TransitionResult(
                    accepted=False,
                    error=f"Expected confirmation for '{expected_table}', got '{loc}'",
                    events=[
                        StateEvent(
                            event_type="CONFIRM_IGNORED",
                            order_id=order.order_id,
                            target=loc,
                            details={
                                "reason": "unexpected_location",
                                "expected": expected_table,
                            },
                        )
                    ],
                )
            if expected_table is None:
                return TransitionResult(accepted=False, error="No active waiting table")
            return self._confirm_table_internal(order, expected_table, [])

        return TransitionResult(
            accepted=False,
            error=f"Cannot confirm in state '{self.state.value}'",
            events=[
                StateEvent(
                    event_type="CONFIRM_IGNORED",
                    order_id=order.order_id,
                    target=loc,
                    details={"reason": "invalid_state", "state": self.state.value},
                )
            ],
        )

    def on_confirmation_timeout(
        self,
        timer_generation_id: int,
        expected_state: OrchestratorState,
        order_id: str,
        table_id: Optional[str] = None,
    ) -> TransitionResult:
        """Handle confirmation timeout if timer token and state are still current."""
        if (
            timer_generation_id != self.timer_generation_id
            or self.state != expected_state
        ):
            return TransitionResult(accepted=False, error="stale_timer_callback")

        order = self.queue_manager.current_order
        if order is None or order.order_id != order_id:
            return TransitionResult(accepted=False, error="stale_order_timeout")

        self.cancel_active_timer()

        if expected_state == OrchestratorState.WAITING_KITCHEN_CONFIRMATION:
            dest = self.queue_manager.handle_kitchen_timeout(order.order_id)
            events = [
                StateEvent(
                    event_type="KITCHEN_TIMEOUT",
                    order_id=order.order_id,
                    target="kitchen",
                    details={"has_food": order.has_food},
                ),
                StateEvent(
                    event_type="RETURN_ROUTED",
                    order_id=order.order_id,
                    target=dest.value,
                    details={"has_food": order.has_food},
                ),
            ]
            return self._begin_navigation(order.order_id, dest.value, events)

        if expected_state == OrchestratorState.WAITING_TABLE_CONFIRMATION:
            timed_out_table = table_id or self.waiting_table_id
            self.waiting_table_id = None
            if timed_out_table is None:
                return TransitionResult(accepted=False, error="missing_waiting_table")

            self.queue_manager.handle_table_timeout(
                timed_out_table, order_id=order.order_id
            )
            events = [
                StateEvent(
                    event_type="TABLE_TIMEOUT",
                    order_id=order.order_id,
                    target=timed_out_table,
                    details={"has_food": order.has_food},
                )
            ]
            return self._route_next_or_return(order, events)

        return TransitionResult(accepted=False, error="unsupported_timeout_state")

    def cancel(
        self,
        scope: CancellationScope,
        table_id: Optional[str] = None,
        order_id: Optional[str] = None,
        reason: str = "user_cancelled",
    ) -> TransitionResult:
        """Handle /butler/orders/cancel with safe goal/timer cleanup and routing."""
        current = self.queue_manager.current_order
        target_order_id = order_id or (current.order_id if current else None)
        if target_order_id is None:
            return TransitionResult(
                accepted=False,
                error="No active order to cancel",
                events=[
                    StateEvent(
                        event_type="CANCEL_IGNORED",
                        details={"reason": "no_active_order"},
                    )
                ],
            )

        # Queued order cancellation does not interrupt the currently active order.
        if current is None or target_order_id != current.order_id:
            try:
                if scope == CancellationScope.ORDER:
                    changed = self.queue_manager.cancel_order(
                        reason=reason, order_id=target_order_id
                    )
                else:
                    changed = self.queue_manager.cancel_table(
                        table_id or "", reason=reason, order_id=target_order_id
                    )
            except OrderQueueError as exc:
                return TransitionResult(accepted=False, error=str(exc))

            if not changed:
                return TransitionResult(
                    accepted=False,
                    error="Order or table already terminal",
                    events=[
                        StateEvent(
                            event_type="CANCEL_IGNORED",
                            order_id=target_order_id,
                            target=table_id,
                            details={"reason": "already_terminal"},
                        )
                    ],
                )
            return TransitionResult(
                accepted=True,
                events=[
                    StateEvent(
                        event_type="QUEUED_CANCELLED",
                        order_id=target_order_id,
                        target=table_id,
                        details={"scope": scope.value, "reason": reason},
                    )
                ],
            )

        if self.state in {
            OrchestratorState.IDLE,
            OrchestratorState.RETURNING_TO_KITCHEN,
            OrchestratorState.RETURNING_HOME,
            OrchestratorState.ERROR,
        }:
            return TransitionResult(
                accepted=False,
                error=f"Cannot cancel active delivery while in state '{self.state.value}'",
                events=[
                    StateEvent(
                        event_type="CANCEL_IGNORED",
                        order_id=current.order_id,
                        target=table_id,
                        details={"reason": "already_returning_or_idle", "state": self.state.value},
                    )
                ],
            )

        was_navigating_target = self.active_nav_target
        was_navigating_phase = self.active_nav_phase

        try:
            if scope == CancellationScope.ORDER:
                changed = self.queue_manager.cancel_order(
                    reason=reason, order_id=current.order_id
                )
            else:
                changed = self.queue_manager.cancel_table(
                    table_id or "", reason=reason, order_id=current.order_id
                )
        except OrderQueueError as exc:
            return TransitionResult(
                accepted=False,
                error=str(exc),
                events=[
                    StateEvent(
                        event_type="CANCEL_REJECTED",
                        order_id=current.order_id,
                        target=table_id,
                        details={"error": str(exc)},
                    )
                ],
            )

        if not changed:
            return TransitionResult(
                accepted=False,
                error="Target stop or order is already terminal",
                events=[
                    StateEvent(
                        event_type="CANCEL_IGNORED",
                        order_id=current.order_id,
                        target=table_id,
                        details={"reason": "already_terminal"},
                    )
                ],
            )

        events: list[StateEvent] = [
            StateEvent(
                event_type=(
                    "ORDER_CANCELLED"
                    if scope == CancellationScope.ORDER
                    else "TABLE_CANCELLED"
                ),
                order_id=current.order_id,
                target=table_id,
                details={
                    "scope": scope.value,
                    "reason": reason,
                    "has_food": current.has_food,
                },
            )
        ]

        # If a non-active sibling table in a multi-table batch was cancelled while
        # navigating to a different table or awaiting confirmation elsewhere, keep going.
        if (
            scope == CancellationScope.TABLE
            and current.active_stops
            and was_navigating_phase == OrchestratorState.NAVIGATING_TO_TABLE
            and was_navigating_target != (table_id or "").strip()
        ):
            return TransitionResult(accepted=True, events=events)

        if (
            scope == CancellationScope.TABLE
            and current.active_stops
            and self.state in {
                OrchestratorState.NAVIGATING_TO_KITCHEN,
                OrchestratorState.WAITING_KITCHEN_CONFIRMATION,
            }
        ):
            return TransitionResult(accepted=True, events=events)

        if (
            scope == CancellationScope.TABLE
            and current.active_stops
            and self.state == OrchestratorState.WAITING_TABLE_CONFIRMATION
            and self.waiting_table_id != (table_id or "").strip()
        ):
            return TransitionResult(accepted=True, events=events)

        # Active goal or confirmation was cancelled -> preempt immediately and re-route.
        self.cancel_active_timer()
        need_nav_cancel = self.active_nav_phase is not None
        if need_nav_cancel:
            self.goal_generation_id += 1
        self.active_nav_target = None
        self.active_nav_phase = None
        self.waiting_table_id = None

        nav_result = self._route_next_or_return(current, events)
        return TransitionResult(
            accepted=True,
            cancel_active_timer=True,
            cancel_active_nav_goal=need_nav_cancel,
            next_navigation=nav_result.next_navigation,
            start_timer=nav_result.start_timer,
            events=nav_result.events,
        )

    def on_nav_failed(self, generation_id: int, reason: str) -> TransitionResult:
        """Finalize order failure when navigation retries are exhausted."""
        if generation_id != self.goal_generation_id:
            return TransitionResult(accepted=False, error="stale_goal_generation")

        self.cancel_active_timer()
        self.active_nav_target = None
        self.active_nav_phase = None
        self.waiting_table_id = None

        order = self.queue_manager.current_order
        events = [
            StateEvent(
                event_type="NAV_GOAL_FAILED",
                order_id=order.order_id if order else None,
                details={"reason": reason},
            )
        ]

        if order is not None and not order.status.is_terminal:
            self.queue_manager.cancel_order(
                reason=f"nav_failed:{reason}", order_id=order.order_id
            )
            if not order.delivered_stops:
                order.status = OrderStatus.FAILED

        if order is not None and order.has_food:
            self.error_reason = reason
            self.state = OrchestratorState.ERROR
            events.append(
                StateEvent(
                    event_type="ERROR_FOOD_ON_BOARD",
                    order_id=order.order_id,
                    details={
                        "reason": reason,
                        "order_status": order.status.value,
                        "undelivered_food_tables": [
                            s.table_id for s in order.undelivered_food_stops
                        ],
                    },
                )
            )
            return TransitionResult(
                accepted=True, cancel_active_timer=True, events=events
            )

        return self._advance_or_idle(events)

    def recover(
        self, action: str, reason: str = "operator_recovery"
    ) -> TransitionResult:
        """Recover from OrchestratorState.ERROR using explicit food-aware actions."""
        if self.state != OrchestratorState.ERROR:
            return TransitionResult(
                accepted=False,
                error=f"Cannot recover while in state '{self.state.value}'",
                events=[
                    StateEvent(
                        event_type="RECOVER_REJECTED",
                        details={"action": action, "state": self.state.value},
                    )
                ],
            )

        normalized = action.strip().lower()
        order = self.queue_manager.current_order

        if normalized == "return_kitchen":
            if order is None or not order.has_food:
                return TransitionResult(
                    accepted=False,
                    error="No undelivered food on board to return to kitchen",
                    events=[
                        StateEvent(
                            event_type="RECOVER_REJECTED",
                            order_id=order.order_id if order else None,
                            details={"action": normalized, "has_food": False},
                        )
                    ],
                )
            self.error_reason = ""
            events = [
                StateEvent(
                    event_type="RECOVER_RETURN_TO_KITCHEN",
                    order_id=order.order_id,
                    target="kitchen",
                    details={"reason": reason, "has_food": True},
                )
            ]
            return self._begin_navigation(order.order_id, "kitchen", events)

        if normalized == "food_cleared":
            if order is not None and order.has_food:
                self.queue_manager.mark_food_manually_cleared(order.order_id)
            self.error_reason = ""
            events = [
                StateEvent(
                    event_type="RECOVER_FOOD_CLEARED",
                    order_id=order.order_id if order else None,
                    details={
                        "reason": reason,
                        "food_recovery_disposition": (
                            order.food_recovery_disposition if order else None
                        ),
                    },
                )
            ]
            return self._advance_or_idle(events)

        if normalized == "reset":
            if order is not None and order.has_food:
                return TransitionResult(
                    accepted=False,
                    error=(
                        "Cannot reset while undelivered food is on board; "
                        "use 'return_kitchen' or 'food_cleared' first"
                    ),
                    events=[
                        StateEvent(
                            event_type="RECOVER_REJECTED",
                            order_id=order.order_id,
                            details={"action": normalized, "has_food": True},
                        )
                    ],
                )
            self.error_reason = ""
            events = [
                StateEvent(
                    event_type="RECOVER_RESET",
                    order_id=order.order_id if order else None,
                    details={"reason": reason},
                )
            ]
            return self._advance_or_idle(events)

        return TransitionResult(
            accepted=False,
            error=f"Unsupported recovery action '{action}'",
            events=[
                StateEvent(
                    event_type="RECOVER_REJECTED",
                    order_id=order.order_id if order else None,
                    details={"action": action},
                )
            ],
        )

    def _advance_or_idle(self, events: list[StateEvent]) -> TransitionResult:
        self.cancel_active_timer()
        next_order = self.queue_manager.start_next_order()
        if next_order is not None:
            events.append(
                StateEvent(
                    event_type="ORDER_STARTED",
                    order_id=next_order.order_id,
                    details={"tables": next_order.table_ids},
                )
            )
            next_target = self.queue_manager.get_next_target(next_order.order_id)
            return self._begin_navigation(next_order.order_id, next_target, events)

        self.state = OrchestratorState.IDLE
        return TransitionResult(accepted=True, cancel_active_timer=True, events=events)
