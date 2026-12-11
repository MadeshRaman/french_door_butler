"""Order queue, per-table lifecycle, cancellation, timeout, and return-routing logic."""

from __future__ import annotations

import time
from collections import deque
from typing import Mapping, Optional, Sequence, Union

from french_door_butler.location_manager import LocationManager
from french_door_butler.models import (
    ButlerStats,
    CancellationInfo,
    CancellationScope,
    FoodContext,
    Order,
    OrderStatus,
    OrderSummary,
    ReturnDestination,
    TableStatus,
    TableStop,
)


class OrderQueueError(ValueError):
    """Raised on invalid order queue inputs or illegal state transitions."""


class OrderQueueManager:
    """Manages single/multi-table butler orders, cancellations, timeouts, and routing."""

    def __init__(self, location_manager: Optional[LocationManager] = None) -> None:
        self._location_manager = location_manager
        self._current_order: Optional[Order] = None
        self._pending_queue: deque[Order] = deque()
        self._completed_orders: list[Order] = []
        self._orders_by_id: dict[str, Order] = {}
        self._order_seq: int = 0
        self._kitchen_timeouts: int = 0
        self._kitchen_returns: int = 0
        self._manually_cleared_orders: int = 0
        self._home_returns: int = 0

    @property
    def current_order(self) -> Optional[Order]:
        """Return the currently active order, or None if idle."""
        return self._current_order

    @property
    def pending_orders(self) -> list[Order]:
        """Return queued orders waiting for execution."""
        return list(self._pending_queue)

    @property
    def completed_orders(self) -> list[Order]:
        """Return archived terminal orders."""
        return list(self._completed_orders)

    def _next_order_id(self) -> str:
        self._order_seq += 1
        return f"order_{self._order_seq:03d}"

    def _resolve_order(self, order_id: Optional[str] = None) -> Order:
        if order_id is None:
            if self._current_order is None:
                raise OrderQueueError("No active order in progress")
            return self._current_order

        if order_id not in self._orders_by_id:
            raise OrderQueueError(f"Unknown order_id '{order_id}'")
        return self._orders_by_id[order_id]

    def _validate_tables(self, tables: Union[str, Sequence[str]]) -> list[str]:
        raw_list = [tables] if isinstance(tables, str) else list(tables)
        if not raw_list:
            raise OrderQueueError("Order must include at least one table")

        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in raw_list:
            table_id = raw.strip()
            if not table_id:
                raise OrderQueueError("Table name cannot be empty")
            if table_id in {"home", "kitchen"}:
                raise OrderQueueError(
                    f"'{table_id}' is not a valid delivery table destination"
                )
            if (
                self._location_manager is not None
                and not self._location_manager.is_delivery_table(table_id)
            ):
                raise OrderQueueError(
                    f"Unknown or non-table location '{table_id}'"
                )
            if table_id in seen:
                raise OrderQueueError(
                    f"Duplicate table '{table_id}' in a single order"
                )
            seen.add(table_id)
            cleaned.append(table_id)
        return cleaned

    def submit_order(
        self,
        tables: Union[str, Sequence[str]],
        order_id: Optional[str] = None,
        items_by_table: Optional[Mapping[str, Sequence[str]]] = None,
        *,
        auto_start: bool = True,
        require_confirmation: Optional[bool] = None,
    ) -> Order:
        """Create and enqueue a single-table or multi-table delivery order."""
        table_ids = self._validate_tables(tables)
        resolved_id = order_id.strip() if order_id is not None else self._next_order_id()
        if not resolved_id:
            raise OrderQueueError("order_id cannot be empty")
        if resolved_id in self._orders_by_id:
            raise OrderQueueError(f"Duplicate order_id '{resolved_id}'")

        items_map = items_by_table or {}
        stops = [
            TableStop(
                table_id=table_id,
                items=list(items_map.get(table_id, ())),
            )
            for table_id in table_ids
        ]
        order = Order(
            order_id=resolved_id,
            stops=stops,
            require_confirmation=require_confirmation,
        )
        self._orders_by_id[resolved_id] = order

        if auto_start and self._current_order is None:
            order.status = OrderStatus.IN_PROGRESS
            self._current_order = order
        else:
            self._pending_queue.append(order)

        return order

    def start_next_order(self) -> Optional[Order]:
        """Promote the next queued order to active if no active order is running."""
        if self._current_order is not None:
            if not self._current_order.status.is_terminal:
                raise OrderQueueError(
                    f"Cannot start next order while '{self._current_order.order_id}' is active"
                )
            self._archive_current_order()

        while self._pending_queue:
            candidate = self._pending_queue.popleft()
            if candidate.status.is_terminal:
                if candidate not in self._completed_orders:
                    self._completed_orders.append(candidate)
                continue
            candidate.status = OrderStatus.IN_PROGRESS
            self._current_order = candidate
            return candidate
        return None

    def _archive_current_order(self) -> Optional[Order]:
        if self._current_order is None:
            return None
        finished = self._current_order
        if finished not in self._completed_orders:
            self._completed_orders.append(finished)
        self._current_order = None
        return finished

    def _finalize_order_if_done(self, order: Order) -> None:
        if order.active_stops:
            return

        delivered_count = len(order.delivered_stops)
        total_count = len(order.stops)
        if delivered_count == total_count:
            order.status = OrderStatus.COMPLETED
        elif delivered_count > 0:
            order.status = OrderStatus.PARTIALLY_COMPLETED
        else:
            order.status = OrderStatus.CANCELLED

        if order.completed_at is None:
            order.completed_at = time.time()

        order.refresh_has_food()
        order.return_destination = self.decide_return_destination(order.order_id)

        # Remove fully cancelled queued orders from pending_queue
        if order is not self._current_order and order in self._pending_queue:
            self._pending_queue.remove(order)
            if order not in self._completed_orders:
                self._completed_orders.append(order)

    def _resolve_active_stop(
        self, order: Order, table_id: Optional[str] = None
    ) -> TableStop:
        active = order.active_stops
        if not active:
            raise OrderQueueError(
                f"Order '{order.order_id}' has no remaining active table stops"
            )
        if table_id is None:
            return active[0]

        stop = order.get_stop(table_id)
        if stop is None:
            raise OrderQueueError(
                f"Table '{table_id}' is not part of order '{order.order_id}'"
            )
        if stop.is_terminal:
            raise OrderQueueError(
                f"Table '{table_id}' in order '{order.order_id}' is already {stop.status.value}"
            )
        return stop

    def confirm_kitchen_pickup(self, order_id: Optional[str] = None) -> Order:
        """Confirm kitchen loaded food for all currently active stops in the order."""
        order = self._resolve_order(order_id)
        if order.status.is_terminal:
            raise OrderQueueError(
                f"Cannot confirm kitchen pickup for terminal order '{order.order_id}'"
            )
        if order.kitchen_timed_out:
            raise OrderQueueError(
                f"Cannot confirm kitchen pickup after kitchen timeout on '{order.order_id}'"
            )
        if order.kitchen_confirmed:
            return order

        order.kitchen_confirmed = True
        for stop in order.active_stops:
            stop.food_loaded = True
        order.refresh_has_food()

        if not order.active_stops:
            self._finalize_order_if_done(order)
        return order

    def handle_kitchen_timeout(
        self, order_id: Optional[str] = None
    ) -> ReturnDestination:
        """Handle kitchen confirmation timeout: skip remaining tables and return home."""
        order = self._resolve_order(order_id)
        if order.status.is_terminal:
            raise OrderQueueError(
                f"Cannot time out kitchen for terminal order '{order.order_id}'"
            )
        if order.kitchen_confirmed:
            raise OrderQueueError(
                f"Kitchen already confirmed for order '{order.order_id}'"
            )

        order.kitchen_timed_out = True
        self._kitchen_timeouts += 1
        for stop in order.active_stops:
            stop.status = TableStatus.SKIPPED
            stop.notes = "Skipped due to kitchen timeout"
        order.cancellation = CancellationInfo(
            cancelled=True,
            scope=CancellationScope.ORDER,
            reason="kitchen_timeout",
            cancelled_at=time.time(),
        )
        order.refresh_has_food()
        order.status = OrderStatus.CANCELLED
        order.completed_at = time.time()
        order.return_destination = ReturnDestination.HOME
        return ReturnDestination.HOME

    def begin_table_delivery(
        self, table_id: Optional[str] = None, order_id: Optional[str] = None
    ) -> TableStop:
        """Transition the next (or specified) active table stop to EN_ROUTE."""
        order = self._resolve_order(order_id)
        if not order.kitchen_confirmed:
            raise OrderQueueError(
                f"Cannot navigate to table before kitchen pickup on '{order.order_id}'"
            )
        stop = self._resolve_active_stop(order, table_id)
        stop.status = TableStatus.EN_ROUTE
        return stop

    def arrive_at_table(
        self, table_id: Optional[str] = None, order_id: Optional[str] = None
    ) -> TableStop:
        """Transition the active table stop to WAITING_CONFIRMATION."""
        order = self._resolve_order(order_id)
        if not order.kitchen_confirmed:
            raise OrderQueueError(
                f"Cannot arrive at table before kitchen pickup on '{order.order_id}'"
            )
        stop = self._resolve_active_stop(order, table_id)
        stop.status = TableStatus.WAITING_CONFIRMATION
        return stop

    def confirm_table_delivery(
        self, table_id: Optional[str] = None, order_id: Optional[str] = None
    ) -> TableStop:
        """Confirm delivery at a table stop and update has_food / completion state."""
        order = self._resolve_order(order_id)
        if not order.kitchen_confirmed:
            raise OrderQueueError(
                f"Cannot confirm table delivery before kitchen pickup on '{order.order_id}'"
            )
        stop = self._resolve_active_stop(order, table_id)
        stop.status = TableStatus.DELIVERED
        stop.confirmed = True
        order.refresh_has_food()
        self._finalize_order_if_done(order)
        return stop

    def handle_table_timeout(
        self, table_id: Optional[str] = None, order_id: Optional[str] = None
    ) -> Optional[str]:
        """Mark a table stop as TIMED_OUT and return the next active table ID, or None."""
        order = self._resolve_order(order_id)
        if not order.kitchen_confirmed:
            raise OrderQueueError(
                f"Cannot time out table before kitchen pickup on '{order.order_id}'"
            )
        stop = self._resolve_active_stop(order, table_id)
        stop.status = TableStatus.TIMED_OUT
        stop.timed_out = True
        stop.notes = "Table confirmation timed out"
        order.refresh_has_food()
        self._finalize_order_if_done(order)

        remaining = order.active_stops
        return remaining[0].table_id if remaining else None

    def cancel_table(
        self,
        table_id: str,
        reason: str = "table_cancelled",
        order_id: Optional[str] = None,
    ) -> bool:
        """Cancel a single table stop without corrupting sibling stops in the order."""
        order = self._resolve_order(order_id)
        stop = order.get_stop(table_id.strip())
        if stop is None:
            raise OrderQueueError(
                f"Table '{table_id}' is not part of order '{order.order_id}'"
            )
        if stop.is_terminal:
            return False

        stop.status = TableStatus.CANCELLED
        stop.cancellation = CancellationInfo(
            cancelled=True,
            scope=CancellationScope.TABLE,
            target_table=stop.table_id,
            reason=reason,
            cancelled_at=time.time(),
        )
        order.refresh_has_food()
        self._finalize_order_if_done(order)
        return True

    def cancel_order(
        self,
        reason: str = "order_cancelled",
        order_id: Optional[str] = None,
    ) -> bool:
        """Cancel all remaining active stops in an order while keeping delivered stops intact."""
        order = self._resolve_order(order_id)
        if order.status.is_terminal:
            return False

        now = time.time()
        order.cancellation = CancellationInfo(
            cancelled=True,
            scope=CancellationScope.ORDER,
            reason=reason,
            cancelled_at=now,
        )
        for stop in order.active_stops:
            stop.status = TableStatus.CANCELLED
            stop.cancellation = CancellationInfo(
                cancelled=True,
                scope=CancellationScope.ORDER,
                target_table=stop.table_id,
                reason=reason,
                cancelled_at=now,
            )

        order.refresh_has_food()
        self._finalize_order_if_done(order)
        return True

    def has_food(self, order_id: Optional[str] = None) -> bool:
        """Return True if the robot currently carries undelivered food for the order."""
        order = self._resolve_order(order_id)
        return order.refresh_has_food()

    def get_food_context(self, order_id: Optional[str] = None) -> FoodContext:
        """Return detailed food-on-board context for routing and diagnostics."""
        order = self._resolve_order(order_id)
        current_has_food = order.refresh_has_food()
        loaded = [stop.table_id for stop in order.stops if stop.food_loaded]
        delivered = [stop.table_id for stop in order.delivered_stops]
        pending = [stop.table_id for stop in order.active_stops]
        undelivered = [stop.table_id for stop in order.undelivered_food_stops]
        requires_kitchen = current_has_food and not pending and not order.kitchen_return_completed

        return FoodContext(
            order_id=order.order_id,
            has_food=current_has_food,
            kitchen_confirmed=order.kitchen_confirmed,
            loaded_tables=loaded,
            delivered_tables=delivered,
            pending_delivery_tables=pending,
            undelivered_food_tables=undelivered,
            requires_kitchen_return=requires_kitchen,
        )

    def get_next_target(self, order_id: Optional[str] = None) -> str:
        """Determine the next navigation target ('kitchen', 'tableX', or 'home')."""
        order = self._resolve_order(order_id)
        if order.kitchen_timed_out:
            return ReturnDestination.HOME.value

        if not order.kitchen_confirmed:
            if order.active_stops:
                return "kitchen"
            return ReturnDestination.HOME.value

        if order.active_stops:
            return order.active_stops[0].table_id

        return self.decide_return_destination(order.order_id).value

    def decide_return_destination(
        self, order_id: Optional[str] = None
    ) -> ReturnDestination:
        """Decide return routing: KITCHEN when undelivered food remains, else HOME."""
        order = self._resolve_order(order_id)
        if order.kitchen_return_completed:
            return ReturnDestination.HOME
        if order.refresh_has_food():
            return ReturnDestination.KITCHEN
        return ReturnDestination.HOME

    def complete_kitchen_return(
        self, order_id: Optional[str] = None
    ) -> ReturnDestination:
        """Record unloading of undelivered food at the kitchen and route home."""
        order = self._resolve_order(order_id)
        if not order.kitchen_return_completed:
            self._kitchen_returns += 1
        for stop in order.undelivered_food_stops:
            stop.food_returned_to_kitchen = True
        order.kitchen_return_completed = True
        order.food_recovery_disposition = "returned_to_kitchen"
        order.refresh_has_food()
        order.return_destination = ReturnDestination.HOME
        return ReturnDestination.HOME

    def mark_food_manually_cleared(
        self, order_id: Optional[str] = None
    ) -> Order:
        """Record explicit operator clearance of undelivered food (idempotent per order)."""
        order = self._resolve_order(order_id)
        undelivered = order.undelivered_food_stops
        if not undelivered:
            order.refresh_has_food()
            return order
        for stop in undelivered:
            stop.food_manually_cleared = True
        if order.food_recovery_disposition != "manually_cleared":
            self._manually_cleared_orders += 1
        order.food_recovery_disposition = "manually_cleared"
        order.refresh_has_food()
        return order

    def complete_home_return(
        self, order_id: Optional[str] = None
    ) -> Optional[Order]:
        """Record arrival back at home and archive the completed current order."""
        order = self._resolve_order(order_id)
        if order.active_stops:
            raise OrderQueueError(
                f"Cannot complete home return while order '{order.order_id}' still has active stops"
            )
        if order.refresh_has_food() and not order.kitchen_return_completed:
            raise OrderQueueError(
                f"Order '{order.order_id}' must return undelivered food to kitchen before home"
            )

        self._home_returns += 1
        order.return_destination = ReturnDestination.HOME
        if order is self._current_order:
            return self._archive_current_order()
        return order

    def get_order_summary(self, order_id: Optional[str] = None) -> OrderSummary:
        """Build a structured summary snapshot for an order."""
        order = self._resolve_order(order_id)
        order.refresh_has_food()
        return OrderSummary(
            order_id=order.order_id,
            status=order.status,
            is_multi_table=order.is_multi_table,
            total_tables=len(order.stops),
            delivered_tables=[s.table_id for s in order.delivered_stops],
            cancelled_tables=[s.table_id for s in order.cancelled_stops],
            timed_out_tables=[s.table_id for s in order.timed_out_stops],
            skipped_tables=[
                s.table_id for s in order.stops if s.status == TableStatus.SKIPPED
            ],
            active_tables=[s.table_id for s in order.active_stops],
            kitchen_confirmed=order.kitchen_confirmed,
            kitchen_timed_out=order.kitchen_timed_out,
            has_food=order.has_food,
            return_destination=order.return_destination,
            cancellation_reason=(
                order.cancellation.reason if order.cancellation else ""
            ),
            food_recovery_disposition=order.food_recovery_disposition,
        )

    def get_stats(self) -> ButlerStats:
        """Compute aggregate statistics across all tracked orders."""
        all_orders = list(self._orders_by_id.values())
        return ButlerStats(
            total_orders=len(all_orders),
            pending_orders=sum(
                1 for o in all_orders if o.status == OrderStatus.PENDING
            ),
            active_orders=sum(
                1 for o in all_orders if o.status == OrderStatus.IN_PROGRESS
            ),
            completed_orders=sum(
                1 for o in all_orders if o.status == OrderStatus.COMPLETED
            ),
            partially_completed_orders=sum(
                1 for o in all_orders if o.status == OrderStatus.PARTIALLY_COMPLETED
            ),
            cancelled_orders=sum(
                1 for o in all_orders if o.status == OrderStatus.CANCELLED
            ),
            failed_orders=sum(
                1 for o in all_orders if o.status == OrderStatus.FAILED
            ),
            total_tables_requested=sum(len(o.stops) for o in all_orders),
            tables_delivered=sum(len(o.delivered_stops) for o in all_orders),
            tables_cancelled=sum(len(o.cancelled_stops) for o in all_orders),
            tables_timed_out=sum(len(o.timed_out_stops) for o in all_orders),
            tables_skipped=sum(
                sum(1 for s in o.stops if s.status == TableStatus.SKIPPED)
                for o in all_orders
            ),
            kitchen_timeouts=self._kitchen_timeouts,
            kitchen_returns=self._kitchen_returns,
            manually_cleared_orders=self._manually_cleared_orders,
            home_returns=self._home_returns,
        )
