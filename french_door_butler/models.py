"""Domain models, enums, and summary/stats structures for french_door_butler."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class OrderStatus(str, Enum):
    """Lifecycle status of a delivery order."""

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    PARTIALLY_COMPLETED = "partially_completed"
    CANCELLED = "cancelled"
    FAILED = "failed"

    @property
    def is_terminal(self) -> bool:
        """Return True if the order status is terminal."""
        return self in {
            OrderStatus.COMPLETED,
            OrderStatus.PARTIALLY_COMPLETED,
            OrderStatus.CANCELLED,
            OrderStatus.FAILED,
        }


class TableStatus(str, Enum):
    """Lifecycle status of a single table stop within an order."""

    PENDING = "pending"
    EN_ROUTE = "en_route"
    WAITING_CONFIRMATION = "waiting_confirmation"
    DELIVERED = "delivered"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"

    @property
    def is_terminal(self) -> bool:
        """Return True if no further delivery actions apply to this stop."""
        return self in {
            TableStatus.DELIVERED,
            TableStatus.TIMED_OUT,
            TableStatus.CANCELLED,
            TableStatus.SKIPPED,
        }


class CancellationScope(str, Enum):
    """Target scope of a cancellation event."""

    ORDER = "order"
    TABLE = "table"


class ReturnDestination(str, Enum):
    """Destination the butler should return to after serving/aborting."""

    HOME = "home"
    KITCHEN = "kitchen"


@dataclass(frozen=True)
class Pose2D:
    """2D navigation pose (x, y, yaw) in map coordinates."""

    x: float
    y: float
    yaw: float = 0.0

    def __post_init__(self) -> None:
        for axis_name, value in (("x", self.x), ("y", self.y), ("yaw", self.yaw)):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(
                    f"Pose2D.{axis_name} must be a finite number, got {type(value).__name__}"
                )
            numeric = float(value)
            if not math.isfinite(numeric):
                raise ValueError(f"Pose2D.{axis_name} must be finite, got {value}")
            object.__setattr__(self, axis_name, numeric)

    def to_dict(self) -> dict[str, float]:
        """Serialize pose to a plain dictionary."""
        return {"x": self.x, "y": self.y, "yaw": self.yaw}


@dataclass
class CancellationInfo:
    """Structured metadata describing an order-level or table-level cancellation."""

    cancelled: bool = False
    scope: Optional[CancellationScope] = None
    target_table: Optional[str] = None
    reason: str = ""
    cancelled_at: Optional[float] = None


@dataclass
class TableStop:
    """Represents a single table delivery target within an order."""

    table_id: str
    items: list[str] = field(default_factory=list)
    status: TableStatus = TableStatus.PENDING
    food_loaded: bool = False
    food_returned_to_kitchen: bool = False
    food_manually_cleared: bool = False
    confirmed: bool = False
    timed_out: bool = False
    cancellation: Optional[CancellationInfo] = None
    notes: str = ""

    @property
    def is_delivered(self) -> bool:
        """Return True if food was delivered and confirmed at this table."""
        return self.status == TableStatus.DELIVERED

    @property
    def is_cancelled(self) -> bool:
        """Return True if this table stop was cancelled."""
        return self.status == TableStatus.CANCELLED

    @property
    def is_timed_out(self) -> bool:
        """Return True if confirmation timed out at this table."""
        return self.status == TableStatus.TIMED_OUT

    @property
    def is_skipped(self) -> bool:
        """Return True if this table stop ended without delivery."""
        return self.status in {
            TableStatus.TIMED_OUT,
            TableStatus.CANCELLED,
            TableStatus.SKIPPED,
        }

    @property
    def is_terminal(self) -> bool:
        """Return True if this stop requires no further visits."""
        return self.status.is_terminal

    @property
    def is_active(self) -> bool:
        """Return True if this stop is still awaiting visit/delivery."""
        return not self.status.is_terminal

    @property
    def has_undelivered_food(self) -> bool:
        """Return True if food for this table is currently on the robot."""
        return (
            self.food_loaded
            and not self.is_delivered
            and not self.food_returned_to_kitchen
            and not self.food_manually_cleared
        )


@dataclass
class Order:
    """Represents a single-table or multi-table butler delivery order."""

    order_id: str
    stops: list[TableStop]
    status: OrderStatus = OrderStatus.PENDING
    kitchen_confirmed: bool = False
    kitchen_timed_out: bool = False
    has_food: bool = False
    cancellation: Optional[CancellationInfo] = None
    return_destination: Optional[ReturnDestination] = None
    kitchen_return_completed: bool = False
    food_recovery_disposition: Optional[str] = None
    require_confirmation: Optional[bool] = None
    created_at: float = field(default_factory=time.time)
    completed_at: Optional[float] = None

    @property
    def is_multi_table(self) -> bool:
        """Return True if this order targets more than one table."""
        return len(self.stops) > 1

    @property
    def table_ids(self) -> list[str]:
        """Return ordered table IDs for this order."""
        return [stop.table_id for stop in self.stops]

    @property
    def active_stops(self) -> list[TableStop]:
        """Return stops that are still awaiting delivery."""
        return [stop for stop in self.stops if stop.is_active]

    @property
    def delivered_stops(self) -> list[TableStop]:
        """Return stops that have been delivered."""
        return [stop for stop in self.stops if stop.is_delivered]

    @property
    def cancelled_stops(self) -> list[TableStop]:
        """Return stops that were cancelled."""
        return [stop for stop in self.stops if stop.is_cancelled]

    @property
    def timed_out_stops(self) -> list[TableStop]:
        """Return stops that timed out awaiting confirmation."""
        return [stop for stop in self.stops if stop.is_timed_out]

    @property
    def skipped_stops(self) -> list[TableStop]:
        """Return stops that ended without delivery (cancelled, timed out, skipped)."""
        return [stop for stop in self.stops if stop.is_skipped]

    @property
    def undelivered_food_stops(self) -> list[TableStop]:
        """Return stops whose loaded food is still on the robot."""
        return [stop for stop in self.stops if stop.has_undelivered_food]

    def get_stop(self, table_id: str) -> Optional[TableStop]:
        """Return the TableStop matching table_id, or None if not in this order."""
        for stop in self.stops:
            if stop.table_id == table_id:
                return stop
        return None

    def refresh_has_food(self) -> bool:
        """Recompute and synchronize has_food from per-stop food state."""
        self.has_food = any(stop.has_undelivered_food for stop in self.stops)
        return self.has_food


@dataclass(frozen=True)
class FoodContext:
    """Snapshot of food-on-board state used for routing decisions."""

    order_id: str
    has_food: bool
    kitchen_confirmed: bool
    loaded_tables: list[str]
    delivered_tables: list[str]
    pending_delivery_tables: list[str]
    undelivered_food_tables: list[str]
    requires_kitchen_return: bool


@dataclass(frozen=True)
class OrderSummary:
    """Structured summary of an order's execution outcome."""

    order_id: str
    status: OrderStatus
    is_multi_table: bool
    total_tables: int
    delivered_tables: list[str]
    cancelled_tables: list[str]
    timed_out_tables: list[str]
    skipped_tables: list[str]
    active_tables: list[str]
    kitchen_confirmed: bool
    kitchen_timed_out: bool
    has_food: bool
    return_destination: Optional[ReturnDestination]
    cancellation_reason: str = ""
    food_recovery_disposition: Optional[str] = None


@dataclass(frozen=True)
class ButlerStats:
    """Aggregate statistics across all processed and queued orders."""

    total_orders: int = 0
    pending_orders: int = 0
    active_orders: int = 0
    completed_orders: int = 0
    partially_completed_orders: int = 0
    cancelled_orders: int = 0
    failed_orders: int = 0
    total_tables_requested: int = 0
    tables_delivered: int = 0
    tables_cancelled: int = 0
    tables_timed_out: int = 0
    tables_skipped: int = 0
    kitchen_timeouts: int = 0
    kitchen_returns: int = 0
    manually_cleared_orders: int = 0
    home_returns: int = 0
