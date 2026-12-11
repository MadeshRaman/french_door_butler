"""Unit tests for Milestone 1 models, LocationManager, and OrderQueueManager."""

from pathlib import Path

import pytest

from french_door_butler.location_manager import (
    DEFAULT_KITCHEN_TIMEOUT_SEC,
    DEFAULT_MAX_NAV_RETRIES,
    DEFAULT_TABLE_TIMEOUT_SEC,
    LocationConfigError,
    LocationManager,
    UnknownLocationError,
)
from french_door_butler.models import (
    CancellationScope,
    OrderStatus,
    ReturnDestination,
    TableStatus,
)
from french_door_butler.order_queue_manager import (
    OrderQueueError,
    OrderQueueManager,
)

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
PARAMS_YAML = PACKAGE_ROOT / "config" / "butler_params.yaml"


class TestLocationManager:
    """Tests for YAML loading, validation, and safe defaults."""

    def test_loads_package_butler_params_yaml(self) -> None:
        manager = LocationManager.from_yaml(PARAMS_YAML)

        assert set(manager.list_locations()) >= {
            "home",
            "kitchen",
            "table1",
            "table2",
            "table3",
        }
        assert manager.get_table_names() == ["table1", "table2", "table3"]
        assert manager.kitchen_timeout_sec == 15.0
        assert manager.table_timeout_sec == 15.0
        assert manager.max_nav_retries == 2
        assert manager.get_pose("home").x == 0.0
        assert manager.get_pose("kitchen").x == 2.0
        assert manager.get_pose("table2").y == 0.0

    def test_missing_timeouts_use_safe_defaults(self) -> None:
        manager = LocationManager.from_dict(
            {
                "locations": {
                    "home": {"x": 0.0, "y": 0.0, "yaw": 0.0},
                    "kitchen": {"x": 1.0, "y": 0.0, "yaw": 0.0},
                    "table1": {"x": 2.0, "y": 1.0, "yaw": 0.0},
                    "table2": {"x": 2.0, "y": 0.0, "yaw": 0.0},
                    "table3": {"x": 2.0, "y": -1.0, "yaw": 0.0},
                }
            }
        )

        assert manager.kitchen_timeout_sec == DEFAULT_KITCHEN_TIMEOUT_SEC
        assert manager.table_timeout_sec == DEFAULT_TABLE_TIMEOUT_SEC
        assert manager.max_nav_retries == DEFAULT_MAX_NAV_RETRIES
        assert len(manager.warnings) == 3

    def test_invalid_timeout_or_missing_location_raises(self) -> None:
        with pytest.raises(LocationConfigError):
            LocationManager.from_dict(
                {
                    "kitchen_timeout_sec": -1.0,
                    "locations": {
                        "home": {"x": 0, "y": 0, "yaw": 0},
                        "kitchen": {"x": 1, "y": 0, "yaw": 0},
                        "table1": {"x": 2, "y": 1, "yaw": 0},
                        "table2": {"x": 2, "y": 0, "yaw": 0},
                        "table3": {"x": 2, "y": -1, "yaw": 0},
                    },
                }
            )

        with pytest.raises(LocationConfigError):
            LocationManager.from_dict(
                {
                    "locations": {
                        "home": {"x": 0, "y": 0, "yaw": 0},
                        "kitchen": {"x": 1, "y": 0, "yaw": 0},
                        "table1": {"x": 2, "y": 1, "yaw": 0},
                    }
                }
            )

    def test_from_yaml_safe_falls_back_on_missing_file(self, tmp_path: Path) -> None:
        missing = tmp_path / "does_not_exist.yaml"
        manager = LocationManager.from_yaml_safe(missing)

        assert manager.has_location("home")
        assert manager.has_location("table2")
        assert manager.warnings

    def test_unknown_location_lookup_raises(self) -> None:
        manager = LocationManager.default()
        with pytest.raises(UnknownLocationError):
            manager.get_pose("table99")


