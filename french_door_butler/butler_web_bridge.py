"""Lightweight FastAPI + Uvicorn ROS 2 WebSocket/HTTP bridge for french_door_butler."""

from __future__ import annotations

import argparse
import asyncio
import base64
from collections import deque
from contextlib import asynccontextmanager
import io
import json
import math
from pathlib import Path
import sys
import threading
import time
from typing import Any, Optional, Protocol

try:
    from ament_index_python.packages import get_package_share_directory
except ImportError:  # pragma: no cover - pure-Python fallback outside ROS env
    get_package_share_directory = None  # type: ignore[assignment]
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
import numpy as np
from PIL import Image
import uvicorn
import yaml

from french_door_butler.audit_store import AuditStore, default_audit_db_path
from french_door_butler.location_manager import LocationManager
from french_door_butler.order_queue_manager import OrderQueueError, OrderQueueManager
from french_door_butler.state_machine import (
    parse_cancel_payload,
    parse_confirm_payload,
    parse_order_submission_ex,
    parse_recover_payload,
)


def _downsample_path(
    points: list[dict[str, float]], max_points: int = 120
) -> list[dict[str, float]]:
    """Downsample a 2D pose list to at most max_points while preserving endpoints."""
    if len(points) <= max_points or max_points < 2:
        return list(points)
    step = (len(points) - 1) / float(max_points - 1)
    sampled = [points[int(round(i * step))] for i in range(max_points - 1)]
    sampled.append(points[-1])
    return sampled


def _quaternion_to_yaw(x: float, y: float, z: float, w: float) -> float:
    """Convert quaternion to planar yaw angle in radians."""
    siny_cosp = 2.0 * (w * z + x * y)
    cosy_cosp = 1.0 - 2.0 * (y * y + z * z)
    return math.atan2(siny_cosp, cosy_cosp)


def occupancy_grid_values_to_png_base64(
    width: int, height: int, values: list[int] | np.ndarray
) -> str:
    """Convert row-major ROS OccupancyGrid values (bottom-left origin) into top-down PNG base64."""
    arr = np.asarray(values, dtype=np.int16).reshape((height, width))
    img = np.full((height, width), 205, dtype=np.uint8)
    img[(arr >= 0) & (arr < 65)] = 254
    img[arr >= 65] = 0
    # ROS OccupancyGrid row 0 corresponds to origin y_min (bottom); image row 0 is top.
    img = np.flipud(img)
    pil_img = Image.fromarray(img, mode="L")
    buf = io.BytesIO()
    pil_img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def load_static_map_payload(
    yaml_path: str | Path,
) -> dict[str, Any]:
    """Load cafe_map.yaml + PGM image and return API map payload with base64 PNG."""
    yaml_file = Path(yaml_path)
    meta = yaml.safe_load(yaml_file.read_text(encoding="utf-8")) or {}
    img_rel = meta["image"]
    pgm_path = (yaml_file.parent / img_rel).resolve()
    with Image.open(pgm_path) as raw_img:
        gray = raw_img.convert("L")
        width, height = gray.size
        buf = io.BytesIO()
        gray.save(buf, format="PNG")
        image_base64 = base64.b64encode(buf.getvalue()).decode("ascii")

    origin = [float(v) for v in meta.get("origin", [0.0, 0.0, 0.0])]
    if len(origin) < 3:
        origin = (origin + [0.0, 0.0, 0.0])[:3]

    return {
        "width": int(width),
        "height": int(height),
        "resolution": float(meta["resolution"]),
        "origin": origin,
        "image_base64": image_base64,
        "source": "static_file",
    }


def resolve_package_paths(
    *,
    params_file: Optional[str] = None,
    map_yaml: Optional[str] = None,
    dashboard_dir: Optional[str] = None,
) -> tuple[Optional[Path], Optional[Path], Optional[Path]]:
    """Resolve config, map YAML, and built dashboard paths from install share or source tree."""
    src_root = Path(__file__).resolve().parent.parent
    share_root: Optional[Path] = None
    if get_package_share_directory is not None:
        try:
            share_root = Path(get_package_share_directory("french_door_butler"))
        except Exception:
            share_root = None

    def _pick(explicit: Optional[str], *candidates: Path) -> Optional[Path]:
        if explicit:
            p = Path(explicit)
            return p if p.exists() else None
        for cand in candidates:
            if cand.exists():
                return cand
        return None

    resolved_params = _pick(
        params_file,
        src_root / "config" / "butler_params.yaml",
        *(
            [share_root / "config" / "butler_params.yaml"]
            if share_root is not None
            else []
        ),
    )
    resolved_map = _pick(
        map_yaml,
        src_root / "maps" / "cafe_map.yaml",
        *(
            [share_root / "maps" / "cafe_map.yaml"]
            if share_root is not None
            else []
        ),
    )
    resolved_dash = _pick(
        dashboard_dir,
        *(
            [share_root / "dashboard"]
            if share_root is not None
            else []
        ),
        src_root / "dashboard" / "dist",
    )
    return resolved_params, resolved_map, resolved_dash


