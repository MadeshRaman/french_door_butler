# French Door Robotics — Autonomous Restaurant Delivery System (`french_door_butler`)

ROS 2 Humble autonomous restaurant delivery stack built on Gazebo Classic 11, Nav2 (`NavigateToPose`), a deterministic food-aware `ButlerOrchestratorNode`, a FastAPI + WebSocket ROS 2 web bridge (`butler_web_bridge`), asynchronous SQLite audit/replay persistence (`AuditStore`), and a bespoke React Operations Command Center (`dashboard/`).

---

## Key Capabilities

- **Single Source of Truth (`ButlerOrchestratorNode` + `ButlerStateMachine`):**
  - Handles single-table and multi-table FIFO orders (`home -> kitchen -> table(s) -> return`).
  - Non-blocking Nav2 `NavigateToPose` client with `goal_generation_id` and per-attempt dispatch guards, async `/bt_navigator/get_state` lifecycle readiness checking, and bounded navigation retries (`max_nav_retries`).
  - Non-blocking ROS 2 confirmation timers (`kitchen_timeout_sec`, `table_timeout_sec`) with `timer_generation_id` stale-callback prevention.
  - Food-aware recovery semantics via `/butler/orders/recover` (`return_kitchen`, `food_cleared`, `reset` rejected while `has_food=true`).
- **Branded Restaurant Simulation (`worlds/french_door_cafe.world` & `fdr_delivery_bot`):**
  - Collision-safe Gazebo Classic 11 hospitality environment with espresso/ivory architectural interior, kitchen counter, numbered tables (`T1`, `T2`, `T3`), and `FRENCH DOOR ROBOTICS` French-door archway (`z > 1.95 m`, well clear of the `z = 0.181 m` LiDAR plane).
  - Package-local `models/fdr_delivery_bot/model.sdf` preserving TurtleBot3 Burger kinematics, footprint (`robot_radius: 0.14`), and TF tree (`map -> odom -> base_footprint -> base_link -> base_scan`) aligned with `maps/cafe_map.yaml` (`220x200`, `0.05 m/px`, origin `[-2.5, -5.0, 0.0]`).
- **ROS 2 Web Bridge (`butler_web_bridge`) & React Command Center (`dashboard/`):**
  - Read-only telemetry & visualization: live occupancy map, `/amcl_pose` robot marker, `/plan` path overlay, live telemetry, event timeline, and failure/recovery inspector.
  - Safety-gated operator commands (`/api/orders/submit`, `/api/orders/confirm`, `/api/orders/cancel`, `/api/orders/recover`) with client-side Read-Only Lock and strict server-side payload validation (`HTTP 400` / `503` / `202`).
  - Disconnecting or closing browser tabs never interrupts active autonomous Nav2 missions.
- **Asynchronous SQLite Audit Trail & Scenario Replay (`audit_store.py`):**
  - Dedicated background SQLite writer thread + bounded queue (`~/.local/share/french_door_butler/audit.sqlite3`, overridable via `--audit-db` or `FDR_AUDIT_DB_PATH`).
  - Reconstructs observed per-order phase durations (`kitchen_nav`, `kitchen_wait`, per-table nav/wait, `return_nav`, `total_duration`) and analytics (`N/A` when unobserved) without fabricating data.
  - Persists scenario runner verification runs (`scenario_runner --json-out ...` -> `POST /api/scenarios/record`) and provides an interactive **Observed Event Replay Inspector** in the dashboard.

---

## Waypoints & ROS 2 Interfaces

| Named Pose | Coordinates `(x, y, yaw)` | Role |
| :--- | :--- | :--- |
| `home` | `(0.0, 0.0, 0.0)` | Charging dock / idle home position |
| `kitchen` | `(2.0, 2.0, 1.5708)` | Food pickup & undelivered food return point |
| `table1` | `(5.2, 2.4, 0.0)` | Dining table 1 stop |
| `table2` | `(5.2, 0.0, 0.0)` | Dining table 2 stop |
| `table3` | `(5.2, -2.4, 0.0)` | Dining table 3 stop |

