"""Asynchronous SQLite audit store, phase analyzer, and scenario replay repository."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import queue
import sqlite3
import threading
import time
from typing import Any, Optional, Union

_LOGGER = logging.getLogger(__name__)

DEFAULT_AUDIT_DB_RELATIVE = Path(".local") / "share" / "french_door_butler" / "audit.sqlite3"

DIAGNOSTIC_ALERT_EVENTS = frozenset(
    {
        "NAV_GOAL_RETRYING",
        "NAV_GOAL_FAILED",
        "NAV_GOAL_REJECTED",
        "NAV_GOAL_EXTERNAL_CANCELED",
        "NAV2_NOT_READY",
        "ERROR_FOOD_ON_BOARD",
        "ORDER_REJECTED",
        "CONFIRM_REJECTED",
        "CANCEL_REJECTED",
        "RECOVER_REJECTED",
        "STALE_GOAL_CANCELLED",
    }
)


def default_audit_db_path() -> Path:
    """Return configurable user-data path for persistent SQLite audit logs."""
    override = os.environ.get("FDR_AUDIT_DB_PATH", "").strip()
    if override:
        return Path(override).expanduser()
    return (Path.home() / DEFAULT_AUDIT_DB_RELATIVE).expanduser()


def _json_dumps(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def _json_loads(raw: Optional[str], default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return default


def _duration_summary(values: list[float]) -> dict[str, Any]:
    """Compute avg/max statistics strictly from observed samples or 'N/A' when empty."""
    count = len(values)
    if count == 0:
        return {
            "count": 0,
            "avg_sec": None,
            "max_sec": None,
            "avg_display": "N/A",
            "max_display": "N/A",
        }
    avg_val = round(sum(values) / count, 2)
    max_val = round(max(values), 2)
    return {
        "count": count,
        "avg_sec": avg_val,
        "max_sec": max_val,
        "avg_display": f"{avg_val:.2f}s",
        "max_display": f"{max_val:.2f}s",
    }


def compute_order_lifecycle(
    order_id: str,
    events: list[dict[str, Any]],
    order_record: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Reconstruct lifecycle milestones and phase durations strictly from observed events."""
    ordered = sorted(events, key=lambda ev: float(ev.get("timestamp", 0.0)))
    milestones: list[dict[str, Any]] = []

    started_at: Optional[float] = None
    completed_at: Optional[float] = None
    kitchen_nav_start: Optional[float] = None
    kitchen_nav_sec: Optional[float] = None
    kitchen_wait_start: Optional[float] = None
    kitchen_wait_sec: Optional[float] = None

    table_nav_starts: dict[str, float] = {}
    table_wait_starts: dict[str, float] = {}
    table_phases: dict[str, dict[str, Any]] = {}

    return_kitchen_start: Optional[float] = None
    return_kitchen_sec: Optional[float] = None
    return_home_start: Optional[float] = None
    return_home_sec: Optional[float] = None
    retries_by_target: dict[str, int] = defaultdict(int)

    for ev in ordered:
        ev_type = str(ev.get("event_type", ""))
        ts_raw = ev.get("timestamp")
        if ts_raw is None:
            continue
        ts = float(ts_raw)
        state = str(ev.get("state") or "")
        target = ev.get("target")
        target_str = str(target) if target is not None else None
        details = ev.get("details") if isinstance(ev.get("details"), dict) else {}

        milestones.append(
            {
                "timestamp": ts,
                "event_type": ev_type,
                "state": state,
                "target": target_str,
                "details": details,
            }
        )

        if ev_type == "ORDER_STARTED" and started_at is None:
            started_at = ts
        elif ev_type == "ORDER_COMPLETED":
            completed_at = ts
        elif ev_type == "NAV_GOAL_RETRYING":
            retries_by_target[target_str or "unknown"] += 1
        elif ev_type == "NAV_GOAL_SENT":
            if state == "navigating_to_kitchen" and kitchen_nav_start is None:
                kitchen_nav_start = ts
            elif state == "navigating_to_table" and target_str:
                table_nav_starts[target_str] = ts
                table_phases.setdefault(target_str, {"nav_sec": None, "wait_sec": None})
            elif state == "returning_to_kitchen" and return_kitchen_start is None:
                return_kitchen_start = ts
            elif state == "returning_home" and return_home_start is None:
                return_home_start = ts
        elif ev_type == "NAV_GOAL_SUCCEEDED":
            if (
                target_str == "kitchen"
                and kitchen_nav_start is not None
                and kitchen_nav_sec is None
                and state in {"waiting_kitchen_confirmation", "navigating_to_table"}
            ):
                kitchen_nav_sec = round(max(0.0, ts - kitchen_nav_start), 2)
            elif (
                target_str == "kitchen"
                and return_kitchen_start is not None
                and return_kitchen_sec is None
                and state in {"returning_home", "idle"}
            ):
                return_kitchen_sec = round(max(0.0, ts - return_kitchen_start), 2)
            elif target_str == "home" and return_home_start is not None:
                return_home_sec = round(max(0.0, ts - return_home_start), 2)
            elif target_str and target_str in table_nav_starts:
                entry = table_phases.setdefault(target_str, {"nav_sec": None, "wait_sec": None})
                entry["nav_sec"] = round(max(0.0, ts - table_nav_starts[target_str]), 2)
        elif ev_type == "WAITING_KITCHEN_CONFIRMATION":
            kitchen_wait_start = ts
        elif ev_type in {"KITCHEN_PICKUP_CONFIRMED", "KITCHEN_TIMEOUT", "ORDER_CANCELLED"}:
            if (
                kitchen_wait_start is not None
                and kitchen_wait_sec is None
                and ev_type != "ORDER_CANCELLED"
            ):
                kitchen_wait_sec = round(max(0.0, ts - kitchen_wait_start), 2)
            elif ev_type == "ORDER_CANCELLED" and kitchen_wait_start is not None and kitchen_wait_sec is None:
                kitchen_wait_sec = round(max(0.0, ts - kitchen_wait_start), 2)
        elif ev_type == "WAITING_TABLE_CONFIRMATION" and target_str:
            table_wait_starts[target_str] = ts
            table_phases.setdefault(target_str, {"nav_sec": None, "wait_sec": None})
        elif ev_type in {"TABLE_DELIVERED", "TABLE_TIMEOUT", "TABLE_CANCELLED"} and target_str:
            if target_str in table_wait_starts:
                entry = table_phases.setdefault(target_str, {"nav_sec": None, "wait_sec": None})
                if entry["wait_sec"] is None:
                    entry["wait_sec"] = round(max(0.0, ts - table_wait_starts[target_str]), 2)

    return_segments = [
        v for v in (return_kitchen_sec, return_home_sec) if v is not None
    ]
    return_nav_sec = round(sum(return_segments), 2) if return_segments else None
    total_duration_sec = (
        round(max(0.0, completed_at - started_at), 2)
        if started_at is not None and completed_at is not None
        else None
    )

    rec = order_record or {}
    return {
        "order_id": order_id,
        "status": rec.get("status") or "in_progress",
        "tables": rec.get("tables", []),
        "delivered_tables": rec.get("delivered_tables", []),
        "cancelled_tables": rec.get("cancelled_tables", []),
        "timed_out_tables": rec.get("timed_out_tables", []),
        "skipped_tables": rec.get("skipped_tables", []),
        "return_destination": rec.get("return_destination"),
        "food_recovery_disposition": rec.get("food_recovery_disposition"),
        "error_reason": rec.get("error_reason"),
        "started_at": started_at if started_at is not None else rec.get("started_at"),
        "completed_at": completed_at if completed_at is not None else rec.get("completed_at"),
        "retries_by_target": dict(retries_by_target),
        "phase_durations_sec": {
            "kitchen_nav": kitchen_nav_sec,
            "kitchen_wait": kitchen_wait_sec,
            "table_phases": table_phases,
            "return_to_kitchen_nav": return_kitchen_sec,
            "return_home_nav": return_home_sec,
            "return_nav": return_nav_sec,
            "total_duration": total_duration_sec,
        },
        "milestones": milestones,
    }