class TestSingleOrderFlows:
    """Tests for single-table orders, timeouts, cancellations, and return paths."""

    def test_single_order_happy_path_returns_home(self) -> None:
        loc = LocationManager.from_yaml(PARAMS_YAML)
        mgr = OrderQueueManager(loc)

        order = mgr.submit_order("table1", items_by_table={"table1": ["espresso"]})
        assert order.status == OrderStatus.IN_PROGRESS
        assert not order.is_multi_table
        assert mgr.get_next_target() == "kitchen"
        assert not mgr.has_food()

        mgr.confirm_kitchen_pickup()
        assert mgr.has_food()
        assert mgr.get_next_target() == "table1"

        mgr.begin_table_delivery("table1")
        assert order.get_stop("table1").status == TableStatus.EN_ROUTE
        mgr.arrive_at_table("table1")
        assert order.get_stop("table1").status == TableStatus.WAITING_CONFIRMATION

        mgr.confirm_table_delivery("table1")
        assert order.status == OrderStatus.COMPLETED
        assert not mgr.has_food()
        assert mgr.decide_return_destination() == ReturnDestination.HOME
        assert mgr.get_next_target() == "home"

        archived = mgr.complete_home_return()
        assert archived is order
        assert mgr.current_order is None

    def test_single_order_kitchen_timeout_skips_and_returns_home(self) -> None:
        mgr = OrderQueueManager(LocationManager.default())
        order = mgr.submit_order(["table2"])

        dest = mgr.handle_kitchen_timeout()
        assert dest == ReturnDestination.HOME
        assert order.kitchen_timed_out
        assert order.status == OrderStatus.CANCELLED
        assert order.get_stop("table2").status == TableStatus.SKIPPED
        assert not mgr.has_food()
        assert mgr.decide_return_destination() == ReturnDestination.HOME

    def test_single_order_table_timeout_returns_kitchen_then_home(self) -> None:
        mgr = OrderQueueManager(LocationManager.default())
        order = mgr.submit_order(["table1"])
        mgr.confirm_kitchen_pickup()
        assert mgr.has_food()

        next_table = mgr.handle_table_timeout("table1")
        assert next_table is None
        assert order.get_stop("table1").status == TableStatus.TIMED_OUT
        assert order.status == OrderStatus.CANCELLED
        assert mgr.has_food()
        assert mgr.decide_return_destination() == ReturnDestination.KITCHEN

        food_ctx = mgr.get_food_context()
        assert food_ctx.requires_kitchen_return
        assert food_ctx.undelivered_food_tables == ["table1"]

        with pytest.raises(OrderQueueError):
            mgr.complete_home_return()

        assert mgr.complete_kitchen_return() == ReturnDestination.HOME
        assert not mgr.has_food()
        assert mgr.decide_return_destination() == ReturnDestination.HOME
        mgr.complete_home_return()