- **Topics:** `/butler/orders/submit`, `/butler/orders/confirm`, `/butler/orders/cancel`, `/butler/orders/recover`, `/butler/status`, `/butler/events` (`std_msgs/String` JSON).
- **Nav2 & Sensor Interfaces:** `/navigate_to_pose`, `/bt_navigator/get_state`, `/amcl_pose`, `/plan`, `/map`.

---

## Assessment Scenarios & Return Policies

| Scenario Variant | Behavior & Verified Return Policy |
| :--- | :--- |
| `1` | `require_confirmation: false`: `home -> kitchen -> table1 -> home` without waiting for confirmation. |
| `2` | `require_confirmation: true`: confirms pickup at `kitchen` and delivery at `table1` -> returns straight `home`. |
| `3a` | Timeout waiting at `kitchen` (`has_food=false`) -> cancels order and returns straight `home`. |
| `3b` | Pickup confirmed at `kitchen` (`has_food=true`), then timeout at `table1` -> returns to `kitchen` first to unload, then `home`. |
| `4a` | `ORDER` cancel while navigating to `kitchen` (`has_food=false`) -> preempts Nav2 goal and returns straight `home`. |
| `4b` | `ORDER` cancel while navigating to `table2` after pickup (`has_food=true`) -> preempts Nav2 goal, returns `kitchen -> home`. |
| `5` | Multi-table batch `[table1, table2, table3]` delivered cleanly -> returns straight `home`. |
| `6` | Multi-table batch `[table1, table2, table3]` with `table1` unconfirmed timeout -> skips `table1`, delivers `table2, table3`, then routes `kitchen -> home`. |
| `7` | Multi-table batch `[table1, table2, table3]` with `TABLE` cancel on `table2` -> skips `table2`, delivers `table1, table3`, then routes `kitchen -> home`. |

---

## Build, Launch & Verification Commands

### 1. Build Package & Optional Frontend Rebuild
```bash
cd /home/madesh/french_door_ws
source /opt/ros/humble/setup.bash
colcon build --packages-select french_door_butler
source install/setup.bash
```
*(If editing React source under `dashboard/`, run `npm run build` inside `dashboard/` before `colcon build`.)*

### 2. Run Unit & Bridge Automated Tests (71 pytest tests)
```bash
cd /home/madesh/french_door_ws
source /opt/ros/humble/setup.bash
source install/setup.bash
python3 -m pytest src/french_door_butler/test/ -v
```
- **Baseline:** 64 tests (`test_order_queue_manager.py`, `test_state_machine.py`, `test_web_bridge.py`).
- **Milestone C additions:** 7 tests (`5` in `test_audit_store.py`, `1` in `test_web_bridge.py`, `1` in `test_state_machine.py`).

### 3. Launch Live Simulation + Nav2 + Web Bridge
```bash
source /opt/ros/humble/setup.bash
source /home/madesh/french_door_ws/install/setup.bash
ros2 launch french_door_butler butler_bringup.launch.py gui:=true use_rviz:=false robot_variant:=fdr launch_dashboard:=true dashboard_port:=8080
```
- Open **`http://localhost:8080`** in your browser to monitor the map, telemetry, orders, timeline, analytics, and audit/replay console.

### 4. Run All 9 Assessment Scenario Variants Headlessly & Export Replay JSON
```bash
ros2 run french_door_butler scenario_runner --scenario all --json-out /tmp/fdr_scenario_results.json --timeout 300
```
- Verified **9/9 passed** live in headless Gazebo Classic + Nav2 + `fdr_delivery_bot` + `butler_web_bridge` (`1, 2, 3a, 3b, 4a, 4b, 5, 6, 7`).
- Upload `/tmp/fdr_scenario_results.json` via `POST /api/scenarios/record` (or **Import Runner JSON** in the **Audit & Replay** dashboard tab) to inspect recorded scenario runs and step through their observed event replay.
