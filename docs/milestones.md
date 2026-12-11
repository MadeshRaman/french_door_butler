# French Door Butler Milestones

## Milestone 1 — Package Foundation, Configuration, Models & Queue Logic

**Status:** Completed and Verified (`colcon build` + `pytest` passing)

### Scope Completed
- Created ROS 2 Humble `ament_python` package layout under `src/french_door_butler`:
  - `package.xml`, `setup.py`, `setup.cfg`, `.gitignore`, `resource/french_door_butler`
- Added YAML configuration in `config/butler_params.yaml`:
  - Named map poses (`x`, `y`, `yaw`) for `home`, `kitchen`, `table1`, `table2`, and `table3`
  - Timeout and retry parameters: `kitchen_timeout_sec`, `table_timeout_sec`, `max_nav_retries`
- Implemented core domain models in `french_door_butler/models.py`:
  - `OrderStatus`, `TableStatus`, `CancellationScope`, `ReturnDestination`
  - `Pose2D`, `CancellationInfo`, `TableStop`, `Order`
  - `FoodContext`, `OrderSummary`, `ButlerStats`
- Implemented YAML config loader & validator in `french_door_butler/location_manager.py`:
  - Parses both plain and ROS 2 `ros__parameters` YAML layouts
  - Validates required locations, coordinates, finite numeric bounds, and safe timeout/retry defaults
- Implemented delivery state & queue manager in `french_door_butler/order_queue_manager.py`:
  - Single-table and multi-table FIFO order management
  - Non-destructive per-table cancellation (e.g., cancelling `table2` without corrupting `table1` or `table3`)
  - Kitchen and per-table timeout skipping
  - `has_food` tracking and return routing (`kitchen` when undelivered loaded food remains vs. `home` otherwise)
- Added unit test suite in `test/test_order_queue_manager.py`.

---

## Milestone 2 — Café Simulation World, Static Map, Nav2 Bringup & Scenario 1 Orchestrator

**Status:** Completed and Verified (`colcon build` + `pytest` passing)

### Scope Completed
- Created collision-free indoor café Gazebo world (`worlds/french_door_cafe.world`) with self-contained ground plane/sun lighting (no external `model://` URI dependencies) and matching static occupancy grid (`maps/cafe_map.yaml`, `maps/cafe_map.pgm`):
  - Perimeter walls spanning `x in [-2.0, 8.0]`, `y in [-4.5, 4.5]` with a 3.2 m wide central French-door passage at `x = 3.2, y in [-1.6, 1.6]`
  - Kitchen counter at `(2.0, 3.5)` and dining tables at `(6.5, 2.4)`, `(6.5, 0.0)`, and `(6.5, -2.4)`
  - Waypoints verified with >= 0.92 m clearance (`home`: 1.925 m, `kitchen`: 1.125 m, `table1`/`table2`/`table3`: 0.925 m) for TurtleBot3 Burger navigation
- Added `config/nav2_butler_params.yaml` with `use_sim_time: true`, AMCL `set_initial_pose: true` (`x: 0.0, y: 0.0, z: 0.0, yaw: 0.0`), and TurtleBot3 Burger footprint/inflation settings (`robot_radius: 0.14`, `inflation_radius: 0.35`).
- Updated `config/butler_params.yaml` and `LocationManager` defaults:
  - Verified poses: `home (0.0, 0.0, 0.0)`, `kitchen (2.0, 2.0, 1.5708)`, `table1 (5.2, 2.4, 0.0)`, `table2 (5.2, 0.0, 0.0)`, `table3 (5.2, -2.4, 0.0)`
  - Configured topics (`/butler/orders/submit`, `/butler/status`, `/butler/events`), Nav2 action (`/navigate_to_pose`), `require_confirmation: false`, timeouts, and `max_nav_retries`
- Implemented `french_door_butler/butler_orchestrator_node.py`:
  - Scenario 1 flow (`Home -> Kitchen -> Requested Table -> Home`) without confirmation when `require_confirmation` is `false`
  - Non-blocking `NavigateToPose` action client callbacks guarded by `goal_generation_id`
  - Periodic and event-driven `/butler/status` and `/butler/events` JSON publishers
  - Clean hooks/states (`WAITING_KITCHEN_CONFIRMATION`, `WAITING_TABLE_CONFIRMATION`, `RETURNING_TO_KITCHEN`, `handle_confirm_kitchen`, `handle_confirm_table`) prepared for upcoming scenarios
- Created ROS 2 Humble launch files:
  - `launch/butler_sim.launch.py` (sets `GAZEBO_MODEL_PATH`, `GAZEBO_PLUGIN_PATH`, `GAZEBO_RESOURCE_PATH`, `GAZEBO_MODEL_DATABASE_URI=""`, launches `gzserver`/`gzclient`, `robot_state_publisher`, and spawns TurtleBot3 Burger at `home` without requiring `TURTLEBOT3_MODEL` pre-exported)
  - `launch/butler_bringup.launch.py` (defaults `launch_sim:=true`, `use_sim_time:=true`, `params_file:=config/nav2_butler_params.yaml`, launches Nav2 `bringup_launch.py` + `butler_orchestrator_node`)