class TestMultiTableOrdersAndCancellations:
    """Tests for multi-table batch orders, per-table cancellation, and routing."""

    def test_multi_table_happy_path_delivers_in_order_and_returns_home(self) -> None:
        mgr = OrderQueueManager(LocationManager.default())
        order = mgr.submit_order(["table1", "table2", "table3"])
        assert order.is_multi_table

        mgr.confirm_kitchen_pickup()
        assert mgr.has_food()

        for expected_table in ("table1", "table2", "table3"):
            assert mgr.get_next_target() == expected_table
            mgr.confirm_table_delivery()

        assert order.status == OrderStatus.COMPLETED
        assert not mgr.has_food()
        assert mgr.decide_return_destination() == ReturnDestination.HOME

    def test_cancel_table2_before_pickup_keeps_table1_and_table3_and_returns_home(
        self,
    ) -> None:
        mgr = OrderQueueManager(LocationManager.default())
        order = mgr.submit_order(["table1", "table2", "table3"])

        assert mgr.cancel_table("table2", reason="guest_left") is True
        stop1 = order.get_stop("table1")
        stop2 = order.get_stop("table2")
        stop3 = order.get_stop("table3")

        assert stop1.status == TableStatus.PENDING
        assert stop2.status == TableStatus.CANCELLED
        assert stop2.cancellation is not None
        assert stop2.cancellation.scope == CancellationScope.TABLE
        assert stop2.cancellation.target_table == "table2"
        assert stop3.status == TableStatus.PENDING

        mgr.confirm_kitchen_pickup()
        assert stop1.food_loaded is True
        assert stop2.food_loaded is False
        assert stop3.food_loaded is True

        assert mgr.get_next_target() == "table1"
        mgr.confirm_table_delivery()
        assert mgr.get_next_target() == "table3"
        mgr.confirm_table_delivery()

        assert order.status == OrderStatus.PARTIALLY_COMPLETED
        assert not mgr.has_food()
        assert mgr.decide_return_destination() == ReturnDestination.HOME

    def test_cancel_table2_after_pickup_preserves_table1_and_table3_and_returns_kitchen(
        self,
    ) -> None:
        mgr = OrderQueueManager(LocationManager.default())
        order = mgr.submit_order(["table1", "table2", "table3"])
        mgr.confirm_kitchen_pickup()

        mgr.confirm_table_delivery("table1")
        assert mgr.cancel_table("table2", reason="customer_cancelled") is True

        assert order.get_stop("table1").status == TableStatus.DELIVERED
        assert order.get_stop("table2").status == TableStatus.CANCELLED
        assert order.get_stop("table3").status == TableStatus.PENDING
        assert mgr.get_next_target() == "table3"

        mgr.confirm_table_delivery("table3")
        assert order.status == OrderStatus.PARTIALLY_COMPLETED
        assert mgr.has_food()
        assert mgr.get_food_context().undelivered_food_tables == ["table2"]
        assert mgr.decide_return_destination() == ReturnDestination.KITCHEN

        mgr.complete_kitchen_return()
        assert not mgr.has_food()
        assert mgr.decide_return_destination() == ReturnDestination.HOME

    def test_cannot_cancel_already_delivered_table_without_corrupting_siblings(
        self,
    ) -> None:
        mgr = OrderQueueManager(LocationManager.default())
        order = mgr.submit_order(["table1", "table2", "table3"])
        mgr.confirm_kitchen_pickup()
        mgr.confirm_table_delivery("table1")

        assert mgr.cancel_table("table1", reason="too_late") is False
        assert order.get_stop("table1").status == TableStatus.DELIVERED
        assert order.get_stop("table2").status == TableStatus.PENDING
        assert order.get_stop("table3").status == TableStatus.PENDING

    def test_multi_table_skip_by_timeout_continues_batch_then_returns_kitchen(
        self,
    ) -> None:
        mgr = OrderQueueManager(LocationManager.default())
        order = mgr.submit_order(["table1", "table2", "table3"])
        mgr.confirm_kitchen_pickup()

        assert mgr.handle_table_timeout("table1") == "table2"
        mgr.confirm_table_delivery("table2")
        mgr.confirm_table_delivery("table3")

        assert order.status == OrderStatus.PARTIALLY_COMPLETED
        assert order.get_stop("table1").status == TableStatus.TIMED_OUT
        assert order.get_stop("table2").status == TableStatus.DELIVERED
        assert order.get_stop("table3").status == TableStatus.DELIVERED
        assert mgr.has_food()
        assert mgr.decide_return_destination() == ReturnDestination.KITCHEN

    def test_cancel_order_before_vs_after_pickup(self) -> None:
        mgr = OrderQueueManager(LocationManager.default())

        order1 = mgr.submit_order(["table1", "table2"], order_id="ord_pre")
        assert mgr.cancel_order("changed_mind") is True
        assert order1.status == OrderStatus.CANCELLED
        assert not mgr.has_food()
        assert mgr.decide_return_destination() == ReturnDestination.HOME
        mgr.complete_home_return()

        order2 = mgr.submit_order(["table1", "table2", "table3"], order_id="ord_post")
        mgr.confirm_kitchen_pickup()
        mgr.confirm_table_delivery("table1")
        assert mgr.cancel_order("emergency_stop") is True

        assert order2.status == OrderStatus.PARTIALLY_COMPLETED
        assert order2.get_stop("table1").status == TableStatus.DELIVERED
        assert order2.get_stop("table2").status == TableStatus.CANCELLED
        assert order2.get_stop("table3").status == TableStatus.CANCELLED
        assert mgr.has_food()
        assert mgr.get_food_context().undelivered_food_tables == ["table2", "table3"]
        assert mgr.decide_return_destination() == ReturnDestination.KITCHEN


