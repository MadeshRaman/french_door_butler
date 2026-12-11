"""Unit tests for Milestone 3 ButlerStateMachine (Scenarios 1-4) and payload parsers."""

import importlib.util
import json
import sys
import types
from types import SimpleNamespace

import pytest

from french_door_butler.location_manager import LocationManager
from french_door_butler.models import (
    CancellationScope,
    OrderStatus,
    ReturnDestination,
    TableStatus,
)
from french_door_butler.state_machine import (
    ButlerStateMachine,
    OrchestratorState,
    parse_cancel_payload,
    parse_confirm_payload,
    parse_order_submission_ex,
    parse_recover_payload,
)


class TestPayloadParsers:
    """Tests for /butler/orders/confirm and /butler/orders/cancel payload parsers."""

    def test_parse_confirm_payload_json_and_strings(self) -> None:
        cmd1 = parse_confirm_payload('{"location": "kitchen"}')
        assert cmd1.location == "kitchen"
        assert cmd1.order_id is None

        cmd2 = parse_confirm_payload('{"location": "table1", "order_id": "ord_42"}')
        assert cmd2.location == "table1"
        assert cmd2.order_id == "ord_42"

        cmd3 = parse_confirm_payload('{"table": "table2"}')
        assert cmd3.location == "table2"

        assert parse_confirm_payload("kitchen").location == "kitchen"
        assert parse_confirm_payload("table3").location == "table3"
        assert parse_confirm_payload("confirm").location is None

    def test_parse_confirm_payload_invalid_raises(self) -> None:
        for bad in ("", "   ", "{bad json", "[1, 2]", '{"order_id": "o1"}'):
            with pytest.raises(ValueError):
                parse_confirm_payload(bad)

    def test_parse_cancel_payload_json_and_strings(self) -> None:
        c1 = parse_cancel_payload('{"scope": "ORDER"}')
        assert c1.scope == CancellationScope.ORDER
        assert c1.table_id is None

        c2 = parse_cancel_payload('{"scope": "TABLE", "table_id": "table2", "reason": "left"}')
        assert c2.scope == CancellationScope.TABLE
        assert c2.table_id == "table2"
        assert c2.reason == "left"

        c3 = parse_cancel_payload("ORDER")
        assert c3.scope == CancellationScope.ORDER

        c4 = parse_cancel_payload("TABLE:table2")
        assert c4.scope == CancellationScope.TABLE
        assert c4.table_id == "table2"

        c5 = parse_cancel_payload("table1")
        assert c5.scope == CancellationScope.TABLE
        assert c5.table_id == "table1"

    def test_parse_cancel_payload_invalid_raises(self) -> None:
        for bad in (
            "",
            "{bad",
            '{"scope": "TABLE"}',
            '{"scope": "UNKNOWN"}',
            '{"table_id": "table1"}',
            "INVALID:table1",
        ):
            with pytest.raises(ValueError):
                parse_cancel_payload(bad)


class TestScenarios1To4StateMachine:
    """Tests for Scenarios 1, 2, 3a, 3b, 4 and stale timer/goal guards."""

    def test_scenario_1_no_confirmation_home_kitchen_table_home(self) -> None:
        sm = ButlerStateMachine(LocationManager.default(), require_confirmation=False)

        r1 = sm.submit_order(["table1"], order_id="s1")
        assert r1.accepted
        assert sm.state == OrchestratorState.NAVIGATING_TO_KITCHEN
        assert r1.next_navigation is not None
        assert r1.next_navigation.target_name == "kitchen"
        assert r1.start_timer is None

        # Arrived at kitchen -> auto-confirm pickup -> head to table1
        r2 = sm.on_nav_succeeded(r1.next_navigation.generation_id)
        assert r2.accepted
        assert sm.state == OrchestratorState.NAVIGATING_TO_TABLE
        assert sm.queue_manager.current_order.has_food is True
        assert r2.next_navigation is not None
        assert r2.next_navigation.target_name == "table1"
        assert r2.start_timer is None

        # Arrived at table1 -> auto-confirm delivery -> head home
        r3 = sm.on_nav_succeeded(r2.next_navigation.generation_id)
        assert r3.accepted
        assert sm.state == OrchestratorState.RETURNING_HOME
        assert sm.queue_manager.current_order.has_food is False
        assert r3.next_navigation is not None
        assert r3.next_navigation.target_name == "home"

        # Arrived home -> idle
        r4 = sm.on_nav_succeeded(r3.next_navigation.generation_id)
        assert r4.accepted
        assert sm.state == OrchestratorState.IDLE
        assert sm.queue_manager.current_order is None
        assert sm.queue_manager.completed_orders[0].status == OrderStatus.COMPLETED

    def test_scenario_2_confirmation_required_happy_path_and_timer_cancel(self) -> None:
        sm = ButlerStateMachine(LocationManager.default(), require_confirmation=True)

        r1 = sm.submit_order(["table1"], order_id="s2")
        assert sm.state == OrchestratorState.NAVIGATING_TO_KITCHEN

        # Arrives at kitchen -> enters WAITING_KITCHEN_CONFIRMATION and starts timer
        r2 = sm.on_nav_succeeded(r1.next_navigation.generation_id)
        assert sm.state == OrchestratorState.WAITING_KITCHEN_CONFIRMATION
        assert r2.start_timer is not None
        assert r2.start_timer.expected_state == OrchestratorState.WAITING_KITCHEN_CONFIRMATION
        kitchen_timer_gen = r2.start_timer.timer_generation_id

        # Wrong location confirmation must be ignored without clearing state/timer
        bad_confirm = sm.confirm(location="table1")
        assert not bad_confirm.accepted
        assert sm.state == OrchestratorState.WAITING_KITCHEN_CONFIRMATION

        # Valid kitchen confirmation cancels timer and navigates to table1
        r3 = sm.confirm(location="kitchen")
        assert r3.accepted
        assert r3.cancel_active_timer is True
        assert sm.state == OrchestratorState.NAVIGATING_TO_TABLE
        assert sm.queue_manager.current_order.has_food is True
        assert r3.next_navigation.target_name == "table1"

        # Stale kitchen timer firing after confirmation must be ignored
        stale_k_timeout = sm.on_confirmation_timeout(
            kitchen_timer_gen,
            OrchestratorState.WAITING_KITCHEN_CONFIRMATION,
            "s2",
        )
        assert not stale_k_timeout.accepted
        assert stale_k_timeout.error == "stale_timer_callback"
        assert sm.state == OrchestratorState.NAVIGATING_TO_TABLE

        # Arrives at table1 -> enters WAITING_TABLE_CONFIRMATION and starts table timer
        r4 = sm.on_nav_succeeded(r3.next_navigation.generation_id)
        assert sm.state == OrchestratorState.WAITING_TABLE_CONFIRMATION
        assert r4.start_timer is not None
        table_timer_gen = r4.start_timer.timer_generation_id

        # Valid table confirmation cancels timer and returns home
        r5 = sm.confirm(location="table1")
        assert r5.accepted
        assert r5.cancel_active_timer is True
        assert sm.state == OrchestratorState.RETURNING_HOME
        assert r5.next_navigation.target_name == "home"

        # Stale table timer firing after confirmation must be ignored
        stale_t_timeout = sm.on_confirmation_timeout(
            table_timer_gen,
            OrchestratorState.WAITING_TABLE_CONFIRMATION,
            "s2",
            table_id="table1",
        )
        assert not stale_t_timeout.accepted
        assert sm.state == OrchestratorState.RETURNING_HOME

        r6 = sm.on_nav_succeeded(r5.next_navigation.generation_id)
        assert sm.state == OrchestratorState.IDLE
        assert sm.queue_manager.completed_orders[0].status == OrderStatus.COMPLETED

    def test_scenario_2_and_3a_kitchen_timeout_returns_home(self) -> None:
        sm = ButlerStateMachine(LocationManager.default(), require_confirmation=True)

        r1 = sm.submit_order(["table2"], order_id="s3a")
        r2 = sm.on_nav_succeeded(r1.next_navigation.generation_id)
        assert sm.state == OrchestratorState.WAITING_KITCHEN_CONFIRMATION
        assert r2.start_timer is not None

        # No confirmation arrives before kitchen_timeout_sec
        r3 = sm.on_confirmation_timeout(
            r2.start_timer.timer_generation_id,
            OrchestratorState.WAITING_KITCHEN_CONFIRMATION,
            "s3a",
        )
        assert r3.accepted
        assert sm.queue_manager.current_order.has_food is False
        assert sm.queue_manager.current_order.status == OrderStatus.CANCELLED
        assert sm.queue_manager.current_order.get_stop("table2").status == TableStatus.SKIPPED
        assert sm.state == OrchestratorState.RETURNING_HOME
        assert r3.next_navigation.target_name == ReturnDestination.HOME.value
        assert [ev.event_type for ev in r3.events] == ["KITCHEN_TIMEOUT", "RETURN_ROUTED"]

        r4 = sm.on_nav_succeeded(r3.next_navigation.generation_id)
        assert r4.accepted
        assert sm.state == OrchestratorState.IDLE
        assert sm.queue_manager.get_stats().kitchen_timeouts == 1
        assert sm.queue_manager.get_stats().home_returns == 1

    def test_scenario_3b_table_timeout_with_food_returns_kitchen_then_home(self) -> None:
        sm = ButlerStateMachine(LocationManager.default(), require_confirmation=True)

        r1 = sm.submit_order(["table1"], order_id="s3b")
        r2 = sm.on_nav_succeeded(r1.next_navigation.generation_id)
        r3 = sm.confirm(location="kitchen")
        assert sm.queue_manager.current_order.has_food is True

        r4 = sm.on_nav_succeeded(r3.next_navigation.generation_id)
        assert sm.state == OrchestratorState.WAITING_TABLE_CONFIRMATION
        assert r4.start_timer is not None

        # Table confirmation times out -> has_food=True -> return to kitchen first
        r5 = sm.on_confirmation_timeout(
            r4.start_timer.timer_generation_id,
            OrchestratorState.WAITING_TABLE_CONFIRMATION,
            "s3b",
            table_id="table1",
        )
        assert r5.accepted
        assert sm.queue_manager.current_order.has_food is True
        assert sm.queue_manager.current_order.get_stop("table1").status == TableStatus.TIMED_OUT
        assert sm.state == OrchestratorState.RETURNING_TO_KITCHEN
        assert r5.next_navigation.target_name == ReturnDestination.KITCHEN.value
        assert [ev.event_type for ev in r5.events] == ["TABLE_TIMEOUT", "RETURN_ROUTED"]

        # Arrives at kitchen -> unloads food -> routes home
        r6 = sm.on_nav_succeeded(r5.next_navigation.generation_id)
        assert r6.accepted
        assert sm.queue_manager.current_order.has_food is False
        assert sm.state == OrchestratorState.RETURNING_HOME
        assert r6.next_navigation.target_name == ReturnDestination.HOME.value

        # Arrives home -> idle
        r7 = sm.on_nav_succeeded(r6.next_navigation.generation_id)
        assert r7.accepted
        assert sm.state == OrchestratorState.IDLE
        stats = sm.queue_manager.get_stats()
        assert stats.kitchen_returns == 1
        assert stats.home_returns == 1

    def test_scenario_4_cancel_while_moving_to_kitchen_cancels_goal_and_returns_home(
        self,
    ) -> None:
        sm = ButlerStateMachine(LocationManager.default(), require_confirmation=True)

        r1 = sm.submit_order(["table1"], order_id="s4_kitchen")
        kitchen_gen_id = r1.next_navigation.generation_id
        assert sm.state == OrchestratorState.NAVIGATING_TO_KITCHEN

        r_cancel = sm.cancel(CancellationScope.ORDER, reason="aborted_early")
        assert r_cancel.accepted
        assert r_cancel.cancel_active_nav_goal is True
        assert r_cancel.cancel_active_timer is True
        assert sm.state == OrchestratorState.RETURNING_HOME
        assert r_cancel.next_navigation is not None
        assert r_cancel.next_navigation.target_name == "home"
        assert r_cancel.next_navigation.generation_id > kitchen_gen_id
        assert sm.queue_manager.current_order.has_food is False

        # Stale result from cancelled kitchen goal must be ignored
        stale = sm.on_nav_succeeded(kitchen_gen_id)
        assert not stale.accepted
        assert stale.error == "stale_goal_generation"
        assert sm.state == OrchestratorState.RETURNING_HOME

        r_home = sm.on_nav_succeeded(r_cancel.next_navigation.generation_id)
        assert r_home.accepted
        assert sm.state == OrchestratorState.IDLE

    def test_scenario_4_cancel_while_moving_to_table_cancels_goal_and_returns_kitchen_then_home(
        self,
    ) -> None:
        sm = ButlerStateMachine(LocationManager.default(), require_confirmation=True)

        r1 = sm.submit_order(["table2"], order_id="s4_table")
        sm.on_nav_succeeded(r1.next_navigation.generation_id)
        r3 = sm.confirm(location="kitchen")
        table_gen_id = r3.next_navigation.generation_id
        assert sm.state == OrchestratorState.NAVIGATING_TO_TABLE
        assert sm.queue_manager.current_order.has_food is True

        # Cancel single-table order via TABLE scope while robot is en route to table2
        r_cancel = sm.cancel(
            CancellationScope.TABLE, table_id="table2", reason="guest_left"
        )
        assert r_cancel.accepted
        assert r_cancel.cancel_active_nav_goal is True
        assert sm.state == OrchestratorState.RETURNING_TO_KITCHEN
        assert r_cancel.next_navigation is not None
        assert r_cancel.next_navigation.target_name == "kitchen"
        assert r_cancel.next_navigation.generation_id > table_gen_id
        assert sm.queue_manager.current_order.has_food is True

        # Stale callback from aborted table2 goal must be ignored
        stale = sm.on_nav_succeeded(table_gen_id)
        assert not stale.accepted
        assert sm.state == OrchestratorState.RETURNING_TO_KITCHEN

        # Arrive at kitchen -> unload food -> go home
        r_kitchen = sm.on_nav_succeeded(r_cancel.next_navigation.generation_id)
        assert r_kitchen.accepted
        assert sm.state == OrchestratorState.RETURNING_HOME
        assert r_kitchen.next_navigation.target_name == "home"
        assert sm.queue_manager.current_order.has_food is False

        r_home = sm.on_nav_succeeded(r_kitchen.next_navigation.generation_id)
        assert r_home.accepted
        assert sm.state == OrchestratorState.IDLE

    def test_cancel_while_waiting_table_confirmation_cancels_timer_and_returns_kitchen(
        self,
    ) -> None:
        sm = ButlerStateMachine(LocationManager.default(), require_confirmation=True)

        r1 = sm.submit_order(["table3"], order_id="s4_wait")
        sm.on_nav_succeeded(r1.next_navigation.generation_id)
        r3 = sm.confirm(location="kitchen")
        r4 = sm.on_nav_succeeded(r3.next_navigation.generation_id)
        assert sm.state == OrchestratorState.WAITING_TABLE_CONFIRMATION
        timer_gen = r4.start_timer.timer_generation_id

        r_cancel = sm.cancel(CancellationScope.ORDER, reason="cancel_at_table")
        assert r_cancel.accepted
        assert r_cancel.cancel_active_timer is True
        assert r_cancel.cancel_active_nav_goal is False
        assert sm.state == OrchestratorState.RETURNING_TO_KITCHEN

        # Stale timer after cancel must be ignored
        stale_timer = sm.on_confirmation_timeout(
            timer_gen,
            OrchestratorState.WAITING_TABLE_CONFIRMATION,
            "s4_wait",
            table_id="table3",
        )
        assert not stale_timer.accepted
        assert sm.state == OrchestratorState.RETURNING_TO_KITCHEN

    def test_per_order_require_confirmation_override(self) -> None:
        parsed_s1 = parse_order_submission_ex(
            '{"tables": ["table1"], "order_id": "o1", "require_confirmation": false}'
        )
        assert parsed_s1.require_confirmation is False

        sm = ButlerStateMachine(LocationManager.default(), require_confirmation=True)
        r1 = sm.submit_order(
            parsed_s1.tables,
            order_id=parsed_s1.order_id,
            require_confirmation=parsed_s1.require_confirmation,
        )
        r2 = sm.on_nav_succeeded(r1.next_navigation.generation_id)
        # Override require_confirmation=False skips waiting even when default is True
        assert sm.state == OrchestratorState.NAVIGATING_TO_TABLE
        assert r2.start_timer is None