- Updated `package.xml` and `setup.py` to install `config/`, `launch/`, `maps/`, `worlds/`, and the `butler_orchestrator_node` console entry point.

---

## Milestone 3 — Confirm/Cancel Topics, Non-Blocking Timers & Scenarios 1–4 State Machine

**Status:** Completed and Verified (`colcon build` + `pytest` passing)

### Scope Completed
- Extracted pure-Python orchestrator state machine and payload parsers in `french_door_butler/state_machine.py`:
  - `ButlerStateMachine`, `OrchestratorState`, `ConfirmCommand`, `CancelCommand`, `NavigationDirective`, `TimerDirective`, `StateEvent`, `TransitionResult`
  - `parse_confirm_payload` supporting JSON (`{"location": "kitchen"}`, `{"location": "table1"}`) and string fallbacks
  - `parse_cancel_payload` supporting JSON (`{"scope": "ORDER"}`, `{"scope": "TABLE", "table_id": "table2"}`) and string fallbacks
- Updated `config/butler_params.yaml` with `confirm_order_topic` (`/butler/orders/confirm`) and `cancel_order_topic` (`/butler/orders/cancel`).
- Updated `french_door_butler/butler_orchestrator_node.py`:
  - Wired `/butler/orders/confirm` and `/butler/orders/cancel` subscribers alongside `/butler/orders/submit`
  - Implemented non-blocking ROS 2 confirmation timers (`kitchen_timeout_sec` and `table_timeout_sec`) with `cancel_active_timer()` and monotonic `timer_generation_id` guards so stale timer callbacks never fire after confirmation, cancellation, or state change
  - Implemented Scenario 1 (`require_confirmation: false`), Scenario 2 (confirmation flow and unconfirmed timeout), Scenario 3a (kitchen timeout -> `home`), Scenario 3b (table timeout with `has_food=True` -> `kitchen` -> `home`), and Scenario 4 (cancel en route to `kitchen` -> cancel goal -> `home`; cancel en route to `table` -> cancel goal -> `kitchen` -> `home`)
  - Guarded asynchronous Nav2 goal/cancel/result callbacks with `goal_generation_id` and non-blocking `cancel_goal_async()` callbacks
- Added unit tests in `test/test_state_machine.py` covering payload parsers, Scenarios 1–4 transitions, and stale goal/timer generation guards.

---

## Milestone 4 — Multi-Table Scenarios 5–7, Scenario Runner & Live Status Monitor

**Status:** Completed and Verified (`colcon build`, `pytest`, and headless Nav2/Gazebo live Scenarios 1 & 7 passing)

### Scope Completed
- Verified and enhanced `french_door_butler/state_machine.py`, `french_door_butler/models.py`, `french_door_butler/order_queue_manager.py`, and `french_door_butler/butler_orchestrator_node.py` for Scenarios 5–7:
  - Scenario 5: Multi-table batch (`table1, table2, table3`) -> deliver all -> `RETURNING_HOME` -> `IDLE`
  - Scenario 6: Multi-table batch with unconfirmed table timeout skip (`table1` times out -> continues to `table2, table3` -> `RETURNING_TO_KITCHEN` -> `RETURNING_HOME` -> `IDLE`)
  - Scenario 7: Multi-table batch with `TABLE` cancellation (`table2` canceled while queued/en route to another table or while actively navigating/waiting at `table2` -> skips `table2`, delivers `table1, table3` -> `RETURNING_TO_KITCHEN` -> `RETURNING_HOME` -> `IDLE`)
  - Added per-order `require_confirmation` support in `/butler/orders/submit` and enriched `/butler/status` with `table_statuses`, `cancelled_tables`, `timed_out_tables`, and `last_completed_order`
- Implemented `french_door_butler/scenario_runner.py` (`scenario_runner` console script) supporting `--scenario <1|2|3a|3b|4a|4b|5|6|7|all>` with PASS/FAIL summary table.
- Implemented `french_door_butler/status_monitor.py` (`status_monitor` console script) live terminal dashboard subscribing to `/butler/status` and `/butler/events`.
- Registered `scenario_runner` and `status_monitor` in `setup.py` and added Scenarios 5, 6, and 7 unit tests in `test/test_state_machine.py`.

---

## Hardening Stages 1–5 & Milestone A — External Cancel Safety, Food Recovery, Nav2 Readiness, Cleanup & Branded Restaurant Simulation

**Status:** Completed and Verified (`colcon build` + `pytest` passing)