class TestQueueingValidationAndStats:
    """Tests for FIFO order queueing, input validation, summaries, and stats."""

    def test_fifo_queue_and_queued_order_cancellation(self) -> None:
        mgr = OrderQueueManager(LocationManager.default())
        first = mgr.submit_order(["table1"], order_id="o1")
        second = mgr.submit_order(["table2"], order_id="o2")
        third = mgr.submit_order(["table3"], order_id="o3")

        assert mgr.current_order is first
        assert [o.order_id for o in mgr.pending_orders] == ["o2", "o3"]

        assert mgr.cancel_order("customer_left", order_id="o2") is True
        assert second.status == OrderStatus.CANCELLED
        assert [o.order_id for o in mgr.pending_orders] == ["o3"]

        mgr.confirm_kitchen_pickup("o1")
        mgr.confirm_table_delivery("table1", order_id="o1")
        mgr.complete_home_return("o1")

        next_active = mgr.start_next_order()
        assert next_active is third
        assert next_active.status == OrderStatus.IN_PROGRESS

    def test_validation_guards(self) -> None:
        mgr = OrderQueueManager(LocationManager.default())

        with pytest.raises(OrderQueueError):
            mgr.submit_order([])

        with pytest.raises(OrderQueueError):
            mgr.submit_order(["table1", "table1"])

        with pytest.raises(OrderQueueError):
            mgr.submit_order(["kitchen"])

        with pytest.raises(OrderQueueError):
            mgr.submit_order(["table99"])

        mgr.submit_order(["table1"])
        with pytest.raises(OrderQueueError):
            mgr.confirm_table_delivery("table1")

    def test_order_summary_and_butler_stats(self) -> None:
        mgr = OrderQueueManager(LocationManager.default())

        mgr.submit_order(["table1", "table2"], order_id="batch_1")
        mgr.confirm_kitchen_pickup()
        mgr.confirm_table_delivery("table1")
        mgr.handle_table_timeout("table2")
        mgr.complete_kitchen_return()
        mgr.complete_home_return()

        summary = mgr.get_order_summary("batch_1")
        assert summary.status == OrderStatus.PARTIALLY_COMPLETED
        assert summary.delivered_tables == ["table1"]
        assert summary.timed_out_tables == ["table2"]
        assert summary.return_destination == ReturnDestination.HOME

        mgr.submit_order(["table3"], order_id="single_timeout")
        mgr.handle_kitchen_timeout()
        mgr.complete_home_return()

        stats = mgr.get_stats()
        assert stats.total_orders == 2
        assert stats.partially_completed_orders == 1
        assert stats.cancelled_orders == 1
        assert stats.total_tables_requested == 3
        assert stats.tables_delivered == 1
        assert stats.tables_timed_out == 1
        assert stats.tables_skipped == 1
        assert stats.kitchen_timeouts == 1
        assert stats.kitchen_returns == 1
        assert stats.home_returns == 2