@dataclass
class _WriteOp:
    kind: str
    payload: Any = None
    done: Optional[threading.Event] = None
    result_holder: Optional[dict[str, Any]] = None


class AuditStore:
    """Thread-safe async SQLite store driven by a dedicated background writer thread."""

    def __init__(
        self,
        db_path: Optional[Union[str, Path]] = None,
        *,
        max_queue_size: int = 2048,
    ) -> None:
        raw_target = default_audit_db_path() if db_path is None else db_path
        self._is_memory = str(raw_target) == ":memory:"
        self.db_path = ":memory:" if self._is_memory else str(Path(raw_target).expanduser())

        if not self._is_memory:
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)

        self._db_lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

        self._queue: queue.Queue[_WriteOp] = queue.Queue(maxsize=max_queue_size)
        self._dropped_writes: int = 0
        self._last_db_error: Optional[str] = None
        self._closed = False

        self._writer_thread = threading.Thread(
            target=self._writer_loop,
            name="fdr_audit_sqlite_writer",
            daemon=True,
        )
        self._writer_thread.start()

    def _init_schema(self) -> None:
        with self._db_lock:
            cur = self._conn.cursor()
            if not self._is_memory:
                cur.execute("PRAGMA journal_mode=WAL;")
                cur.execute("PRAGMA synchronous=NORMAL;")
            cur.executescript(
                """
                CREATE TABLE IF NOT EXISTS raw_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL NOT NULL,
                    event_type TEXT NOT NULL,
                    state TEXT,
                    order_id TEXT,
                    target TEXT,
                    goal_generation_id INTEGER,
                    details_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_raw_events_order
                    ON raw_events(order_id, timestamp);
                CREATE INDEX IF NOT EXISTS idx_raw_events_type
                    ON raw_events(event_type, timestamp);

                CREATE TABLE IF NOT EXISTS order_records (
                    order_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL DEFAULT 'in_progress',
                    tables_json TEXT NOT NULL DEFAULT '[]',
                    delivered_tables_json TEXT NOT NULL DEFAULT '[]',
                    cancelled_tables_json TEXT NOT NULL DEFAULT '[]',
                    timed_out_tables_json TEXT NOT NULL DEFAULT '[]',
                    skipped_tables_json TEXT NOT NULL DEFAULT '[]',
                    return_destination TEXT,
                    food_recovery_disposition TEXT,
                    error_reason TEXT,
                    started_at REAL,
                    completed_at REAL,
                    last_updated_at REAL
                );

                CREATE TABLE IF NOT EXISTS latest_stats (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    timestamp REAL NOT NULL,
                    stats_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS scenario_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_group_id TEXT,
                    scenario TEXT NOT NULL,
                    variant TEXT NOT NULL,
                    passed INTEGER NOT NULL,
                    started_at REAL NOT NULL,
                    ended_at REAL NOT NULL,
                    duration_sec REAL NOT NULL,
                    details TEXT NOT NULL,
                    failure_reason TEXT,
                    order_ids_json TEXT NOT NULL,
                    events_json TEXT NOT NULL,
                    recorded_at REAL NOT NULL
                );
                """
            )
            self._conn.commit()

    # ------------------------------------------------------------------
    # Non-blocking ROS callback enqueue methods
    # ------------------------------------------------------------------

    def enqueue_event(self, event_dict: dict[str, Any]) -> bool:
        """Enqueue one /butler/events dict without touching SQLite on caller thread."""
        if self._closed:
            return False
        try:
            self._queue.put_nowait(_WriteOp(kind="event", payload=dict(event_dict)))
            return True
        except queue.Full:
            self._dropped_writes += 1
            return False

    def enqueue_status(self, status_dict: dict[str, Any]) -> bool:
        """Enqueue /butler/status snapshot without touching SQLite on caller thread."""
        if self._closed:
            return False
        try:
            self._queue.put_nowait(_WriteOp(kind="status", payload=dict(status_dict)))
            return True
        except queue.Full:
            self._dropped_writes += 1
            return False

    def record_scenario_runs(
        self,
        runs: list[dict[str, Any]],
        *,
        run_group_id: Optional[str] = None,
        wait_timeout: float = 3.0,
    ) -> list[dict[str, Any]]:
        """Persist real scenario execution records asynchronously via the writer queue."""
        if self._closed or not runs:
            return []
        done = threading.Event()
        holder: dict[str, Any] = {}
        try:
            self._queue.put_nowait(
                _WriteOp(
                    kind="scenarios",
                    payload={"runs": list(runs), "run_group_id": run_group_id},
                    done=done,
                    result_holder=holder,
                )
            )
        except queue.Full:
            self._dropped_writes += 1
            return []
        done.wait(timeout=wait_timeout)
        if "error" in holder:
            raise RuntimeError(holder["error"])
        return list(holder.get("saved", []))

    def flush(self, timeout: float = 5.0) -> bool:
        """Wait until queued writes prior to this call are committed."""
        if self._closed:
            return True
        done = threading.Event()
        try:
            self._queue.put(_WriteOp(kind="flush", done=done), timeout=timeout)
        except queue.Full:
            return False
        return done.wait(timeout=timeout)

    def close(self) -> None:
        """Drain writer queue and close SQLite connection cleanly."""
        if self._closed:
            return
        self._closed = True
        try:
            self._queue.put(_WriteOp(kind="stop"), timeout=1.0)
        except queue.Full:
            pass
        if self._writer_thread.is_alive():
            self._writer_thread.join(timeout=3.0)
        with self._db_lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass

    # ------------------------------------------------------------------
    # Background SQLite writer thread
    # ------------------------------------------------------------------

    def _writer_loop(self) -> None:
        while True:
            try:
                first = self._queue.get(timeout=0.25)
            except queue.Empty:
                if self._closed:
                    break
                continue

            batch: list[_WriteOp] = [first]
            stop_requested = first.kind == "stop"
            while not stop_requested and len(batch) < 64:
                try:
                    nxt = self._queue.get_nowait()
                except queue.Empty:
                    break
                batch.append(nxt)
                if nxt.kind == "stop":
                    stop_requested = True

            self._process_batch(batch)
            if stop_requested:
                break

    def _process_batch(self, batch: list[_WriteOp]) -> None:
        with self._db_lock:
            try:
                cur = self._conn.cursor()
                for op in batch:
                    if op.kind == "event":
                        self._write_event(cur, op.payload)
                    elif op.kind == "status":
                        self._write_status(cur, op.payload)
                    elif op.kind == "scenarios":
                        saved = self._write_scenarios(cur, op.payload)
                        if op.result_holder is not None:
                            op.result_holder["saved"] = saved
                self._conn.commit()
            except sqlite3.Error as exc:
                self._last_db_error = str(exc)
                _LOGGER.warning("AuditStore SQLite write failed: %s", exc)
                try:
                    self._conn.rollback()
                except sqlite3.Error:
                    pass
                for op in batch:
                    if op.result_holder is not None and "error" not in op.result_holder:
                        op.result_holder["error"] = str(exc)
            finally:
                for op in batch:
                    if op.done is not None:
                        op.done.set()

    def _ensure_order_row(self, cur: sqlite3.Cursor, order_id: str, ts: float) -> None:
        cur.execute(
            """
            INSERT INTO order_records (order_id, last_updated_at)
            VALUES (?, ?)
            ON CONFLICT(order_id) DO UPDATE SET last_updated_at = excluded.last_updated_at
            """,
            (order_id, ts),
        )

    def _write_event(self, cur: sqlite3.Cursor, ev: dict[str, Any]) -> None:
        ts = float(ev.get("timestamp") if ev.get("timestamp") is not None else time.time())
        ev_type = str(ev.get("event_type") or "UNKNOWN")
        state = str(ev.get("state")) if ev.get("state") is not None else None
        order_id = str(ev.get("order_id")) if ev.get("order_id") is not None else None
        target = str(ev.get("target")) if ev.get("target") is not None else None
        gen_raw = ev.get("goal_generation_id")
        goal_gen = int(gen_raw) if gen_raw is not None else None
        details = ev.get("details") if isinstance(ev.get("details"), dict) else {}

        cur.execute(
            """
            INSERT INTO raw_events (
                timestamp, event_type, state, order_id, target, goal_generation_id, details_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (ts, ev_type, state, order_id, target, goal_gen, _json_dumps(details)),
        )

        if not order_id:
            return

        self._ensure_order_row(cur, order_id, ts)
        if ev_type in {"ORDER_SUBMITTED", "ORDER_STARTED"}:
            tables = details.get("tables")
            if isinstance(tables, list):
                cur.execute(
                    "UPDATE order_records SET tables_json = ? WHERE order_id = ?",
                    (_json_dumps([str(t) for t in tables]), order_id),
                )
            if ev_type == "ORDER_STARTED":
                cur.execute(
                    """
                    UPDATE order_records
                    SET started_at = COALESCE(started_at, ?),
                        status = CASE WHEN status IN ('completed', 'partially_completed', 'cancelled', 'failed') THEN status ELSE 'in_progress' END
                    WHERE order_id = ?
                    """,
                    (ts, order_id),
                )
        elif ev_type == "ORDER_COMPLETED":
            status_val = str(details.get("status") or "completed")
            delivered = details.get("delivered_tables", [])
            cancelled = details.get("cancelled_tables", [])
            timed_out = details.get("timed_out_tables", [])
            skipped = details.get("skipped_tables", [])
            cur.execute(
                """
                UPDATE order_records
                SET status = ?,
                    delivered_tables_json = ?,
                    cancelled_tables_json = ?,
                    timed_out_tables_json = ?,
                    skipped_tables_json = ?,
                    completed_at = ?,
                    last_updated_at = ?
                WHERE order_id = ?
                """,
                (
                    status_val,
                    _json_dumps(delivered if isinstance(delivered, list) else []),
                    _json_dumps(cancelled if isinstance(cancelled, list) else []),
                    _json_dumps(timed_out if isinstance(timed_out, list) else []),
                    _json_dumps(skipped if isinstance(skipped, list) else []),
                    ts,
                    ts,
                    order_id,
                ),
            )
        elif ev_type == "ERROR_FOOD_ON_BOARD":
            cur.execute(
                """
                UPDATE order_records
                SET error_reason = ?,
                    status = COALESCE(?, status),
                    last_updated_at = ?
                WHERE order_id = ?
                """,
                (
                    str(details.get("reason") or "error_food_on_board"),
                    str(details["order_status"]) if details.get("order_status") else None,
                    ts,
                    order_id,
                ),
            )
        elif ev_type == "KITCHEN_RETURN_UNLOADED":
            cur.execute(
                """
                UPDATE order_records
                SET food_recovery_disposition = COALESCE(food_recovery_disposition, 'returned_to_kitchen'),
                    last_updated_at = ?
                WHERE order_id = ?
                """,
                (ts, order_id),
            )
        elif ev_type == "RECOVERY_FOOD_CLEARED":
            cur.execute(
                """
                UPDATE order_records
                SET food_recovery_disposition = 'manually_cleared',
                    last_updated_at = ?
                WHERE order_id = ?
                """,
                (ts, order_id),
            )

    def _write_status(self, cur: sqlite3.Cursor, st: dict[str, Any]) -> None:
        ts = float(st.get("timestamp") if st.get("timestamp") is not None else time.time())
        stats = st.get("stats")
        if isinstance(stats, dict):
            cur.execute(
                """
                INSERT INTO latest_stats (id, timestamp, stats_json)
                VALUES (1, ?, ?)
                ON CONFLICT(id) DO UPDATE SET timestamp = excluded.timestamp, stats_json = excluded.stats_json
                """,
                (ts, _json_dumps(stats)),
            )

        current_oid = st.get("current_order_id")
        if current_oid:
            oid_str = str(current_oid)
            self._ensure_order_row(cur, oid_str, ts)
            err_reason = st.get("error_reason") or None
            disp = st.get("food_recovery_disposition")
            cur_status = st.get("current_order_status")
            cur.execute(
                """
                UPDATE order_records
                SET status = COALESCE(?, status),
                    error_reason = COALESCE(?, error_reason),
                    food_recovery_disposition = COALESCE(?, food_recovery_disposition),
                    last_updated_at = ?
                WHERE order_id = ?
                """,
                (cur_status, err_reason, disp, ts, oid_str),
            )

        last_comp = st.get("last_completed_order")
        if isinstance(last_comp, dict) and last_comp.get("order_id"):
            oid = str(last_comp["order_id"])
            self._ensure_order_row(cur, oid, ts)
            cur.execute(
                """
                UPDATE order_records
                SET status = ?,
                    delivered_tables_json = ?,
                    cancelled_tables_json = ?,
                    timed_out_tables_json = ?,
                    skipped_tables_json = ?,
                    return_destination = ?,
                    food_recovery_disposition = COALESCE(?, food_recovery_disposition),
                    completed_at = COALESCE(completed_at, ?),
                    last_updated_at = ?
                WHERE order_id = ?
                """,
                (
                    str(last_comp.get("status") or "completed"),
                    _json_dumps(last_comp.get("delivered_tables", [])),
                    _json_dumps(last_comp.get("cancelled_tables", [])),
                    _json_dumps(last_comp.get("timed_out_tables", [])),
                    _json_dumps(last_comp.get("skipped_tables", [])),
                    last_comp.get("return_destination"),
                    last_comp.get("food_recovery_disposition"),
                    ts,
                    ts,
                    oid,
                ),
            )

    def _write_scenarios(
        self, cur: sqlite3.Cursor, payload: dict[str, Any]
    ) -> list[dict[str, Any]]:
        runs = payload.get("runs", [])
        group_id = payload.get("run_group_id")
        now_ts = time.time()
        saved_items: list[dict[str, Any]] = []

        for item in runs:
            scenario = str(item.get("scenario") or "").strip()
            if not scenario:
                raise ValueError("Scenario record requires non-empty 'scenario'")
            variant = str(item.get("variant") or scenario).strip()
            passed = bool(item.get("passed"))
            started_at = float(item.get("started_at") if item.get("started_at") is not None else now_ts)
            ended_at = float(item.get("ended_at") if item.get("ended_at") is not None else started_at)
            duration_sec = float(
                item.get("duration_sec")
                if item.get("duration_sec") is not None
                else max(0.0, ended_at - started_at)
            )
            details = str(item.get("details") or "")
            failure_reason = (
                str(item["failure_reason"]) if item.get("failure_reason") is not None else None
            )
            order_ids = [
                str(o) for o in item.get("order_ids", []) if o is not None and str(o).strip()
            ]
            events_raw = item.get("events")
            observed_events: list[dict[str, Any]] = (
                list(events_raw) if isinstance(events_raw, list) else []
            )

            # If scenario runner did not embed events inline, look up genuinely persisted
            # events for the scenario's order_ids (strictly observed, never fabricated).
            if not observed_events and order_ids:
                placeholders = ",".join("?" for _ in order_ids)
                rows = cur.execute(
                    f"""
                    SELECT timestamp, event_type, state, order_id, target, goal_generation_id, details_json
                    FROM raw_events
                    WHERE order_id IN ({placeholders})
                    ORDER BY timestamp ASC, id ASC
                    """,
                    order_ids,
                ).fetchall()
                observed_events = [
                    {
                        "timestamp": r["timestamp"],
                        "event_type": r["event_type"],
                        "state": r["state"],
                        "order_id": r["order_id"],
                        "target": r["target"],
                        "goal_generation_id": r["goal_generation_id"],
                        "details": _json_loads(r["details_json"], {}),
                    }
                    for r in rows
                ]

            cur.execute(
                """
                INSERT INTO scenario_runs (
                    run_group_id, scenario, variant, passed, started_at, ended_at,
                    duration_sec, details, failure_reason, order_ids_json, events_json, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    group_id,
                    scenario,
                    variant,
                    1 if passed else 0,
                    started_at,
                    ended_at,
                    round(duration_sec, 3),
                    details,
                    failure_reason,
                    _json_dumps(order_ids),
                    _json_dumps(observed_events),
                    now_ts,
                ),
            )
            row_id = cur.lastrowid
            saved_items.append(
                {
                    "id": row_id,
                    "run_group_id": group_id,
                    "scenario": scenario,
                    "variant": variant,
                    "passed": passed,
                    "started_at": started_at,
                    "ended_at": ended_at,
                    "duration_sec": round(duration_sec, 3),
                    "details": details,
                    "failure_reason": failure_reason,
                    "order_ids": order_ids,
                    "events": observed_events,
                    "recorded_at": now_ts,
                }
            )
        return saved_items

    # ------------------------------------------------------------------
    # Read / Query methods
    # ------------------------------------------------------------------

    def _row_to_order_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "order_id": row["order_id"],
            "status": row["status"],
            "tables": _json_loads(row["tables_json"], []),
            "delivered_tables": _json_loads(row["delivered_tables_json"], []),
            "cancelled_tables": _json_loads(row["cancelled_tables_json"], []),
            "timed_out_tables": _json_loads(row["timed_out_tables_json"], []),
            "skipped_tables": _json_loads(row["skipped_tables_json"], []),
            "return_destination": row["return_destination"],
            "food_recovery_disposition": row["food_recovery_disposition"],
            "error_reason": row["error_reason"],
            "started_at": row["started_at"],
            "completed_at": row["completed_at"],
            "last_updated_at": row["last_updated_at"],
        }

    def get_order_audits(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return audited orders with observed milestones and phase durations."""
        with self._db_lock:
            order_rows = self._conn.execute(
                """
                SELECT * FROM order_records
                ORDER BY COALESCE(last_updated_at, started_at, 0.0) DESC, order_id DESC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
            order_ids = [str(r["order_id"]) for r in order_rows]
            events_by_order: dict[str, list[dict[str, Any]]] = defaultdict(list)
            if order_ids:
                placeholders = ",".join("?" for _ in order_ids)
                ev_rows = self._conn.execute(
                    f"""
                    SELECT timestamp, event_type, state, order_id, target, goal_generation_id, details_json
                    FROM raw_events
                    WHERE order_id IN ({placeholders})
                    ORDER BY timestamp ASC, id ASC
                    """,
                    order_ids,
                ).fetchall()
                for er in ev_rows:
                    events_by_order[str(er["order_id"])].append(
                        {
                            "timestamp": er["timestamp"],
                            "event_type": er["event_type"],
                            "state": er["state"],
                            "order_id": er["order_id"],
                            "target": er["target"],
                            "goal_generation_id": er["goal_generation_id"],
                            "details": _json_loads(er["details_json"], {}),
                        }
                    )

        return [
            compute_order_lifecycle(
                str(r["order_id"]),
                events_by_order[str(r["order_id"])],
                self._row_to_order_dict(r),
            )
            for r in order_rows
        ]

    def get_analytics(self) -> dict[str, Any]:
        """Compute operational analytics strictly from persisted SQLite records."""
        with self._db_lock:
            order_rows = self._conn.execute("SELECT * FROM order_records").fetchall()
            ev_rows = self._conn.execute(
                """
                SELECT timestamp, event_type, state, order_id, target, goal_generation_id, details_json
                FROM raw_events
                ORDER BY timestamp ASC, id ASC
                """
            ).fetchall()
            stats_row = self._conn.execute(
                "SELECT timestamp, stats_json FROM latest_stats WHERE id = 1"
            ).fetchone()

        events_by_order: dict[str, list[dict[str, Any]]] = defaultdict(list)
        retries_by_target: dict[str, int] = defaultdict(int)
        for er in ev_rows:
            ev = {
                "timestamp": er["timestamp"],
                "event_type": er["event_type"],
                "state": er["state"],
                "order_id": er["order_id"],
                "target": er["target"],
                "goal_generation_id": er["goal_generation_id"],
                "details": _json_loads(er["details_json"], {}),
            }
            if er["order_id"]:
                events_by_order[str(er["order_id"])].append(ev)
            if er["event_type"] == "NAV_GOAL_RETRYING":
                retries_by_target[str(er["target"] or "unknown")] += 1

        order_outcomes = {
            "total": len(order_rows),
            "completed": 0,
            "partially_completed": 0,
            "cancelled": 0,
            "failed": 0,
            "in_progress": 0,
        }
        table_outcomes = {
            "delivered": 0,
            "cancelled": 0,
            "timed_out": 0,
            "skipped": 0,
        }
        kitchen_returns = 0
        manually_cleared_orders = 0

        total_durations: list[float] = []
        kitchen_nav_durations: list[float] = []
        table_nav_durations: list[float] = []
        return_nav_durations: list[float] = []

        for r in order_rows:
            rec = self._row_to_order_dict(r)
            st = rec["status"]
            if st in order_outcomes:
                order_outcomes[st] += 1
            else:
                order_outcomes["in_progress"] += 1

            table_outcomes["delivered"] += len(rec["delivered_tables"])
            table_outcomes["cancelled"] += len(rec["cancelled_tables"])
            table_outcomes["timed_out"] += len(rec["timed_out_tables"])
            table_outcomes["skipped"] += len(rec["skipped_tables"])

            if rec["food_recovery_disposition"] == "returned_to_kitchen":
                kitchen_returns += 1
            elif rec["food_recovery_disposition"] == "manually_cleared":
                manually_cleared_orders += 1

            lifecycle = compute_order_lifecycle(
                rec["order_id"], events_by_order[rec["order_id"]], rec
            )
            pd = lifecycle["phase_durations_sec"]
            if pd["total_duration"] is not None:
                total_durations.append(float(pd["total_duration"]))
            if pd["kitchen_nav"] is not None:
                kitchen_nav_durations.append(float(pd["kitchen_nav"]))
            for tp in pd["table_phases"].values():
                if tp.get("nav_sec") is not None:
                    table_nav_durations.append(float(tp["nav_sec"]))
            if pd["return_nav"] is not None:
                return_nav_durations.append(float(pd["return_nav"]))

        return {
            "source": "sqlite_observed",
            "order_outcomes": order_outcomes,
            "table_outcomes": table_outcomes,
            "food_recovery": {
                "kitchen_returns": kitchen_returns,
                "manually_cleared_orders": manually_cleared_orders,
            },
            "retries": {
                "total": sum(retries_by_target.values()),
                "by_target": dict(sorted(retries_by_target.items())),
            },
            "durations": {
                "total_order": _duration_summary(total_durations),
                "kitchen_nav": _duration_summary(kitchen_nav_durations),
                "table_nav": _duration_summary(table_nav_durations),
                "return_nav": _duration_summary(return_nav_durations),
            },
            "orchestrator_stats": (
                _json_loads(stats_row["stats_json"], None) if stats_row is not None else None
            ),
            "orchestrator_stats_timestamp": (
                float(stats_row["timestamp"]) if stats_row is not None else None
            ),
        }

    def get_diagnostics(self, *, alert_limit: int = 30) -> dict[str, Any]:
        """Return persistence health metrics and recent observed fault/alert events."""
        with self._db_lock:
            counts_row = self._conn.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM raw_events) AS ev_cnt,
                    (SELECT COUNT(*) FROM order_records) AS ord_cnt,
                    (SELECT COUNT(*) FROM scenario_runs) AS scen_cnt
                """
            ).fetchone()
            placeholders = ",".join("?" for _ in DIAGNOSTIC_ALERT_EVENTS)
            alert_rows = self._conn.execute(
                f"""
                SELECT timestamp, event_type, state, order_id, target, goal_generation_id, details_json
                FROM raw_events
                WHERE event_type IN ({placeholders})
                ORDER BY timestamp DESC, id DESC
                LIMIT ?
                """,
                [*sorted(DIAGNOSTIC_ALERT_EVENTS), max(1, int(alert_limit))],
            ).fetchall()

        alerts = [
            {
                "timestamp": r["timestamp"],
                "event_type": r["event_type"],
                "state": r["state"],
                "order_id": r["order_id"],
                "target": r["target"],
                "goal_generation_id": r["goal_generation_id"],
                "details": _json_loads(r["details_json"], {}),
            }
            for r in alert_rows
        ]
        return {
            "persistence": {
                "db_path": self.db_path,
                "db_ready": not self._closed and self._last_db_error is None,
                "writer_alive": self._writer_thread.is_alive(),
                "queue_depth": self._queue.qsize(),
                "dropped_writes": self._dropped_writes,
                "last_db_error": self._last_db_error,
                "total_persisted_events": int(counts_row["ev_cnt"]) if counts_row else 0,
                "total_persisted_orders": int(counts_row["ord_cnt"]) if counts_row else 0,
                "total_scenario_runs": int(counts_row["scen_cnt"]) if counts_row else 0,
            },
            "recent_alerts": alerts,
        }

    def get_scenarios(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return persisted scenario execution records with observed event replays."""
        with self._db_lock:
            rows = self._conn.execute(
                """
                SELECT * FROM scenario_runs
                ORDER BY recorded_at DESC, id DESC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()

        return [
            {
                "id": r["id"],
                "run_group_id": r["run_group_id"],
                "scenario": r["scenario"],
                "variant": r["variant"],
                "passed": bool(r["passed"]),
                "started_at": r["started_at"],
                "ended_at": r["ended_at"],
                "duration_sec": r["duration_sec"],
                "details": r["details"],
                "failure_reason": r["failure_reason"],
                "order_ids": _json_loads(r["order_ids_json"], []),
                "events": _json_loads(r["events_json"], []),
                "recorded_at": r["recorded_at"],
            }
            for r in rows
        ]