### Scope Completed
- Hardened `butler_orchestrator_node.py`, `state_machine.py`, `order_queue_manager.py`, and `models.py`:
  - Per-attempt `goal_dispatched` / `failure_handled` guards, stale/duplicate callback isolation, and external `STATUS_CANCELED` recovery routing.
  - Food-aware `ERROR` hold recovery (`/butler/orders/recover` with `return_kitchen`, idempotent `food_cleared`, and guarded `reset`).
  - Asynchronous `/bt_navigator/get_state` (`lifecycle_msgs/srv/GetState`) readiness checking with bounded wait timeout and non-cached failure resets.
  - Late-accepted stale goal cancellation, clean `shutdown()` timer/goal cleanup, `items_by_table` validation, and missing runtime `<exec_depend>` entries in `package.xml`.
- Upgraded `worlds/french_door_cafe.world` visually (warm ivory terrazzo, espresso wainscoting, French-door archway, kitchen pickup counter, numbered dining tables `T1`–`T3` with bistro chairs) while preserving 100% of `<collision>` boxes, `maps/cafe_map.*`, and waypoint clearances.
- Added package-local `models/fdr_delivery_bot/model.sdf` + `urdf/fdr_delivery_bot.urdf` preserving TurtleBot3 Burger kinematics and `z = 0.181 m` LiDAR geometry (`robot_variant:=fdr`).

---

## Milestone B — ROS 2 Web Bridge (`butler_web_bridge`) & React Operations Command Center

**Status:** Completed and Live-Verified (backend/API/WS/autonomy verified live; visual browser DOM check manual due to missing `chrome_devtools` MCP)

### Scope Completed
- Implemented `french_door_butler/butler_web_bridge.py` (`FastAPI` + `Uvicorn` + `WebSocket /ws/live` + background `SingleThreadedExecutor` ROS thread):
  - Passive subscriptions on `/butler/status`, `/butler/events`, `/amcl_pose` (10 Hz throttled), `/plan` (downsampled <= 120 pts), and `/map` (with PGM fallback).
  - Allowlisted command validation and publishing for `/api/orders/submit`, `/api/orders/confirm`, `/api/orders/cancel`, `/api/orders/recover`.
- Built bespoke hospitality + industrial robotics React dashboard in `dashboard/` (warm ivory `#FAF7F2`, warm linen cards, deep espresso sidebar `#231B16`, sage `#3F6E58`, terracotta `#C2593F`, antique gold `#B0893E`) with `TestWebBridge` unit/API coverage (64-test baseline).

---

## Milestone C — Async SQLite Audit Store, Analytics, Scenario Replay, Integration Fixes & Full 9-Variant Live Verification

**Status:** Completed and Verified (`colcon build`, `71/71 pytest`, and `9/9` live Gazebo/Nav2 scenarios passing)

### Scope Completed
- Fixed two Milestone B live integration findings:
  - Updated `ButlerOrchestratorNode._apply_transition_result()` and `_dispatch_navigation()` in `french_door_butler/butler_orchestrator_node.py` so `_active_nav_context` is set before publishing transition status, eliminating transient `current_target: null` frames and duplicate status publishes.
  - Added inline SVG icon in `dashboard/index.html` and `GET /favicon.ico` SVG response in `french_door_butler/butler_web_bridge.py` (eliminating browser 404).
- Implemented asynchronous SQLite persistence in `french_door_butler/audit_store.py` (`AuditStore` with bounded queue + dedicated background writer thread defaulting outside the repo at `~/.local/share/french_door_butler/audit.sqlite3`):
  - Per-order observed lifecycle milestones and phase durations (`kitchen_nav`, `kitchen_wait`, `table_phases`, `return_nav`, `total_duration`).
  - Strictly observed operational analytics (`GET /api/audit/analytics`), diagnostics (`GET /api/audit/diagnostics`), order audits (`GET /api/audit/orders`), and persisted scenario history/replay (`GET /api/scenarios`, `POST /api/scenarios/record`).
- Added `--json-out` to `french_door_butler/scenario_runner.py` capturing start/end timestamps, variant ID, pass/fail, order IDs, failure reason, and genuinely observed events.
- Added **Observed Operational Analytics** enhancements (`AnalyticsPanel.tsx`) and **Scenario Verification History & Observed Event Replay Inspector** (`ScenarioHistoryPanel.tsx`) in `dashboard/`, rebuilt `dashboard/dist/`.
- Added `README.md`, updated `.gitignore` for `*.sqlite3*` / logs / `dashboard/node_modules/`, and expanded tests to **71 passed** (64 baseline + 7 new tests across `test_audit_store.py`, `test_web_bridge.py`, and `test_state_machine.py`).
- Verified all **9 scenario variants (`1, 2, 3a, 3b, 4a, 4b, 5, 6, 7`)** live in headless Gazebo + Nav2 + `fdr_delivery_bot` + `butler_web_bridge` (**9/9 PASS**, persisted into SQLite audit store via `/api/scenarios/record`).