class TestScenarios5To7BatchStateMachine:
    """Tests for Scenarios 5, 6, and 7 (multi-table batch, skips, and cancellations)."""

    def test_scenario_5_batch_no_skips_delivers_all_and_returns_home(self) -> None:
        sm = ButlerStateMachine(LocationManager.default(), require_confirmation=True)

        r1 = sm.submit_order(["table1", "table2", "table3"], order_id="s5")
        assert sm.state == OrchestratorState.NAVIGATING_TO_KITCHEN
        sm.on_nav_succeeded(r1.next_navigation.generation_id)
        assert sm.state == OrchestratorState.WAITING_KITCHEN_CONFIRMATION

        r_nav = sm.confirm(location="kitchen")
        assert sm.queue_manager.current_order.has_food is True

        for expected_table in ("table1", "table2", "table3"):
            assert r_nav.next_navigation is not None
            assert r_nav.next_navigation.target_name == expected_table
            assert sm.state == OrchestratorState.NAVIGATING_TO_TABLE
            r_wait = sm.on_nav_succeeded(r_nav.next_navigation.generation_id)
            assert sm.state == OrchestratorState.WAITING_TABLE_CONFIRMATION
            assert r_wait.start_timer is not None
            r_nav = sm.confirm(location=expected_table)

        # After table3, all food delivered -> return directly HOME
        assert sm.queue_manager.current_order.has_food is False
        assert sm.state == OrchestratorState.RETURNING_HOME
        assert r_nav.next_navigation.target_name == ReturnDestination.HOME.value

        r_done = sm.on_nav_succeeded(r_nav.next_navigation.generation_id)
        assert r_done.accepted
        assert sm.state == OrchestratorState.IDLE
        completed = sm.queue_manager.completed_orders[-1]
        assert completed.status == OrderStatus.COMPLETED
        assert [s.table_id for s in completed.delivered_stops] == [
            "table1",
            "table2",
            "table3",
        ]

    def test_scenario_6_batch_unconfirmed_table1_skip_continues_then_returns_kitchen_home(
        self,
    ) -> None:
        sm = ButlerStateMachine(LocationManager.default(), require_confirmation=True)

        r1 = sm.submit_order(["table1", "table2", "table3"], order_id="s6")
        sm.on_nav_succeeded(r1.next_navigation.generation_id)
        r_t1 = sm.confirm(location="kitchen")

        # Arrive at table1 -> time out waiting confirmation
        r_wait1 = sm.on_nav_succeeded(r_t1.next_navigation.generation_id)
        assert sm.state == OrchestratorState.WAITING_TABLE_CONFIRMATION
        r_to1 = sm.on_confirmation_timeout(
            r_wait1.start_timer.timer_generation_id,
            OrchestratorState.WAITING_TABLE_CONFIRMATION,
            "s6",
            table_id="table1",
        )
        assert r_to1.accepted
        assert sm.queue_manager.current_order.get_stop("table1").status == TableStatus.TIMED_OUT
        assert sm.queue_manager.current_order.has_food is True
        assert sm.state == OrchestratorState.NAVIGATING_TO_TABLE
        assert r_to1.next_navigation.target_name == "table2"

        # Deliver table2 and table3 normally
        sm.on_nav_succeeded(r_to1.next_navigation.generation_id)
        r_t3 = sm.confirm(location="table2")
        assert r_t3.next_navigation.target_name == "table3"

        sm.on_nav_succeeded(r_t3.next_navigation.generation_id)
        r_ret = sm.confirm(location="table3")

        # Undelivered food from table1 remains -> RETURNING_TO_KITCHEN first
        assert sm.queue_manager.current_order.has_food is True
        assert sm.state == OrchestratorState.RETURNING_TO_KITCHEN
        assert r_ret.next_navigation.target_name == ReturnDestination.KITCHEN.value

        r_home = sm.on_nav_succeeded(r_ret.next_navigation.generation_id)
        assert sm.queue_manager.current_order.has_food is False
        assert sm.state == OrchestratorState.RETURNING_HOME
        assert r_home.next_navigation.target_name == ReturnDestination.HOME.value

        sm.on_nav_succeeded(r_home.next_navigation.generation_id)
        assert sm.state == OrchestratorState.IDLE
        completed = sm.queue_manager.completed_orders[-1]
        assert completed.status == OrderStatus.PARTIALLY_COMPLETED
        assert [s.table_id for s in completed.delivered_stops] == ["table2", "table3"]
        assert [s.table_id for s in completed.timed_out_stops] == ["table1"]

    def test_scenario_7a_cancel_table2_before_reaching_table2_continues_to_table3_then_kitchen(
        self,
    ) -> None:
        sm = ButlerStateMachine(LocationManager.default(), require_confirmation=True)

        r1 = sm.submit_order(["table1", "table2", "table3"], order_id="s7_pre")
        sm.on_nav_succeeded(r1.next_navigation.generation_id)
        r_t1 = sm.confirm(location="kitchen")
        assert sm.state == OrchestratorState.NAVIGATING_TO_TABLE
        assert r_t1.next_navigation.target_name == "table1"

        # Cancel table2 while robot is still navigating to table1
        r_cancel = sm.cancel(
            CancellationScope.TABLE, table_id="table2", reason="table2_canceled"
        )
        assert r_cancel.accepted
        assert r_cancel.cancel_active_nav_goal is False
        assert r_cancel.next_navigation is None
        assert sm.state == OrchestratorState.NAVIGATING_TO_TABLE
        assert sm.queue_manager.current_order.get_stop("table2").status == TableStatus.CANCELLED
        assert sm.queue_manager.current_order.get_stop("table1").status == TableStatus.EN_ROUTE
        assert sm.queue_manager.current_order.get_stop("table3").status == TableStatus.PENDING

        # Finish table1 -> skips table2 -> goes straight to table3
        sm.on_nav_succeeded(r_t1.next_navigation.generation_id)
        r_t3 = sm.confirm(location="table1")
        assert r_t3.next_navigation.target_name == "table3"

        sm.on_nav_succeeded(r_t3.next_navigation.generation_id)
        r_ret = sm.confirm(location="table3")

        # table2 food still loaded -> kitchen first, then home
        assert sm.queue_manager.current_order.has_food is True
        assert sm.state == OrchestratorState.RETURNING_TO_KITCHEN
        assert r_ret.next_navigation.target_name == ReturnDestination.KITCHEN.value

        r_home = sm.on_nav_succeeded(r_ret.next_navigation.generation_id)
        assert sm.state == OrchestratorState.RETURNING_HOME
        assert r_home.next_navigation.target_name == ReturnDestination.HOME.value

        sm.on_nav_succeeded(r_home.next_navigation.generation_id)
        assert sm.state == OrchestratorState.IDLE
        completed = sm.queue_manager.completed_orders[-1]
        assert completed.status == OrderStatus.PARTIALLY_COMPLETED
        assert [s.table_id for s in completed.delivered_stops] == ["table1", "table3"]
        assert [s.table_id for s in completed.cancelled_stops] == ["table2"]

    def test_scenario_7b_cancel_table2_while_navigating_to_table2_preempts_goal_and_continues(
        self,
    ) -> None:
        sm = ButlerStateMachine(LocationManager.default(), require_confirmation=True)

        r1 = sm.submit_order(["table1", "table2", "table3"], order_id="s7_active_nav")
        sm.on_nav_succeeded(r1.next_navigation.generation_id)
        r_t1 = sm.confirm(location="kitchen")
        sm.on_nav_succeeded(r_t1.next_navigation.generation_id)
        r_t2 = sm.confirm(location="table1")
        assert sm.state == OrchestratorState.NAVIGATING_TO_TABLE
        assert r_t2.next_navigation.target_name == "table2"
        t2_gen = r_t2.next_navigation.generation_id

        # Cancel table2 while actively navigating to table2
        r_cancel = sm.cancel(
            CancellationScope.TABLE, table_id="table2", reason="cancel_midway"
        )
        assert r_cancel.accepted
        assert r_cancel.cancel_active_nav_goal is True
        assert r_cancel.cancel_active_timer is True
        assert sm.state == OrchestratorState.NAVIGATING_TO_TABLE
        assert r_cancel.next_navigation is not None
        assert r_cancel.next_navigation.target_name == "table3"
        assert r_cancel.next_navigation.generation_id > t2_gen

        # Late result from aborted table2 goal must be ignored
        stale = sm.on_nav_succeeded(t2_gen)
        assert not stale.accepted
        assert sm.state == OrchestratorState.NAVIGATING_TO_TABLE

        # Finish table3 -> kitchen -> home
        sm.on_nav_succeeded(r_cancel.next_navigation.generation_id)
        r_ret = sm.confirm(location="table3")
        assert sm.state == OrchestratorState.RETURNING_TO_KITCHEN
        assert r_ret.next_navigation.target_name == ReturnDestination.KITCHEN.value

        r_home = sm.on_nav_succeeded(r_ret.next_navigation.generation_id)
        assert sm.state == OrchestratorState.RETURNING_HOME
        sm.on_nav_succeeded(r_home.next_navigation.generation_id)
        assert sm.state == OrchestratorState.IDLE

    def test_scenario_7c_cancel_table2_while_waiting_at_table2_cancels_timer_and_continues(
        self,
    ) -> None:
        sm = ButlerStateMachine(LocationManager.default(), require_confirmation=True)

        r1 = sm.submit_order(["table1", "table2", "table3"], order_id="s7_wait")
        sm.on_nav_succeeded(r1.next_navigation.generation_id)
        r_t1 = sm.confirm(location="kitchen")
        sm.on_nav_succeeded(r_t1.next_navigation.generation_id)
        r_t2 = sm.confirm(location="table1")
        r_wait2 = sm.on_nav_succeeded(r_t2.next_navigation.generation_id)
        assert sm.state == OrchestratorState.WAITING_TABLE_CONFIRMATION
        t2_timer_gen = r_wait2.start_timer.timer_generation_id

        # Cancel table2 while waiting for confirmation at table2
        r_cancel = sm.cancel(
            CancellationScope.TABLE, table_id="table2", reason="no_one_here"
        )
        assert r_cancel.accepted
        assert r_cancel.cancel_active_timer is True
        assert r_cancel.cancel_active_nav_goal is False
        assert sm.state == OrchestratorState.NAVIGATING_TO_TABLE
        assert r_cancel.next_navigation.target_name == "table3"

        # Stale table2 timer must not fire
        stale_t2 = sm.on_confirmation_timeout(
            t2_timer_gen,
            OrchestratorState.WAITING_TABLE_CONFIRMATION,
            "s7_wait",
            table_id="table2",
        )
        assert not stale_t2.accepted
        assert sm.state == OrchestratorState.NAVIGATING_TO_TABLE

        # Finish table3 -> kitchen -> home
        sm.on_nav_succeeded(r_cancel.next_navigation.generation_id)
        r_ret = sm.confirm(location="table3")
        assert sm.state == OrchestratorState.RETURNING_TO_KITCHEN
        r_home = sm.on_nav_succeeded(r_ret.next_navigation.generation_id)
        sm.on_nav_succeeded(r_home.next_navigation.generation_id)
        assert sm.state == OrchestratorState.IDLE