class CommandPublisherProtocol(Protocol):
    """Protocol implemented by ROS bridge node (and mocked in unit tests)."""

    def is_connected(self) -> bool:
        """Return True if the ROS 2 publisher/executor bridge is active."""

    def publish_command(self, channel: str, payload_json: str) -> None:
        """Publish JSON payload onto allowlisted topic ('submit'|'confirm'|'cancel'|'recover')."""


class BridgeState:
    """Thread-safe shared telemetry, event buffer, map cache, and WS broadcaster."""

    def __init__(
        self,
        *,
        location_manager: Optional[LocationManager] = None,
        static_map_payload: Optional[dict[str, Any]] = None,
        audit_store: Optional[AuditStore] = None,
        max_events: int = 200,
        max_pose_hz: float = 10.0,
    ) -> None:
        self._lock = threading.RLock()
        self.location_manager = location_manager or LocationManager.default()
        self.audit_store: Optional[AuditStore] = audit_store
        self._latest_status: Optional[dict[str, Any]] = None
        self._last_status_monotonic: Optional[float] = None
        self._events: deque[dict[str, Any]] = deque(maxlen=max_events)
        self._latest_pose: Optional[dict[str, Any]] = None
        self._last_pose_emit_monotonic: float = 0.0
        self._min_pose_period_sec: float = 1.0 / max_pose_hz if max_pose_hz > 0 else 0.0
        self._latest_path: list[dict[str, float]] = []
        self._map_payload: Optional[dict[str, Any]] = static_map_payload
        self._ros_connected: bool = False
        self._subscribers: dict[asyncio.Queue[dict[str, Any]], asyncio.AbstractEventLoop] = {}

    def set_ros_connected(self, connected: bool) -> None:
        with self._lock:
            changed = self._ros_connected != connected
            self._ros_connected = connected
        if changed:
            self._broadcast(
                {
                    "type": "connection",
                    "data": {
                        "bridge_connected": True,
                        "ros_connected": connected,
                    },
                }
            )

    def update_status(self, status_dict: dict[str, Any]) -> None:
        with self._lock:
            self._latest_status = dict(status_dict)
            self._last_status_monotonic = time.monotonic()
            store = self.audit_store
        if store is not None:
            store.enqueue_status(status_dict)
        self._broadcast({"type": "status", "data": status_dict})

    def append_event(self, event_dict: dict[str, Any]) -> None:
        with self._lock:
            self._events.append(dict(event_dict))
            store = self.audit_store
        if store is not None:
            store.enqueue_event(event_dict)
        self._broadcast({"type": "event", "data": event_dict})

    def update_pose(
        self,
        *,
        x: float,
        y: float,
        yaw: float,
        covariance_xy: float,
        timestamp: Optional[float] = None,
    ) -> bool:
        now = time.monotonic()
        with self._lock:
            if (
                self._latest_pose is not None
                and (now - self._last_pose_emit_monotonic) < self._min_pose_period_sec
            ):
                return False
            self._last_pose_emit_monotonic = now
            pose_payload = {
                "x": round(float(x), 4),
                "y": round(float(y), 4),
                "yaw": round(float(yaw), 4),
                "covariance_xy": round(float(covariance_xy), 6),
                "timestamp": float(timestamp if timestamp is not None else time.time()),
            }
            self._latest_pose = pose_payload
        self._broadcast({"type": "pose", "data": pose_payload})
        return True

    def update_path(self, points: list[dict[str, float]]) -> None:
        downsampled = _downsample_path(points, max_points=120)
        with self._lock:
            self._latest_path = downsampled
        self._broadcast({"type": "path", "data": downsampled})

    def update_map(self, map_payload: dict[str, Any]) -> None:
        with self._lock:
            self._map_payload = dict(map_payload)
            meta = self._extract_map_meta(self._map_payload)
        if meta is not None:
            self._broadcast({"type": "map_meta", "data": meta})

    @staticmethod
    def _extract_map_meta(map_payload: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
        if map_payload is None:
            return None
        return {
            "width": map_payload["width"],
            "height": map_payload["height"],
            "resolution": map_payload["resolution"],
            "origin": map_payload["origin"],
            "source": map_payload.get("source", "unknown"),
        }

    def get_health(self, ros_connected_override: Optional[bool] = None) -> dict[str, Any]:
        with self._lock:
            ros_up = (
                ros_connected_override
                if ros_connected_override is not None
                else self._ros_connected
            )
            age_sec: Optional[float] = (
                round(time.monotonic() - self._last_status_monotonic, 2)
                if self._last_status_monotonic is not None
                else None
            )
            orchestrator_active = (
                ros_up
                and age_sec is not None
                and age_sec <= 5.0
            )
            return {
                "bridge_connected": True,
                "ros_connected": ros_up,
                "orchestrator_connected": orchestrator_active,
                "last_status_age_sec": age_sec,
                "pose_available": self._latest_pose is not None,
                "map_available": self._map_payload is not None,
                "buffered_events": len(self._events),
            }

    def get_config(self) -> dict[str, Any]:
        lm = self.location_manager
        return {
            "locations": {
                name: pose.to_dict() for name, pose in lm.locations.items()
            },
            "tables": lm.get_table_names(),
            "kitchen_timeout_sec": lm.kitchen_timeout_sec,
            "table_timeout_sec": lm.table_timeout_sec,
            "max_nav_retries": lm.max_nav_retries,
        }

    def get_map(self) -> Optional[dict[str, Any]]:
        with self._lock:
            return dict(self._map_payload) if self._map_payload is not None else None

    def get_status(self) -> Optional[dict[str, Any]]:
        with self._lock:
            return dict(self._latest_status) if self._latest_status is not None else None

    def get_events(self, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._events)
        if limit > 0 and len(items) > limit:
            return items[-limit:]
        return items

    def get_snapshot(self, ros_connected_override: Optional[bool] = None) -> dict[str, Any]:
        with self._lock:
            ros_up = (
                ros_connected_override
                if ros_connected_override is not None
                else self._ros_connected
            )
            age_sec = (
                time.monotonic() - self._last_status_monotonic
                if self._last_status_monotonic is not None
                else None
            )
            return {
                "status": (
                    dict(self._latest_status)
                    if self._latest_status is not None
                    else None
                ),
                "events": list(self._events),
                "pose": (
                    dict(self._latest_pose)
                    if self._latest_pose is not None
                    else None
                ),
                "path": list(self._latest_path),
                "map_meta": self._extract_map_meta(self._map_payload),
                "bridge_connected": True,
                "ros_connected": ros_up,
                "orchestrator_connected": (
                    ros_up and age_sec is not None and age_sec <= 5.0
                ),
            }

    def register_ws(
        self, loop: asyncio.AbstractEventLoop
    ) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=64)
        with self._lock:
            self._subscribers[queue] = loop
        return queue

    def unregister_ws(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        with self._lock:
            self._subscribers.pop(queue, None)

    def _broadcast(self, message: dict[str, Any]) -> None:
        with self._lock:
            targets = list(self._subscribers.items())
        for queue, loop in targets:
            try:
                if not loop.is_closed():
                    loop.call_soon_threadsafe(self._enqueue_drop_oldest, queue, message)
            except RuntimeError:
                pass

    @staticmethod
    def _enqueue_drop_oldest(
        queue: asyncio.Queue[dict[str, Any]], message: dict[str, Any]
    ) -> None:
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            queue.put_nowait(message)
        except asyncio.QueueFull:
            pass


class ButlerWebBridgeROSNode:
    """Dedicated rclpy node running in a background thread to feed BridgeState."""

    def __init__(
        self,
        state: BridgeState,
        *,
        submit_topic: str = "/butler/orders/submit",
        confirm_topic: str = "/butler/orders/confirm",
        cancel_topic: str = "/butler/orders/cancel",
        recover_topic: str = "/butler/orders/recover",
        status_topic: str = "/butler/status",
        events_topic: str = "/butler/events",
        amcl_pose_topic: str = "/amcl_pose",
        plan_topic: str = "/plan",
        map_topic: str = "/map",
    ) -> None:
        import rclpy
        from rclpy.executors import SingleThreadedExecutor
        from rclpy.node import Node
        from rclpy.qos import (
            DurabilityPolicy,
            HistoryPolicy,
            QoSProfile,
            ReliabilityPolicy,
        )
        from geometry_msgs.msg import PoseWithCovarianceStamped
        from nav_msgs.msg import OccupancyGrid, Path as NavPath
        from std_msgs.msg import String

        self._rclpy = rclpy
        self._string_cls = String
        self._state = state
        self._stopped = threading.Event()

        if not rclpy.ok():
            rclpy.init()

        self._node = Node("butler_web_bridge")
        self._publishers = {
            "submit": self._node.create_publisher(String, submit_topic, 10),
            "confirm": self._node.create_publisher(String, confirm_topic, 10),
            "cancel": self._node.create_publisher(String, cancel_topic, 10),
            "recover": self._node.create_publisher(String, recover_topic, 10),
        }

        self._node.create_subscription(String, status_topic, self._on_status, 10)
        self._node.create_subscription(String, events_topic, self._on_event, 50)
        self._node.create_subscription(
            PoseWithCovarianceStamped, amcl_pose_topic, self._on_amcl_pose, 10
        )
        self._node.create_subscription(NavPath, plan_topic, self._on_plan, 5)

        map_qos = QoSProfile(
            depth=1,
            history=HistoryPolicy.KEEP_LAST,
            durability=DurabilityPolicy.TRANSIENT_LOCAL,
            reliability=ReliabilityPolicy.RELIABLE,
        )
        self._node.create_subscription(OccupancyGrid, map_topic, self._on_map, map_qos)

        self._executor = SingleThreadedExecutor()
        self._executor.add_node(self._node)
        self._thread = threading.Thread(
            target=self._spin_loop, name="butler_web_bridge_ros", daemon=True
        )
        self._state.set_ros_connected(True)
        self._thread.start()

    def is_connected(self) -> bool:
        return not self._stopped.is_set() and bool(self._rclpy.ok())

    def publish_command(self, channel: str, payload_json: str) -> None:
        if not self.is_connected():
            raise RuntimeError("ROS 2 bridge node is disconnected")
        pub = self._publishers[channel]
        msg = self._string_cls()
        msg.data = payload_json
        pub.publish(msg)

    def _spin_loop(self) -> None:
        try:
            while not self._stopped.is_set() and self._rclpy.ok():
                self._executor.spin_once(timeout_sec=0.1)
        except Exception:
            pass
        finally:
            self._state.set_ros_connected(False)

    def shutdown(self) -> None:
        self._stopped.set()
        self._state.set_ros_connected(False)
        if hasattr(self, "_thread") and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        try:
            self._executor.remove_node(self._node)
            self._node.destroy_node()
        except Exception:
            pass

    def _on_status(self, msg: Any) -> None:
        try:
            data = json.loads(msg.data)
            if isinstance(data, dict):
                self._state.update_status(data)
        except json.JSONDecodeError:
            pass

    def _on_event(self, msg: Any) -> None:
        try:
            data = json.loads(msg.data)
            if isinstance(data, dict):
                self._state.append_event(data)
        except json.JSONDecodeError:
            pass

    def _on_amcl_pose(self, msg: Any) -> None:
        pose = msg.pose.pose
        ori = pose.orientation
        cov = msg.pose.covariance
        yaw = _quaternion_to_yaw(ori.x, ori.y, ori.z, ori.w)
        cov_xy = float(cov[0] + cov[7]) if len(cov) >= 8 else 0.0
        self._state.update_pose(
            x=float(pose.position.x),
            y=float(pose.position.y),
            yaw=yaw,
            covariance_xy=cov_xy,
            timestamp=time.time(),
        )

    def _on_plan(self, msg: Any) -> None:
        points = [
            {
                "x": round(float(ps.pose.position.x), 4),
                "y": round(float(ps.pose.position.y), 4),
            }
            for ps in msg.poses
        ]
        self._state.update_path(points)

    def _on_map(self, msg: Any) -> None:
        info = msg.info
        width = int(info.width)
        height = int(info.height)
        if width <= 0 or height <= 0 or len(msg.data) != width * height:
            return
        q = info.origin.orientation
        origin_yaw = _quaternion_to_yaw(q.x, q.y, q.z, q.w)
        image_base64 = occupancy_grid_values_to_png_base64(
            width, height, list(msg.data)
        )
        self._state.update_map(
            {
                "width": width,
                "height": height,
                "resolution": float(info.resolution),
                "origin": [
                    float(info.origin.position.x),
                    float(info.origin.position.y),
                    float(origin_yaw),
                ],
                "image_base64": image_base64,
                "source": "ros_topic",
            }
        )


def _validate_order_tables(location_manager: LocationManager, tables: list[str]) -> None:
    """Validate order tables against LocationManager without creating order state."""
    OrderQueueManager(location_manager)._validate_tables(tables)


_FAVICON_SVG = (
    "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'>"
    "<rect width='64' height='64' rx='14' fill='#231B16'/>"
    "<rect x='3' y='3' width='58' height='58' rx='12' fill='none' stroke='#B0893E' stroke-width='2.5'/>"
    "<text x='50%' y='56%' text-anchor='middle' font-family='sans-serif' font-weight='700' font-size='22' fill='#FAF7F2'>FDR</text>"
    "</svg>"
)


def create_app(
    state: BridgeState,
    ros_bridge: Optional[CommandPublisherProtocol] = None,
    *,
    dashboard_dir: Optional[Path] = None,
    audit_store: Optional[AuditStore] = None,
) -> FastAPI:
    """Build configured FastAPI application for REST, WebSocket, and dashboard assets."""
    owns_audit_store = False
    effective_audit_store = audit_store or state.audit_store
    if effective_audit_store is None:
        effective_audit_store = AuditStore(":memory:")
        state.audit_store = effective_audit_store
        owns_audit_store = True

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            shutdown_fn = getattr(ros_bridge, "shutdown", None)
            if callable(shutdown_fn):
                shutdown_fn()
            if owns_audit_store:
                effective_audit_store.close()

    app = FastAPI(
        title="French Door Robotics — Operations Bridge",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def _require_ros_connected() -> CommandPublisherProtocol:
        if ros_bridge is None or not ros_bridge.is_connected():
            raise HTTPException(
                status_code=503,
                detail="ROS 2 bridge node is disconnected; command cannot be published.",
            )
        return ros_bridge

    async def _read_raw_or_json(request: Request) -> tuple[str, Optional[dict[str, Any]]]:
        body_bytes = await request.body()
        raw_text = body_bytes.decode("utf-8", errors="replace").strip()
        if not raw_text:
            raise HTTPException(status_code=400, detail="Request body is empty")
        try:
            parsed_json = json.loads(raw_text)
        except json.JSONDecodeError:
            return raw_text, None
        if isinstance(parsed_json, dict) and isinstance(parsed_json.get("raw"), str):
            return parsed_json["raw"], None
        return raw_text, parsed_json if isinstance(parsed_json, dict) else None

    @app.get("/api/health")
    def api_health() -> dict[str, Any]:
        ros_up = ros_bridge is not None and ros_bridge.is_connected()
        return state.get_health(ros_connected_override=ros_up)

    @app.get("/api/config")
    def api_config() -> dict[str, Any]:
        return state.get_config()

    @app.get("/api/map")
    def api_map() -> JSONResponse:
        map_payload = state.get_map()
        if map_payload is None:
            raise HTTPException(
                status_code=503,
                detail="Occupancy map is unavailable (waiting for /map or static map file).",
            )
        return JSONResponse(content=map_payload)

    @app.get("/api/status")
    def api_status() -> dict[str, Any]:
        ros_up = ros_bridge is not None and ros_bridge.is_connected()
        return {
            "status": state.get_status(),
            "health": state.get_health(ros_connected_override=ros_up),
        }

    @app.get("/api/events")
    def api_events(limit: int = 200) -> dict[str, Any]:
        return {"events": state.get_events(limit=max(1, min(limit, 200)))}

    @app.post("/api/orders/submit", status_code=202)
    async def api_submit_order(request: Request) -> dict[str, Any]:
        raw_text, _ = await _read_raw_or_json(request)
        try:
            parsed = parse_order_submission_ex(raw_text)
            _validate_order_tables(state.location_manager, parsed.tables)
        except (ValueError, OrderQueueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        publisher = _require_ros_connected()
        outbound: dict[str, Any] = {"tables": parsed.tables}
        if parsed.order_id is not None:
            outbound["order_id"] = parsed.order_id
        if parsed.items_by_table is not None:
            outbound["items_by_table"] = parsed.items_by_table
        if parsed.require_confirmation is not None:
            outbound["require_confirmation"] = parsed.require_confirmation

        payload_json = json.dumps(outbound)
        try:
            publisher.publish_command("submit", payload_json)
        except Exception as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        return {"accepted": True, "topic": "/butler/orders/submit", "command": outbound}

    @app.post("/api/orders/confirm", status_code=202)
    async def api_confirm_order(request: Request) -> dict[str, Any]:
        raw_text, _ = await _read_raw_or_json(request)
        try:
            cmd = parse_confirm_payload(raw_text)
            if cmd.location is not None and not state.location_manager.has_location(
                cmd.location
            ):
                raise ValueError(f"Unknown confirmation location '{cmd.location}'")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        publisher = _require_ros_connected()
        outbound: dict[str, Any] = {}
        if cmd.location is not None:
            outbound["location"] = cmd.location
        if cmd.order_id is not None:
            outbound["order_id"] = cmd.order_id
        payload_json = json.dumps(outbound) if outbound else "confirm"

        try:
            publisher.publish_command("confirm", payload_json)
        except Exception as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        return {"accepted": True, "topic": "/butler/orders/confirm", "command": outbound or {"raw": "confirm"}}

    @app.post("/api/orders/cancel", status_code=202)
    async def api_cancel_order(request: Request) -> dict[str, Any]:
        raw_text, _ = await _read_raw_or_json(request)
        try:
            cmd = parse_cancel_payload(raw_text)
            if (
                cmd.scope.value == "table"
                and cmd.table_id is not None
                and not state.location_manager.is_delivery_table(cmd.table_id)
            ):
                raise ValueError(f"Unknown or non-table location '{cmd.table_id}'")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        publisher = _require_ros_connected()
        outbound: dict[str, Any] = {
            "scope": cmd.scope.value.upper(),
            "reason": cmd.reason,
        }
        if cmd.table_id is not None:
            outbound["table_id"] = cmd.table_id
        if cmd.order_id is not None:
            outbound["order_id"] = cmd.order_id

        try:
            publisher.publish_command("cancel", json.dumps(outbound))
        except Exception as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        return {"accepted": True, "topic": "/butler/orders/cancel", "command": outbound}

    @app.post("/api/orders/recover", status_code=202)
    async def api_recover_order(request: Request) -> dict[str, Any]:
        raw_text, _ = await _read_raw_or_json(request)
        try:
            cmd = parse_recover_payload(raw_text)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        publisher = _require_ros_connected()
        outbound = {"action": cmd.action, "reason": cmd.reason}
        try:
            publisher.publish_command("recover", json.dumps(outbound))
        except Exception as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        return {"accepted": True, "topic": "/butler/orders/recover", "command": outbound}

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> Response:
        return Response(content=_FAVICON_SVG, media_type="image/svg+xml")

    @app.get("/api/audit/orders")
    def api_audit_orders(limit: int = 50) -> dict[str, Any]:
        return {"orders": effective_audit_store.get_order_audits(limit=limit)}

    @app.get("/api/audit/analytics")
    def api_audit_analytics() -> dict[str, Any]:
        return effective_audit_store.get_analytics()

    @app.get("/api/audit/diagnostics")
    def api_audit_diagnostics() -> dict[str, Any]:
        ros_up = ros_bridge is not None and ros_bridge.is_connected()
        diag = effective_audit_store.get_diagnostics()
        return {
            "health": state.get_health(ros_connected_override=ros_up),
            **diag,
        }

    @app.get("/api/scenarios")
    def api_scenarios(limit: int = 50) -> dict[str, Any]:
        return {"scenarios": effective_audit_store.get_scenarios(limit=limit)}

    @app.post("/api/scenarios/record", status_code=201)
    async def api_scenarios_record(request: Request) -> dict[str, Any]:
        _, parsed_json = await _read_raw_or_json(request)
        if parsed_json is None:
            raise HTTPException(status_code=400, detail="JSON object required")
        run_group_id = (
            str(parsed_json["run_group_id"])
            if parsed_json.get("run_group_id") is not None
            else None
        )
        if "runs" in parsed_json:
            runs = parsed_json.get("runs")
            if not isinstance(runs, list) or not runs:
                raise HTTPException(
                    status_code=400, detail="'runs' must be a non-empty list"
                )
        else:
            runs = [parsed_json]

        try:
            saved = effective_audit_store.record_scenario_runs(
                runs, run_group_id=run_group_id
            )
        except (ValueError, TypeError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        state._broadcast({"type": "scenario_recorded", "data": saved})
        return {"recorded": len(saved), "scenarios": saved}

    @app.websocket("/ws/live")
    async def ws_live(websocket: WebSocket) -> None:
        await websocket.accept()
        loop = asyncio.get_running_loop()
        queue = state.register_ws(loop)
        try:
            ros_up = ros_bridge is not None and ros_bridge.is_connected()
            await websocket.send_json(
                {
                    "type": "snapshot",
                    "data": state.get_snapshot(ros_connected_override=ros_up),
                }
            )
            while True:
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=15.0)
                    await websocket.send_json(msg)
                except asyncio.TimeoutError:
                    ros_up = ros_bridge is not None and ros_bridge.is_connected()
                    await websocket.send_json(
                        {
                            "type": "heartbeat",
                            "data": state.get_health(ros_connected_override=ros_up),
                        }
                    )
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            state.unregister_ws(queue)

    # Serve pre-built React dashboard assets at '/' if available
    if dashboard_dir is not None and (dashboard_dir / "index.html").is_file():
        assets_dir = dashboard_dir / "assets"
        if assets_dir.is_dir():
            app.mount(
                "/assets",
                StaticFiles(directory=str(assets_dir)),
                name="dashboard_assets",
            )

        index_html = (dashboard_dir / "index.html").read_text(encoding="utf-8")

        @app.get("/", response_class=HTMLResponse)
        def serve_dashboard() -> HTMLResponse:
            return HTMLResponse(content=index_html)
    else:

        @app.get("/", response_class=HTMLResponse)
        def dashboard_placeholder() -> HTMLResponse:
            return HTMLResponse(
                status_code=200,
                content=(
                    "<html><body style='font-family:sans-serif;background:#FAF7F2;color:#1F1916;padding:32px'>"
                    "<h2>French Door Robotics — Operations Bridge Active</h2>"
                    "<p>Built React assets (<code>dashboard/dist/</code>) are not yet installed. "
                    "REST &amp; WebSocket endpoints remain active at <code>/api/health</code>, "
                    "<code>/api/status</code>, <code>/api/map</code>, and <code>/ws/live</code>.</p>"
                    "</body></html>"
                ),
            )

    return app


def main(argv: Optional[list[str]] = None) -> int:
    """CLI entry point for butler_web_bridge."""
    from rclpy.utilities import remove_ros_args

    cli_args = remove_ros_args(args=argv if argv is not None else sys.argv)
    parser = argparse.ArgumentParser(
        description="French Door Robotics FastAPI + WebSocket ROS 2 bridge."
    )
    parser.add_argument("--host", default="0.0.0.0", help="Bind host (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8080, help="HTTP/WS port (default: 8080)")
    parser.add_argument("--params-file", default=None, help="Path to butler_params.yaml")
    parser.add_argument("--map-yaml", default=None, help="Path to cafe_map.yaml")
    parser.add_argument("--dashboard-dir", default=None, help="Path to built React dist/")
    parser.add_argument(
        "--audit-db",
        default=str(default_audit_db_path()),
        help="Path to SQLite audit database file (outside workspace)",
    )
    parsed = parser.parse_args(cli_args[1:])

    params_path, map_path, dash_path = resolve_package_paths(
        params_file=parsed.params_file,
        map_yaml=parsed.map_yaml,
        dashboard_dir=parsed.dashboard_dir,
    )
    location_mgr = (
        LocationManager.from_yaml_safe(params_path)
        if params_path is not None
        else LocationManager.default()
    )
    static_map = load_static_map_payload(map_path) if map_path is not None else None
    audit_store = AuditStore(parsed.audit_db)
    bridge_state = BridgeState(
        location_manager=location_mgr,
        static_map_payload=static_map,
        audit_store=audit_store,
    )

    ros_node = ButlerWebBridgeROSNode(bridge_state)
    app = create_app(
        bridge_state,
        ros_node,
        dashboard_dir=dash_path,
        audit_store=audit_store,
    )

    try:
        uvicorn.run(app, host=parsed.host, port=parsed.port, log_level="info")
    finally:
        ros_node.shutdown()
        audit_store.close()
        try:
            import rclpy

            if rclpy.ok():
                rclpy.shutdown()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