def _install_rclpy_stubs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Provide minimal rclpy/ROS message stubs only when ROS 2 is not in PYTHONPATH."""

    class _FakeFuture:
        def __init__(self, result: object) -> None:
            self._result = result

        def result(self) -> object:
            return self._result

        def add_done_callback(self, cb) -> None:  # type: ignore[no-untyped-def]
            cb(self)

    class _FakeTimer:
        def __init__(self, period: float, callback) -> None:  # type: ignore[no-untyped-def]
            self.period = period
            self.callback = callback
            self.cancelled = False

        def cancel(self) -> None:
            self.cancelled = True

    class _FakeClock:
        def now(self) -> SimpleNamespace:
            return SimpleNamespace(to_msg=lambda: SimpleNamespace(sec=0, nanosec=0))

    class _FakeLogger:
        def info(self, msg: str) -> None:
            pass

        def warning(self, msg: str) -> None:
            pass

        def error(self, msg: str) -> None:
            pass

        def debug(self, msg: str) -> None:
            pass

    class _FakeNode:
        def __init__(self, name: str) -> None:
            self._name = name
            self._params: dict[str, object] = {}
            self._timers: list[_FakeTimer] = []

        def declare_parameter(self, name: str, value: object) -> None:
            self._params[name] = value

        def get_parameter(self, name: str) -> SimpleNamespace:
            return SimpleNamespace(value=self._params[name])

        def create_publisher(self, msg_type: object, topic: str, qos: int) -> SimpleNamespace:
            return SimpleNamespace(publish=lambda m: None)

        def create_subscription(self, msg_type: object, topic: str, cb, qos: int) -> SimpleNamespace:  # type: ignore[no-untyped-def]
            return SimpleNamespace(topic_name=topic, callback=cb)

        def create_client(self, srv_type: object, name: str) -> SimpleNamespace:
            return SimpleNamespace(
                srv_name=name,
                service_is_ready=lambda: False,
                call_async=lambda req: _FakeFuture(),
            )

        def create_timer(self, period: float, cb) -> _FakeTimer:  # type: ignore[no-untyped-def]
            t = _FakeTimer(period, cb)
            self._timers.append(t)
            return t

        def destroy_timer(self, timer: _FakeTimer) -> None:
            timer.cancel()

        def get_clock(self) -> _FakeClock:
            return _FakeClock()

        def get_logger(self) -> _FakeLogger:
            return _FakeLogger()

        def destroy_node(self) -> None:
            pass

    class _FakeActionClient:
        def __init__(self, node: object, action_type: object, name: str) -> None:
            self.node = node
            self.name = name

        def server_is_ready(self) -> bool:
            return True

    rclpy_mod = types.ModuleType("rclpy")
    rclpy_mod.init = lambda args=None: None  # type: ignore[attr-defined]
    rclpy_mod.ok = lambda: True  # type: ignore[attr-defined]
    rclpy_mod.shutdown = lambda: None  # type: ignore[attr-defined]
    rclpy_mod.spin_once = lambda node, timeout_sec=0.05: None  # type: ignore[attr-defined]

    rclpy_node_mod = types.ModuleType("rclpy.node")
    rclpy_node_mod.Node = _FakeNode  # type: ignore[attr-defined]

    rclpy_action_mod = types.ModuleType("rclpy.action")
    rclpy_action_mod.ActionClient = _FakeActionClient  # type: ignore[attr-defined]

    rclpy_client_mod = types.ModuleType("rclpy.action.client")
    rclpy_client_mod.ClientGoalHandle = object  # type: ignore[attr-defined]

    action_msgs_mod = types.ModuleType("action_msgs")
    action_msgs_msg_mod = types.ModuleType("action_msgs.msg")
    action_msgs_msg_mod.GoalStatus = SimpleNamespace(  # type: ignore[attr-defined]
        STATUS_SUCCEEDED=4, STATUS_CANCELED=5, STATUS_ABORTED=6
    )

    geometry_msgs_mod = types.ModuleType("geometry_msgs")
    geometry_msgs_msg_mod = types.ModuleType("geometry_msgs.msg")

    class _PoseStamped:
        def __init__(self) -> None:
            self.header = SimpleNamespace(frame_id="", stamp=None)
            self.pose = SimpleNamespace(
                position=SimpleNamespace(x=0.0, y=0.0, z=0.0),
                orientation=SimpleNamespace(x=0.0, y=0.0, z=0.0, w=1.0),
            )

    geometry_msgs_msg_mod.PoseStamped = _PoseStamped  # type: ignore[attr-defined]

    nav2_msgs_mod = types.ModuleType("nav2_msgs")
    nav2_msgs_action_mod = types.ModuleType("nav2_msgs.action")

    class _NavigateToPose:
        class Goal:
            def __init__(self) -> None:
                self.pose = None

    nav2_msgs_action_mod.NavigateToPose = _NavigateToPose  # type: ignore[attr-defined]

    lifecycle_msgs_mod = types.ModuleType("lifecycle_msgs")
    lifecycle_msgs_srv_mod = types.ModuleType("lifecycle_msgs.srv")

    class _GetState:
        class Request:
            pass

    lifecycle_msgs_srv_mod.GetState = _GetState  # type: ignore[attr-defined]

    std_msgs_mod = types.ModuleType("std_msgs")
    std_msgs_msg_mod = types.ModuleType("std_msgs.msg")

    class _String:
        def __init__(self, data: str = "") -> None:
            self.data = data

    std_msgs_msg_mod.String = _String  # type: ignore[attr-defined]

    for mod_name, mod_obj in (
        ("rclpy", rclpy_mod),
        ("rclpy.node", rclpy_node_mod),
        ("rclpy.action", rclpy_action_mod),
        ("rclpy.action.client", rclpy_client_mod),
        ("action_msgs", action_msgs_mod),
        ("action_msgs.msg", action_msgs_msg_mod),
        ("geometry_msgs", geometry_msgs_mod),
        ("geometry_msgs.msg", geometry_msgs_msg_mod),
        ("nav2_msgs", nav2_msgs_mod),
        ("nav2_msgs.action", nav2_msgs_action_mod),
        ("lifecycle_msgs", lifecycle_msgs_mod),
        ("lifecycle_msgs.srv", lifecycle_msgs_srv_mod),
        ("std_msgs", std_msgs_mod),
        ("std_msgs.msg", std_msgs_msg_mod),
    ):
        monkeypatch.setitem(sys.modules, mod_name, mod_obj)
    monkeypatch.setattr(sys.modules[__name__], "_FakeFuture", _FakeFuture, raising=False)


class TestOrchestratorNodeTimeoutFlow:
    """Node-level tests exercising ButlerOrchestratorNode._on_confirmation_timeout."""

    def test_node_scenario_6_table1_timeout_transitions_to_table2_table3_kitchen_home(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        has_real_rclpy = importlib.util.find_spec("rclpy") is not None
        if not has_real_rclpy:
            _install_rclpy_stubs(monkeypatch)
            monkeypatch.delitem(
                sys.modules, "french_door_butler.butler_orchestrator_node", raising=False
            )

        import rclpy
        from action_msgs.msg import GoalStatus
        from std_msgs.msg import String
        from french_door_butler.butler_orchestrator_node import ButlerOrchestratorNode

        class _ImmediateFuture:
            def __init__(self, result: object) -> None:
                self._result = result

            def result(self) -> object:
                return self._result

            def add_done_callback(self, cb) -> None:  # type: ignore[no-untyped-def]
                cb(self)

        sent_goals: list[tuple[float, float]] = []
        pending_result_callbacks: list[object] = []

        class _MockGoalHandle:
            accepted = True

            def get_result_async(self) -> object:
                class _DeferredResultFuture:
                    def add_done_callback(self, cb) -> None:  # type: ignore[no-untyped-def]
                        pending_result_callbacks.append(cb)

                return _DeferredResultFuture()

            def cancel_goal_async(self) -> object:
                return _ImmediateFuture(SimpleNamespace(goals_canceling=[]))

        class _MockNavClient:
            def server_is_ready(self) -> bool:
                return True

            def send_goal_async(self, goal_msg, feedback_callback=None) -> object:  # type: ignore[no-untyped-def]
                sent_goals.append(
                    (goal_msg.pose.pose.position.x, goal_msg.pose.pose.position.y)
                )
                return _ImmediateFuture(_MockGoalHandle())

        def complete_active_nav_goal() -> None:
            assert pending_result_callbacks, "Expected an active Nav2 result callback"
            cb = pending_result_callbacks.pop(0)
            cb(_ImmediateFuture(SimpleNamespace(status=GoalStatus.STATUS_SUCCEEDED)))

        if has_real_rclpy and not rclpy.ok():
            rclpy.init()

        node = ButlerOrchestratorNode()
        try:
            node._wait_for_nav2_active = False
            node._location_manager._table_timeout_sec = 0.05
            node._nav_client = _MockNavClient()  # type: ignore[assignment]

            emitted_events: list[dict[str, object]] = []
            monkeypatch.setattr(
                node._events_pub,
                "publish",
                lambda msg: emitted_events.append(json.loads(msg.data)),
            )

            # 1. Submit Scenario 6 batch order
            node._on_order_submit(
                String(
                    data=json.dumps(
                        {
                            "tables": ["table1", "table2", "table3"],
                            "order_id": "node_s6",
                            "require_confirmation": True,
                        }
                    )
                )
            )
            assert node._state == OrchestratorState.NAVIGATING_TO_KITCHEN

            # 2. Arrive at kitchen and confirm pickup
            complete_active_nav_goal()
            assert node._state == OrchestratorState.WAITING_KITCHEN_CONFIRMATION
            node._on_order_confirm(String(data='{"location": "kitchen"}'))
            assert node._state == OrchestratorState.NAVIGATING_TO_TABLE
            assert node._active_nav_context is not None
            assert node._active_nav_context.target_name == "table1"

            # 3. Arrive at table1 -> starts confirmation timer (0.05s)
            complete_active_nav_goal()
            assert node._state == OrchestratorState.WAITING_TABLE_CONFIRMATION
            assert node._active_confirmation_timer is not None

            # 4. Trigger/spin actual timer callback _on_confirmation_timeout for table1
            if has_real_rclpy:
                for _ in range(50):
                    rclpy.spin_once(node, timeout_sec=0.02)
                    if node._state == OrchestratorState.NAVIGATING_TO_TABLE:
                        break
            else:
                node._active_confirmation_timer.callback()

            # Must transition out of waiting_table_confirmation -> navigating to table2
            assert node._state == OrchestratorState.NAVIGATING_TO_TABLE
            assert node._active_nav_context is not None
            assert node._active_nav_context.target_name == "table2"
            assert any(
                ev["event_type"] == "TABLE_TIMEOUT" and ev["target"] == "table1"
                for ev in emitted_events
            )
            assert any(
                ev["event_type"] == "NAV_GOAL_SENT" and ev["target"] == "table2"
                for ev in emitted_events
            )

            # 5. Deliver table2 and table3
            complete_active_nav_goal()
            assert node._state == OrchestratorState.WAITING_TABLE_CONFIRMATION
            node._on_order_confirm(String(data='{"location": "table2"}'))
            assert node._active_nav_context is not None
            assert node._active_nav_context.target_name == "table3"

            complete_active_nav_goal()
            assert node._state == OrchestratorState.WAITING_TABLE_CONFIRMATION
            node._on_order_confirm(String(data='{"location": "table3"}'))

            # 6. Return to kitchen first (has_food=True), then home
            assert node._state == OrchestratorState.RETURNING_TO_KITCHEN
            complete_active_nav_goal()
            assert node._state == OrchestratorState.RETURNING_HOME
            complete_active_nav_goal()

            assert node._state == OrchestratorState.IDLE
            completed = [
                ev for ev in emitted_events if ev["event_type"] == "ORDER_COMPLETED"
            ]
            assert len(completed) == 1
            details = completed[0]["details"]
            assert details["status"] == "partially_completed"  # type: ignore[index]
            assert details["delivered_tables"] == ["table2", "table3"]  # type: ignore[index]
            assert details["timed_out_tables"] == ["table1"]  # type: ignore[index]
        finally:
            node.cancel_active_timer()
            node.destroy_node()
            if has_real_rclpy and rclpy.ok():
                rclpy.shutdown()


class TestOrchestratorNodeStage1Safety:
    """Stage 1 regression tests for external cancellation, stale callbacks, and dispatch safety."""

    @staticmethod
    def _create_node_harness(
        monkeypatch: pytest.MonkeyPatch, *, wait_for_nav2_active: bool = False
    ):  # type: ignore[no-untyped-def]
        has_real_rclpy = importlib.util.find_spec("rclpy") is not None
        if not has_real_rclpy:
            _install_rclpy_stubs(monkeypatch)
            monkeypatch.delitem(
                sys.modules, "french_door_butler.butler_orchestrator_node", raising=False
            )

        import rclpy
        from action_msgs.msg import GoalStatus
        from std_msgs.msg import String
        from french_door_butler.butler_orchestrator_node import ButlerOrchestratorNode

        class _ImmediateFuture:
            def __init__(self, result: object) -> None:
                self._result = result

            def result(self) -> object:
                return self._result

            def add_done_callback(self, cb) -> None:  # type: ignore[no-untyped-def]
                cb(self)

        sent_goals: list[tuple[float, float]] = []
        pending_result_callbacks: list[object] = []
        created_handles: list[object] = []
        send_exception_queue: list[Exception] = []

        class _MockGoalHandle:
            accepted = True

            def __init__(self, tag: int) -> None:
                self.tag = tag
                self.canceled = False

            def get_result_async(self) -> object:
                class _DeferredResultFuture:
                    def add_done_callback(self, cb) -> None:  # type: ignore[no-untyped-def]
                        pending_result_callbacks.append(cb)

                return _DeferredResultFuture()

            def cancel_goal_async(self) -> object:
                self.canceled = True
                return _ImmediateFuture(SimpleNamespace(goals_canceling=[]))

        class _MockNavClient:
            def server_is_ready(self) -> bool:
                return True

            def send_goal_async(self, goal_msg, feedback_callback=None) -> object:  # type: ignore[no-untyped-def]
                if send_exception_queue:
                    raise send_exception_queue.pop(0)
                sent_goals.append(
                    (goal_msg.pose.pose.position.x, goal_msg.pose.pose.position.y)
                )
                handle = _MockGoalHandle(len(sent_goals))
                created_handles.append(handle)
                return _ImmediateFuture(handle)

        if has_real_rclpy and not rclpy.ok():
            rclpy.init()

        node = ButlerOrchestratorNode()
        node._wait_for_nav2_active = wait_for_nav2_active
        node._nav_client = _MockNavClient()  # type: ignore[assignment]
        emitted_events: list[dict[str, object]] = []
        monkeypatch.setattr(
            node._events_pub,
            "publish",
            lambda msg: emitted_events.append(json.loads(msg.data)),
        )

        def cleanup() -> None:
            node.shutdown()
            node.destroy_node()
            if has_real_rclpy and rclpy.ok():
                rclpy.shutdown()

        def finish_latest_goal(status: int) -> None:
            assert pending_result_callbacks, "Expected pending result callback"
            cb = pending_result_callbacks.pop(0)
            cb(_ImmediateFuture(SimpleNamespace(status=status)))  # type: ignore[misc]

        return SimpleNamespace(
            node=node,
            rclpy=rclpy,
            GoalStatus=GoalStatus,
            String=String,
            ImmediateFuture=_ImmediateFuture,
            sent_goals=sent_goals,
            pending_result_callbacks=pending_result_callbacks,
            created_handles=created_handles,
            send_exception_queue=send_exception_queue,
            emitted_events=emitted_events,
            finish_latest_goal=finish_latest_goal,
            cleanup=cleanup,
        )

    def test_node_external_status_canceled_without_food_retries_and_recovers_to_idle(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = self._create_node_harness(monkeypatch)
        try:
            node = h.node
            node._location_manager._max_nav_retries = 1
            node._on_order_submit(
                h.String(
                    data=json.dumps(
                        {
                            "tables": ["table1"],
                            "order_id": "ext_cancel_no_food",
                            "require_confirmation": False,
                        }
                    )
                )
            )
            assert node._state == OrchestratorState.NAVIGATING_TO_KITCHEN
            assert node._queue_manager.current_order is not None
            assert node._queue_manager.current_order.has_food is False

            # First external cancel -> emits event and schedules retry 1/1
            h.finish_latest_goal(h.GoalStatus.STATUS_CANCELED)
            assert any(
                ev["event_type"] == "NAV_GOAL_EXTERNAL_CANCELED"
                for ev in h.emitted_events
            )
            assert any(
                ev["event_type"] == "NAV_GOAL_RETRYING"
                and ev["details"]["attempt"] == 1  # type: ignore[index]
                for ev in h.emitted_events
            )
            assert node._active_nav_context is not None
            assert node._active_nav_context.retries_used == 1
            assert node._active_nav_context.goal_dispatched is False

            # Dispatch retry 1 and fail again externally -> retries exhausted -> FAILED & IDLE
            node._execute_delayed_retry(node._goal_generation_id)
            assert len(h.sent_goals) == 2
            h.finish_latest_goal(h.GoalStatus.STATUS_CANCELED)

            assert node._state == OrchestratorState.IDLE
            assert node._active_nav_context is None
            assert node._queue_manager.current_order is None
            completed = node._queue_manager.completed_orders
            assert len(completed) == 1
            assert completed[0].order_id == "ext_cancel_no_food"
            assert completed[0].status == OrderStatus.FAILED
            assert completed[0].has_food is False
        finally:
            h.cleanup()

    def test_node_external_status_canceled_with_food_enters_error_preserving_food(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = self._create_node_harness(monkeypatch)
        try:
            node = h.node
            node._location_manager._max_nav_retries = 1
            node._on_order_submit(
                h.String(
                    data=json.dumps(
                        {
                            "tables": ["table1"],
                            "order_id": "ext_cancel_with_food",
                            "require_confirmation": False,
                        }
                    )
                )
            )
            # Pick up food at kitchen (auto-confirmed because require_confirmation=False)
            h.finish_latest_goal(h.GoalStatus.STATUS_SUCCEEDED)
            assert node._state == OrchestratorState.NAVIGATING_TO_TABLE
            assert node._queue_manager.current_order is not None
            assert node._queue_manager.current_order.has_food is True

            # External cancel en route to table1 -> retry once -> external cancel again
            h.finish_latest_goal(h.GoalStatus.STATUS_CANCELED)
            assert node._active_nav_context is not None
            assert node._active_nav_context.retries_used == 1
            node._execute_delayed_retry(node._goal_generation_id)
            h.finish_latest_goal(h.GoalStatus.STATUS_CANCELED)

            assert node._state == OrchestratorState.ERROR
            assert node._active_nav_context is None
            order = node._queue_manager.current_order
            assert order is not None
            assert order.order_id == "ext_cancel_with_food"
            assert order.status == OrderStatus.FAILED
            assert order.has_food is True
        finally:
            h.cleanup()

    def test_node_stale_or_duplicate_result_does_not_clear_newer_goal_handle_or_context(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = self._create_node_harness(monkeypatch)
        try:
            node = h.node
            node._location_manager._max_nav_retries = 1
            node._on_order_submit(
                h.String(
                    data=json.dumps(
                        {
                            "tables": ["table1"],
                            "order_id": "stale_cb_order",
                            "require_confirmation": False,
                        }
                    )
                )
            )
            assert node._state == OrchestratorState.NAVIGATING_TO_KITCHEN
            old_ctx = node._active_nav_context
            old_handle = node._active_goal_handle
            old_cb = h.pending_result_callbacks.pop(0)
            assert old_ctx is not None and old_handle is not None

            # Cancel whole order -> preempts kitchen goal and dispatches RETURNING_HOME goal
            node._on_order_cancel(
                h.String(data='{"scope": "ORDER", "reason": "preempt_for_test"}')
            )
            assert node._state == OrchestratorState.RETURNING_HOME
            newer_ctx = node._active_nav_context
            newer_handle = node._active_goal_handle
            assert newer_ctx is not None and newer_ctx is not old_ctx
            assert newer_handle is not None and newer_handle is not old_handle

            # Stale callbacks with captured old goal_ctx must NOT clear newer handle/context
            old_cb(h.ImmediateFuture(SimpleNamespace(status=h.GoalStatus.STATUS_CANCELED)))  # type: ignore[misc]
            old_cb(h.ImmediateFuture(SimpleNamespace(status=h.GoalStatus.STATUS_SUCCEEDED)))  # type: ignore[misc]
            assert node._active_goal_handle is newer_handle
            assert node._active_nav_context is newer_ctx
            assert node._state == OrchestratorState.RETURNING_HOME
            assert not any(
                ev["event_type"] == "NAV_GOAL_EXTERNAL_CANCELED"
                for ev in h.emitted_events
            )

            # Duplicate failure-handler invocation on an already-handled context never double-retries
            active_cb = h.pending_result_callbacks.pop(0)
            active_cb(h.ImmediateFuture(SimpleNamespace(status=h.GoalStatus.STATUS_CANCELED)))  # type: ignore[misc]
            assert newer_ctx.failure_handled is True
            retry_ctx = node._active_nav_context
            assert retry_ctx is not None and retry_ctx.retries_used == 1
            node._handle_navigation_failure(newer_ctx, reason="duplicate_call")
            assert node._active_nav_context is retry_ctx
            assert node._active_nav_context.retries_used == 1
            assert sum(1 for ev in h.emitted_events if ev["event_type"] == "NAV_GOAL_RETRYING") == 1
        finally:
            h.cleanup()

    def test_node_sync_send_goal_exception_routes_once_to_failure_handler(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = self._create_node_harness(monkeypatch)
        try:
            node = h.node
            node._location_manager._max_nav_retries = 1
            h.send_exception_queue.append(RuntimeError("action bridge unavailable"))

            node._on_order_submit(
                h.String(
                    data=json.dumps(
                        {
                            "tables": ["table1"],
                            "order_id": "sync_exc_order",
                            "require_confirmation": False,
                        }
                    )
                )
            )
            # First attempt threw synchronously -> routed once to retry_ctx (gen bumped)
            retry_events = [
                ev for ev in h.emitted_events if ev["event_type"] == "NAV_GOAL_RETRYING"
            ]
            assert len(retry_events) == 1
            assert retry_events[0]["details"]["attempt"] == 1  # type: ignore[index]
            assert "send_goal_error: action bridge unavailable" in retry_events[0]["details"]["reason"]  # type: ignore[index,operator]

            retry_ctx = node._active_nav_context
            assert retry_ctx is not None
            assert retry_ctx.retries_used == 1
            assert retry_ctx.goal_dispatched is False
            assert retry_ctx.failure_handled is False

            # Now succeed on retry -> completes home -> IDLE cleanly
            node._execute_delayed_retry(node._goal_generation_id)
            assert retry_ctx.goal_dispatched is True
            # Calling _send_nav_goal again for same dispatched attempt is a no-op
            goal_count_before = len(h.sent_goals)
            node._send_nav_goal(retry_ctx)
            assert len(h.sent_goals) == goal_count_before

            h.finish_latest_goal(h.GoalStatus.STATUS_SUCCEEDED)  # kitchen
            h.finish_latest_goal(h.GoalStatus.STATUS_SUCCEEDED)  # table1
            h.finish_latest_goal(h.GoalStatus.STATUS_SUCCEEDED)  # home
            assert node._state == OrchestratorState.IDLE
        finally:
            h.cleanup()


class TestFoodRecoveryStateMachine:
    """Stage 2 regression tests for food-aware recovery semantics."""

    def test_parse_recover_payload_valid_and_invalid(self) -> None:
        cmd1 = parse_recover_payload('{"action": "return_kitchen", "reason": "nav_blocked"}')
        assert cmd1.action == "return_kitchen"
        assert cmd1.reason == "nav_blocked"

        cmd2 = parse_recover_payload('{"mode": "food_cleared"}')
        assert cmd2.action == "food_cleared"
        assert cmd2.reason == "operator_recovery"

        cmd3 = parse_recover_payload("RESET")
        assert cmd3.action == "reset"

        for bad in ("", "   ", "{}", "[]", "{bad", "unknown_mode", '{"action": "fly"}'):
            with pytest.raises(ValueError):
                parse_recover_payload(bad)

    def test_state_machine_full_error_return_kitchen_home_archive_and_next_queued_order(
        self,
    ) -> None:
        sm = ButlerStateMachine(require_confirmation=True)

        # Submit batch order ["table1", "table2"], confirm kitchen -> has_food=True
        res = sm.submit_order(["table1", "table2"], order_id="ord_rec_1")
        sm.on_nav_succeeded(res.next_navigation.generation_id)  # kitchen arrival
        res = sm.confirm(location="kitchen")
        assert sm.queue_manager.current_order is not None
        assert sm.queue_manager.current_order.has_food is True

        # Deliver table1 cleanly, then fail navigating to table2
        sm.on_nav_succeeded(res.next_navigation.generation_id)  # arrive table1
        res = sm.confirm(location="table1")
        assert res.next_navigation is not None
        assert res.next_navigation.target_name == "table2"

        err_res = sm.on_nav_failed(
            res.next_navigation.generation_id, reason="path_blocked"
        )
        assert sm.state == OrchestratorState.ERROR
        assert sm.error_reason == "path_blocked"
        assert any(ev.event_type == "ERROR_FOOD_ON_BOARD" for ev in err_res.events)
        failed_order = sm.queue_manager.current_order
        assert failed_order is not None
        assert failed_order.order_id == "ord_rec_1"
        assert failed_order.status == OrderStatus.PARTIALLY_COMPLETED
        assert failed_order.has_food is True

        # Queue a second order while in ERROR -> stays blocked
        sm.submit_order(["table3"], order_id="ord_rec_2", require_confirmation=False)
        assert len(sm.queue_manager.pending_orders) == 1
        assert sm.state == OrchestratorState.ERROR

        # Recover via return_kitchen -> keeps has_food=True en route
        rec_res = sm.recover("return_kitchen", reason="manual_kitchen_return")
        assert rec_res.accepted is True
        assert sm.state == OrchestratorState.RETURNING_TO_KITCHEN
        assert sm.error_reason == ""
        assert failed_order.has_food is True
        assert sm.queue_manager.get_stats().kitchen_returns == 0

        # Kitchen arrival clears food, increments kitchen_returns once, routes RETURNING_HOME
        home_nav = sm.on_nav_succeeded(rec_res.next_navigation.generation_id)
        assert sm.state == OrchestratorState.RETURNING_HOME
        assert failed_order.has_food is False
        assert failed_order.kitchen_return_completed is True
        assert failed_order.food_recovery_disposition == "returned_to_kitchen"
        assert sm.queue_manager.get_stats().kitchen_returns == 1
        assert sm.queue_manager.get_stats().manually_cleared_orders == 0

        # Home arrival archives ord_rec_1 (preserving PARTIALLY_COMPLETED) & starts ord_rec_2
        next_res = sm.on_nav_succeeded(home_nav.next_navigation.generation_id)
        assert sm.queue_manager.get_stats().home_returns == 1
        archived = sm.queue_manager.completed_orders
        assert len(archived) == 1
        assert archived[0].order_id == "ord_rec_1"
        assert archived[0].status == OrderStatus.PARTIALLY_COMPLETED
        assert archived[0].food_recovery_disposition == "returned_to_kitchen"
        assert sm.state == OrchestratorState.NAVIGATING_TO_KITCHEN
        assert sm.queue_manager.current_order is not None
        assert sm.queue_manager.current_order.order_id == "ord_rec_2"
        assert next_res.next_navigation is not None
        assert next_res.next_navigation.target_name == "kitchen"

    def test_state_machine_return_kitchen_failure_stays_in_error_with_food(
        self,
    ) -> None:
        sm = ButlerStateMachine(require_confirmation=False)
        res = sm.submit_order(["table1"], order_id="ord_rk_fail")
        res = sm.on_nav_succeeded(res.next_navigation.generation_id)  # kitchen -> table1
        sm.on_nav_failed(res.next_navigation.generation_id, reason="obstacle_1")
        assert sm.state == OrchestratorState.ERROR
        order = sm.queue_manager.current_order
        assert order is not None
        assert order.status == OrderStatus.FAILED
        assert order.has_food is True

        rec_res = sm.recover("return_kitchen")
        assert sm.state == OrchestratorState.RETURNING_TO_KITCHEN
        assert rec_res.next_navigation is not None

        # Failing during RETURNING_TO_KITCHEN must re-enter ERROR preserving food and FAILED status
        sm.on_nav_failed(rec_res.next_navigation.generation_id, reason="kitchen_blocked")
        assert sm.state == OrchestratorState.ERROR
        assert sm.error_reason == "kitchen_blocked"
        assert sm.queue_manager.current_order is order
        assert order.status == OrderStatus.FAILED
        assert order.has_food is True
        assert sm.queue_manager.get_stats().kitchen_returns == 0

    def test_state_machine_error_recovery_food_cleared_idempotent_and_reset_rejected_with_food(
        self,
    ) -> None:
        sm = ButlerStateMachine(require_confirmation=False)
        res = sm.submit_order(["table1"], order_id="ord_fc_1")
        res = sm.on_nav_succeeded(res.next_navigation.generation_id)  # kitchen -> table1
        sm.on_nav_failed(res.next_navigation.generation_id, reason="aborted")
        assert sm.state == OrchestratorState.ERROR
        order = sm.queue_manager.current_order
        assert order is not None and order.has_food is True

        # Reset must be rejected while food is on board
        rej = sm.recover("reset")
        assert rej.accepted is False
        assert any(ev.event_type == "RECOVER_REJECTED" for ev in rej.events)
        assert sm.state == OrchestratorState.ERROR
        assert order.has_food is True

        # Calling mark_food_manually_cleared twice on the same order only increments once
        sm.queue_manager.mark_food_manually_cleared(order.order_id)
        sm.queue_manager.mark_food_manually_cleared(order.order_id)
        assert sm.queue_manager.get_stats().manually_cleared_orders == 1
        assert sm.queue_manager.get_stats().kitchen_returns == 0
        assert order.stops[0].food_manually_cleared is True
        assert order.stops[0].food_returned_to_kitchen is False
        assert order.food_recovery_disposition == "manually_cleared"
        assert order.has_food is False

        # Now reset is allowed because food was already cleared (advances to IDLE)
        ok = sm.recover("reset")
        assert ok.accepted is True
        assert sm.state == OrchestratorState.IDLE
        assert sm.error_reason == ""
        assert sm.queue_manager.get_order_summary("ord_fc_1").food_recovery_disposition == "manually_cleared"

    def test_state_machine_queued_orders_blocked_in_error_until_reconciled(
        self,
    ) -> None:
        sm = ButlerStateMachine(require_confirmation=False)
        res = sm.submit_order(["table1"], order_id="ord_blk_1")
        res = sm.on_nav_succeeded(res.next_navigation.generation_id)  # kitchen -> table1
        sm.on_nav_failed(res.next_navigation.generation_id, reason="stuck")
        assert sm.state == OrchestratorState.ERROR

        q_res = sm.submit_order(["table2"], order_id="ord_blk_2")
        assert q_res.accepted is True
        assert q_res.next_navigation is None
        assert sm.state == OrchestratorState.ERROR
        assert len(sm.queue_manager.pending_orders) == 1

        # Rejected reset keeps pending order blocked in queue
        rej = sm.recover("reset")
        assert rej.accepted is False
        assert sm.state == OrchestratorState.ERROR
        assert len(sm.queue_manager.pending_orders) == 1

        # Operator clears food -> ord_blk_1 archived & ord_blk_2 immediately dispatched
        rec = sm.recover("food_cleared", reason="unloaded_by_staff")
        assert rec.accepted is True
        assert any(ev.event_type == "RECOVER_FOOD_CLEARED" for ev in rec.events)
        assert sm.state == OrchestratorState.NAVIGATING_TO_KITCHEN
        assert sm.queue_manager.current_order is not None
        assert sm.queue_manager.current_order.order_id == "ord_blk_2"
        assert len(sm.queue_manager.pending_orders) == 0
        assert sm.queue_manager.get_stats().manually_cleared_orders == 1
        assert sm.queue_manager.get_stats().kitchen_returns == 0

    def test_node_recover_topic_updates_state_and_status_fields(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = TestOrchestratorNodeStage1Safety._create_node_harness(monkeypatch)
        try:
            node = h.node
            node._location_manager._max_nav_retries = 0
            published_statuses: list[dict[str, object]] = []
            monkeypatch.setattr(
                node._status_pub,
                "publish",
                lambda msg: published_statuses.append(json.loads(msg.data)),
            )

            node._on_order_submit(
                h.String(
                    data=json.dumps(
                        {
                            "tables": ["table1"],
                            "order_id": "node_recover_1",
                            "require_confirmation": False,
                        }
                    )
                )
            )
            h.finish_latest_goal(h.GoalStatus.STATUS_SUCCEEDED)  # kitchen -> table1
            h.finish_latest_goal(h.GoalStatus.STATUS_CANCELED)  # fail with food
            assert node._state == OrchestratorState.ERROR

            err_status = published_statuses[-1]
            assert err_status["error_reason"] == "nav2_external_canceled"
            assert err_status["food_recovery_disposition"] is None
            assert err_status["has_food"] is True

            # Invalid recover payload & reset rejected with food on board
            node._on_order_recover(h.String(data="invalid_cmd"))
            node._on_order_recover(h.String(data='{"action": "reset"}'))
            assert node._state == OrchestratorState.ERROR

            # Clear food via /butler/orders/recover -> IDLE with additive status fields
            node._on_order_recover(h.String(data='{"action": "food_cleared", "reason": "unloaded"}'))
            assert node._state == OrchestratorState.IDLE
            rec_status = published_statuses[-1]
            assert rec_status["error_reason"] == ""
            assert rec_status["last_completed_order"]["food_recovery_disposition"] == "manually_cleared"  # type: ignore[index]
            assert rec_status["stats"]["manually_cleared_orders"] == 1  # type: ignore[index]
            assert rec_status["stats"]["kitchen_returns"] == 0  # type: ignore[index]
        finally:
            h.cleanup()


class TestNav2LifecycleReadiness:
    """Stage 3 regression tests for async /bt_navigator/get_state lifecycle readiness."""

    def test_node_nav2_lifecycle_readiness_waits_and_dispatches_when_active(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = TestOrchestratorNodeStage1Safety._create_node_harness(
            monkeypatch, wait_for_nav2_active=True
        )
        try:
            node = h.node
            assert node._wait_for_nav2_active is True
            node._location_manager._max_nav_retries = 1

            state_flag = {"service_ready": False, "state_id": 2}
            probe_requests = 0

            class _MockBtStateClient:
                def service_is_ready(self) -> bool:
                    return bool(state_flag["service_ready"])

                def call_async(self, req: object) -> object:
                    nonlocal probe_requests
                    probe_requests += 1
                    return h.ImmediateFuture(
                        SimpleNamespace(
                            current_state=SimpleNamespace(id=state_flag["state_id"])
                        )
                    )

            node._bt_state_client = _MockBtStateClient()  # type: ignore[assignment]

            # 1. Service not ready -> waits without dispatching
            node._on_order_submit(
                h.String(
                    data=json.dumps(
                        {
                            "tables": ["table1"],
                            "order_id": "ready_wait_1",
                            "require_confirmation": False,
                        }
                    )
                )
            )
            assert node._state == OrchestratorState.NAVIGATING_TO_KITCHEN
            assert len(h.sent_goals) == 0
            assert node._pending_nav_retry_timer is not None
            assert any(ev["event_type"] == "NAV2_NOT_READY" for ev in h.emitted_events)

            # 2. Service becomes ready returning INACTIVE (2) -> still waits
            state_flag["service_ready"] = True
            state_flag["state_id"] = 2
            node._retry_send_if_ready(node._goal_generation_id)
            assert probe_requests == 1
            assert node._nav2_active is False
            assert len(h.sent_goals) == 0

            # 3. bt_navigator transitions to ACTIVE (3) -> probe dispatches Goal 1
            state_flag["state_id"] = 3
            node._retry_send_if_ready(node._goal_generation_id)
            assert probe_requests == 2
            assert node._nav2_active is True
            assert len(h.sent_goals) == 1
            assert any(ev["event_type"] == "NAV_GOAL_SENT" for ev in h.emitted_events)

            # 4. External cancel resets _nav2_active so cached ACTIVE is not permanently trusted
            h.finish_latest_goal(h.GoalStatus.STATUS_CANCELED)
            assert node._nav2_active is False
        finally:
            h.cleanup()

    def test_node_nav2_readiness_timeout_triggers_clean_failure(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = TestOrchestratorNodeStage1Safety._create_node_harness(
            monkeypatch, wait_for_nav2_active=True
        )
        try:
            import french_door_butler.butler_orchestrator_node as bon_mod

            clock = {"now": 100.0}
            monkeypatch.setattr(bon_mod.time, "monotonic", lambda: clock["now"])

            node = h.node
            node._nav2_readiness_timeout_sec = 0.2
            node._location_manager._max_nav_retries = 0
            node._bt_state_client = SimpleNamespace(  # type: ignore[assignment]
                service_is_ready=lambda: True,
                call_async=lambda req: h.ImmediateFuture(
                    SimpleNamespace(current_state=SimpleNamespace(id=2))
                ),
            )

            # Submit Order 1 & queued Order 2 while bt_navigator stays INACTIVE
            node._on_order_submit(
                h.String(
                    data=json.dumps(
                        {
                            "tables": ["table1"],
                            "order_id": "ready_timeout_1",
                            "require_confirmation": False,
                        }
                    )
                )
            )
            node._on_order_submit(
                h.String(
                    data=json.dumps(
                        {
                            "tables": ["table2"],
                            "order_id": "ready_timeout_2",
                            "require_confirmation": False,
                        }
                    )
                )
            )
            assert sum(1 for ev in h.emitted_events if ev["event_type"] == "NAV2_NOT_READY") == 1

            # Within 5s throttle window and before 0.2s timeout -> does not spam events
            clock["now"] = 100.1
            node._retry_send_if_ready(node._goal_generation_id)
            assert sum(1 for ev in h.emitted_events if ev["event_type"] == "NAV2_NOT_READY") == 1
            assert len(h.sent_goals) == 0

            # Exceed readiness timeout -> Order 1 fails cleanly & queued Order 2 promotes
            clock["now"] = 100.25
            node._retry_send_if_ready(node._goal_generation_id)
            assert any(
                ev["event_type"] == "NAV_GOAL_FAILED"
                and ev["order_id"] == "ready_timeout_1"
                and ev["details"]["reason"] == "nav2_not_active_timeout"  # type: ignore[index]
                for ev in h.emitted_events
            )
            assert len(node._queue_manager.completed_orders) == 1
            assert node._queue_manager.completed_orders[0].status == OrderStatus.FAILED
            assert node._queue_manager.current_order is not None
            assert node._queue_manager.current_order.order_id == "ready_timeout_2"
            assert node._state == OrchestratorState.NAVIGATING_TO_KITCHEN
        finally:
            h.cleanup()

    def test_node_multiple_active_lifecycle_probes_and_timers_dispatch_once(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = TestOrchestratorNodeStage1Safety._create_node_harness(
            monkeypatch, wait_for_nav2_active=True
        )
        try:
            node = h.node
            probe_callbacks: list[object] = []

            class _DeferredProbeFuture:
                def add_done_callback(self, cb) -> None:  # type: ignore[no-untyped-def]
                    probe_callbacks.append(cb)

            node._bt_state_client = SimpleNamespace(  # type: ignore[assignment]
                service_is_ready=lambda: True,
                call_async=lambda req: _DeferredProbeFuture(),
            )

            node._on_order_submit(
                h.String(
                    data=json.dumps(
                        {
                            "tables": ["table1"],
                            "order_id": "dispatch_once_1",
                            "require_confirmation": False,
                        }
                    )
                )
            )
            assert len(probe_callbacks) == 1
            assert node._bt_state_probe_in_flight is True

            # Extra timer tick while probe is still in flight does not start a 2nd probe or send goal
            node._retry_send_if_ready(node._goal_generation_id)
            assert len(probe_callbacks) == 1
            assert len(h.sent_goals) == 0

            # Deliver ACTIVE (3) to probe callback -> sends Goal 1 once
            active_future = h.ImmediateFuture(
                SimpleNamespace(current_state=SimpleNamespace(id=3))
            )
            probe_cb = probe_callbacks.pop(0)
            probe_cb(active_future)  # type: ignore[misc]
            assert len(h.sent_goals) == 1
            assert node._active_nav_context is not None
            assert node._active_nav_context.goal_dispatched is True

            # Duplicate ACTIVE responses and timer ticks for same attempt must NOT double-dispatch
            gid = node._goal_generation_id
            node._on_bt_state_response(active_future, gid)
            node._retry_send_if_ready(gid)
            node._send_nav_goal(node._active_nav_context)
            assert len(h.sent_goals) == 1
        finally:
            h.cleanup()


class TestStage5RegressionSuite:
    """Stage 5 final regression suite covering abort, rejection, retries, races, FIFO, shutdown, and validation."""

    def test_node_status_aborted_resets_nav2_active_and_retries_within_limit(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = TestOrchestratorNodeStage1Safety._create_node_harness(
            monkeypatch, wait_for_nav2_active=True
        )
        try:
            node = h.node
            node._location_manager._max_nav_retries = 1
            node._bt_state_client = SimpleNamespace(  # type: ignore[assignment]
                service_is_ready=lambda: True,
                call_async=lambda req: h.ImmediateFuture(
                    SimpleNamespace(current_state=SimpleNamespace(id=3))
                ),
            )
            node._nav2_active = True

            node._on_order_submit(
                h.String(
                    data=json.dumps(
                        {
                            "tables": ["table1"],
                            "order_id": "abort_retry_1",
                            "require_confirmation": False,
                        }
                    )
                )
            )
            assert len(h.sent_goals) == 1

            # Abort kitchen goal -> _nav2_active reset to False and retry scheduled
            h.finish_latest_goal(h.GoalStatus.STATUS_ABORTED)
            assert node._nav2_active is False
            assert any(
                ev["event_type"] == "NAV_GOAL_RETRYING"
                and ev["details"]["attempt"] == 1  # type: ignore[index]
                and ev["details"]["reason"] == f"nav2_status_{h.GoalStatus.STATUS_ABORTED}"  # type: ignore[index]
                for ev in h.emitted_events
            )

            # Retry re-probes ACTIVE (3), dispatches Goal 2, and succeeds through home -> IDLE
            node._execute_delayed_retry(node._goal_generation_id)
            assert node._nav2_active is True
            assert len(h.sent_goals) == 2

            h.finish_latest_goal(h.GoalStatus.STATUS_SUCCEEDED)  # kitchen
            h.finish_latest_goal(h.GoalStatus.STATUS_SUCCEEDED)  # table1
            h.finish_latest_goal(h.GoalStatus.STATUS_SUCCEEDED)  # home
            assert node._state == OrchestratorState.IDLE
            assert len(node._queue_manager.completed_orders) == 1
            assert node._queue_manager.completed_orders[0].status == OrderStatus.COMPLETED
        finally:
            h.cleanup()

    def test_node_goal_rejected_triggers_retry_and_resets_nav2_active(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = TestOrchestratorNodeStage1Safety._create_node_harness(
            monkeypatch, wait_for_nav2_active=False
        )
        try:
            node = h.node
            node._location_manager._max_nav_retries = 1
            node._nav2_active = True

            orig_send = node._nav_client.send_goal_async
            reject_first = {"pending": True}

            def _send_with_first_rejection(goal_msg, feedback_callback=None):  # type: ignore[no-untyped-def]
                if reject_first["pending"]:
                    reject_first["pending"] = False
                    return h.ImmediateFuture(SimpleNamespace(accepted=False))
                return orig_send(goal_msg, feedback_callback=feedback_callback)

            monkeypatch.setattr(
                node._nav_client, "send_goal_async", _send_with_first_rejection
            )

            node._on_order_submit(
                h.String(
                    data=json.dumps(
                        {
                            "tables": ["table1"],
                            "order_id": "reject_retry_1",
                            "require_confirmation": False,
                        }
                    )
                )
            )
            assert node._nav2_active is False
            assert any(ev["event_type"] == "NAV_GOAL_REJECTED" for ev in h.emitted_events)
            assert any(
                ev["event_type"] == "NAV_GOAL_RETRYING"
                and ev["details"]["reason"] == "goal_rejected"  # type: ignore[index]
                for ev in h.emitted_events
            )
            assert node._active_nav_context is not None
            assert node._active_nav_context.retries_used == 1

            # Retry is accepted and finishes full delivery
            node._execute_delayed_retry(node._goal_generation_id)
            assert len(h.sent_goals) == 1
            h.finish_latest_goal(h.GoalStatus.STATUS_SUCCEEDED)  # kitchen
            h.finish_latest_goal(h.GoalStatus.STATUS_SUCCEEDED)  # table1
            h.finish_latest_goal(h.GoalStatus.STATUS_SUCCEEDED)  # home
            assert node._state == OrchestratorState.IDLE
        finally:
            h.cleanup()

    def test_node_retry_exhaustion_triggers_terminal_nav_failure(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = TestOrchestratorNodeStage1Safety._create_node_harness(monkeypatch)
        try:
            node = h.node
            node._location_manager._max_nav_retries = 1

            # Case A: 0 stops delivered (fails en route to kitchen, has_food=False) -> FAILED + IDLE
            node._on_order_submit(
                h.String(
                    data=json.dumps(
                        {
                            "tables": ["table1"],
                            "order_id": "exhaust_no_food",
                            "require_confirmation": False,
                        }
                    )
                )
            )
            h.finish_latest_goal(h.GoalStatus.STATUS_ABORTED)
            node._execute_delayed_retry(node._goal_generation_id)
            h.finish_latest_goal(h.GoalStatus.STATUS_ABORTED)

            assert node._state == OrchestratorState.IDLE
            assert len(node._queue_manager.completed_orders) == 1
            assert node._queue_manager.completed_orders[0].status == OrderStatus.FAILED
            assert node._queue_manager.completed_orders[0].has_food is False

            # Case B: table1 delivered, table2 fails retries (has_food=True) -> PARTIALLY_COMPLETED + ERROR
            node._on_order_submit(
                h.String(
                    data=json.dumps(
                        {
                            "tables": ["table1", "table2"],
                            "order_id": "exhaust_partial_food",
                            "require_confirmation": False,
                        }
                    )
                )
            )
            h.finish_latest_goal(h.GoalStatus.STATUS_SUCCEEDED)  # kitchen -> table1
            h.finish_latest_goal(h.GoalStatus.STATUS_SUCCEEDED)  # table1 -> table2
            h.finish_latest_goal(h.GoalStatus.STATUS_ABORTED)  # table2 attempt 0 fails
            node._execute_delayed_retry(node._goal_generation_id)
            h.finish_latest_goal(h.GoalStatus.STATUS_ABORTED)  # table2 retry 1 fails

            assert node._state == OrchestratorState.ERROR
            order = node._queue_manager.current_order
            assert order is not None
            assert order.order_id == "exhaust_partial_food"
            assert order.status == OrderStatus.PARTIALLY_COMPLETED
            assert order.has_food is True
            assert any(
                ev["event_type"] == "NAV_GOAL_FAILED"
                and ev["order_id"] == "exhaust_partial_food"
                for ev in h.emitted_events
            )
            assert any(
                ev["event_type"] == "ERROR_FOOD_ON_BOARD"
                and ev["order_id"] == "exhaust_partial_food"
                for ev in h.emitted_events
            )
        finally:
            h.cleanup()

    def test_node_late_goal_acceptance_after_cancel_cancels_stale_handle(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = TestOrchestratorNodeStage1Safety._create_node_harness(monkeypatch)
        try:
            node = h.node
            deferred_response_cbs: list[object] = []
            orig_send = node._nav_client.send_goal_async

            def _send_defer_first(goal_msg, feedback_callback=None):  # type: ignore[no-untyped-def]
                if len(h.sent_goals) == 0 and not deferred_response_cbs:
                    h.sent_goals.append(
                        (goal_msg.pose.pose.position.x, goal_msg.pose.pose.position.y)
                    )

                    class _DeferredGoalFuture:
                        def add_done_callback(self, cb) -> None:  # type: ignore[no-untyped-def]
                            deferred_response_cbs.append(cb)

                    return _DeferredGoalFuture()
                return orig_send(goal_msg, feedback_callback=feedback_callback)

            monkeypatch.setattr(
                node._nav_client, "send_goal_async", _send_defer_first
            )

            node._on_order_submit(
                h.String(
                    data=json.dumps(
                        {
                            "tables": ["table1"],
                            "order_id": "late_accept_1",
                            "require_confirmation": False,
                        }
                    )
                )
            )
            assert len(deferred_response_cbs) == 1
            stale_gen = node._goal_generation_id

            # Cancel whole order BEFORE first send_goal_async resolves -> dispatches RETURNING_HOME
            node._on_order_cancel(
                h.String(data='{"scope": "ORDER", "reason": "cancel_before_accept"}')
            )
            assert node._state == OrchestratorState.RETURNING_HOME
            assert node._goal_generation_id > stale_gen
            newer_handle = node._active_goal_handle
            newer_ctx = node._active_nav_context
            assert newer_handle is not None and newer_ctx is not None

            # Now first send_goal_async resolves late with accepted=True handle
            stale_handle = SimpleNamespace(
                accepted=True,
                canceled=False,
                cancel_goal_async=lambda: (
                    setattr(stale_handle, "canceled", True)
                    or h.ImmediateFuture(SimpleNamespace(goals_canceling=[]))
                ),
            )
            cb = deferred_response_cbs.pop(0)
            cb(h.ImmediateFuture(stale_handle))  # type: ignore[misc]

            assert stale_handle.canceled is True
            assert node._active_goal_handle is newer_handle
            assert node._active_nav_context is newer_ctx
            assert any(
                ev["event_type"] == "STALE_GOAL_CANCELLED"
                and ev["details"]["stale_generation_id"] == stale_gen  # type: ignore[index]
                for ev in h.emitted_events
            )
        finally:
            h.cleanup()

    def test_node_multiple_orders_fifo_queue_and_progression(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = TestOrchestratorNodeStage1Safety._create_node_harness(monkeypatch)
        try:
            node = h.node

            node._on_order_submit(
                h.String(
                    data=json.dumps(
                        {
                            "tables": ["table1"],
                            "order_id": "fifo_1",
                            "require_confirmation": False,
                        }
                    )
                )
            )
            assert node._state == OrchestratorState.NAVIGATING_TO_KITCHEN
            assert len(h.sent_goals) == 1

            # Submit second order while first is active -> queued FIFO, active order undisturbed
            node._on_order_submit(
                h.String(
                    data=json.dumps(
                        {
                            "tables": ["table2"],
                            "order_id": "fifo_2",
                            "require_confirmation": False,
                        }
                    )
                )
            )
            assert node._queue_manager.current_order is not None
            assert node._queue_manager.current_order.order_id == "fifo_1"
            assert len(node._queue_manager.pending_orders) == 1
            assert len(h.sent_goals) == 1
            assert any(
                ev["event_type"] == "ORDER_SUBMITTED"
                and ev["order_id"] == "fifo_2"
                and ev["details"]["queued"] is True  # type: ignore[index]
                for ev in h.emitted_events
            )

            # Finish fifo_1 -> immediately starts fifo_2 toward kitchen
            h.finish_latest_goal(h.GoalStatus.STATUS_SUCCEEDED)  # fifo_1 kitchen
            h.finish_latest_goal(h.GoalStatus.STATUS_SUCCEEDED)  # fifo_1 table1
            h.finish_latest_goal(h.GoalStatus.STATUS_SUCCEEDED)  # fifo_1 home

            assert node._state == OrchestratorState.NAVIGATING_TO_KITCHEN
            assert node._queue_manager.current_order is not None
            assert node._queue_manager.current_order.order_id == "fifo_2"
            assert len(node._queue_manager.pending_orders) == 0

            # Finish fifo_2 -> IDLE with both orders archived in FIFO order
            h.finish_latest_goal(h.GoalStatus.STATUS_SUCCEEDED)  # fifo_2 kitchen
            h.finish_latest_goal(h.GoalStatus.STATUS_SUCCEEDED)  # fifo_2 table2
            h.finish_latest_goal(h.GoalStatus.STATUS_SUCCEEDED)  # fifo_2 home

            assert node._state == OrchestratorState.IDLE
            archived = node._queue_manager.completed_orders
            assert [o.order_id for o in archived] == ["fifo_1", "fifo_2"]
            assert all(o.status == OrderStatus.COMPLETED for o in archived)
        finally:
            h.cleanup()

    def test_node_shutdown_cancels_all_timers_and_requests_async_goal_cancel(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = TestOrchestratorNodeStage1Safety._create_node_harness(monkeypatch)
        try:
            node = h.node
            destroyed_timers: list[object] = []
            orig_destroy_timer = node.destroy_timer

            def _track_destroy_timer(timer: object) -> bool:
                destroyed_timers.append(timer)
                return bool(orig_destroy_timer(timer))  # type: ignore[arg-type]

            monkeypatch.setattr(node, "destroy_timer", _track_destroy_timer)

            node._on_order_submit(
                h.String(
                    data=json.dumps(
                        {
                            "tables": ["table1"],
                            "order_id": "shutdown_test_1",
                            "require_confirmation": True,
                        }
                    )
                )
            )
            active_handle = node._active_goal_handle
            assert active_handle is not None
            assert node._status_timer is not None

            # Populate all owned timer slots simultaneously to verify complete cleanup
            status_timer = node._status_timer
            conf_timer = node.create_timer(10.0, lambda: None)
            retry_timer = node.create_timer(10.0, lambda: None)
            node._active_confirmation_timer = conf_timer
            node._pending_nav_retry_timer = retry_timer

            node.shutdown()

            assert node._shutting_down is True
            assert node._active_confirmation_timer is None
            assert node._pending_nav_retry_timer is None
            assert node._status_timer is None
            assert conf_timer in destroyed_timers
            assert retry_timer in destroyed_timers
            assert status_timer in destroyed_timers
            assert node._active_goal_handle is None
            assert node._active_nav_context is None
            assert active_handle.canceled is True  # type: ignore[attr-defined]
        finally:
            h.cleanup()

    def test_parse_order_submission_rejects_malformed_items_by_table(self) -> None:
        valid = parse_order_submission_ex(
            json.dumps(
                {
                    "tables": ["table1", "table2"],
                    "items_by_table": {"table1": ["coffee", "croissant"]},
                }
            )
        )
        assert valid.items_by_table == {"table1": ["coffee", "croissant"]}

        bad_payloads = [
            json.dumps({"tables": ["table1"], "items_by_table": ["coffee"]}),
            json.dumps({"tables": ["table1"], "items_by_table": {"table1": "coffee"}}),
            json.dumps({"tables": ["table1"], "items_by_table": {"table1": 42}}),
            json.dumps({"tables": ["table1"], "items_by_table": {"table1": {"a": 1}}}),
        ]
        for raw in bad_payloads:
            with pytest.raises(ValueError):
                parse_order_submission_ex(raw)

    def test_node_transition_publishes_non_null_current_target_without_duplicates(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = TestOrchestratorNodeStage1Safety._create_node_harness(monkeypatch)
        try:
            node = h.node
            published_statuses: list[dict[str, object]] = []
            orig_pub = node._status_pub.publish

            def _capture_status(msg: object) -> None:
                orig_pub(msg)  # type: ignore[arg-type]
                published_statuses.append(json.loads(msg.data))  # type: ignore[attr-defined]

            monkeypatch.setattr(node._status_pub, "publish", _capture_status)

            # Submit -> kitchen -> confirm(kitchen) -> table1 -> cancel(table1) -> returning_to_kitchen -> home
            node._on_order_submit(
                h.String(
                    data=json.dumps(
                        {
                            "tables": ["table1"],
                            "order_id": "target_timing_1",
                            "require_confirmation": True,
                        }
                    )
                )
            )
            h.finish_latest_goal(h.GoalStatus.STATUS_SUCCEEDED)  # arrived kitchen
            node._on_order_confirm(
                h.String(data='{"location": "kitchen", "order_id": "target_timing_1"}')
            )
            h.finish_latest_goal(h.GoalStatus.STATUS_SUCCEEDED)  # arrived table1
            node._on_order_cancel(
                h.String(
                    data='{"scope": "TABLE", "table_id": "table1", "order_id": "target_timing_1"}'
                )
            )
            h.finish_latest_goal(h.GoalStatus.STATUS_SUCCEEDED)  # returning_to_kitchen -> home
            h.finish_latest_goal(h.GoalStatus.STATUS_SUCCEEDED)  # home -> idle

            active_nav_states = {
                "navigating_to_kitchen": "kitchen",
                "navigating_to_table": "table1",
                "returning_to_kitchen": "kitchen",
                "returning_home": "home",
            }
            for st_msg in published_statuses:
                st_name = str(st_msg["state"])
                if st_name in active_nav_states:
                    assert st_msg["current_target"] == active_nav_states[st_name], (
                        f"Expected non-null current_target for {st_name}, got {st_msg}"
                    )
            assert [s["state"] for s in published_statuses].count("navigating_to_table") == 1
        finally:
            h.cleanup()
