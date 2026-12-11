"""YAML configuration loader and validator for named locations and timeouts."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Mapping, Optional

import yaml

from french_door_butler.models import Pose2D


class LocationConfigError(ValueError):
    """Raised when location or timeout configuration is invalid."""


class UnknownLocationError(KeyError):
    """Raised when a requested location name is not configured."""


DEFAULT_KITCHEN_TIMEOUT_SEC: float = 15.0
DEFAULT_TABLE_TIMEOUT_SEC: float = 15.0
DEFAULT_MAX_NAV_RETRIES: int = 2
REQUIRED_LOCATIONS: tuple[str, ...] = (
    "home",
    "kitchen",
    "table1",
    "table2",
    "table3",
)

DEFAULT_LOCATIONS: dict[str, Pose2D] = {
    "home": Pose2D(0.0, 0.0, 0.0),
    "kitchen": Pose2D(2.0, 2.0, 1.5708),
    "table1": Pose2D(5.2, 2.4, 0.0),
    "table2": Pose2D(5.2, 0.0, 0.0),
    "table3": Pose2D(5.2, -2.4, 0.0),
}


def _validate_positive_float(name: str, value: Any) -> float:
    """Validate that value is a strictly positive finite float (not bool)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LocationConfigError(
            f"{name} must be a positive number, got {type(value).__name__}"
        )
    numeric = float(value)
    if not math.isfinite(numeric) or numeric <= 0.0:
        raise LocationConfigError(f"{name} must be > 0 and finite, got {value}")
    return numeric


def _validate_non_negative_int(name: str, value: Any) -> int:
    """Validate that value is a non-negative integer (not bool)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise LocationConfigError(
            f"{name} must be a non-negative integer, got {type(value).__name__}"
        )
    if value < 0:
        raise LocationConfigError(f"{name} must be >= 0, got {value}")
    return value


def _unwrap_params_mapping(raw: Any) -> Mapping[str, Any]:
    """Extract parameter dictionary from either plain YAML or ROS 2 ros__parameters YAML."""
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise LocationConfigError(
            f"Configuration root must be a mapping, got {type(raw).__name__}"
        )

    if "locations" in raw or any(
        key in raw
        for key in ("kitchen_timeout_sec", "table_timeout_sec", "max_nav_retries")
    ):
        return raw

    if "ros__parameters" in raw:
        inner = raw["ros__parameters"]
        if not isinstance(inner, Mapping):
            raise LocationConfigError("ros__parameters must be a mapping")
        return inner

    # Check ROS 2 node-namespaced structure like {"/**": {"ros__parameters": {...}}}
    for node_block in raw.values():
        if isinstance(node_block, Mapping) and "ros__parameters" in node_block:
            inner = node_block["ros__parameters"]
            if not isinstance(inner, Mapping):
                raise LocationConfigError("ros__parameters must be a mapping")
            return inner

    return raw


def _parse_pose(name: str, raw_pose: Any) -> Pose2D:
    """Parse and validate a single named pose mapping."""
    if not isinstance(raw_pose, Mapping):
        raise LocationConfigError(
            f"Location '{name}' must be a mapping with x, y, yaw, got {type(raw_pose).__name__}"
        )
    for required_axis in ("x", "y"):
        if required_axis not in raw_pose:
            raise LocationConfigError(
                f"Location '{name}' is missing required coordinate '{required_axis}'"
            )
    try:
        return Pose2D(
            x=raw_pose["x"],
            y=raw_pose["y"],
            yaw=raw_pose.get("yaw", 0.0),
        )
    except ValueError as exc:
        raise LocationConfigError(f"Invalid pose for location '{name}': {exc}") from exc


class LocationManager:
    """Manages validated named locations, timeouts, and retry configuration."""

    def __init__(
        self,
        locations: Optional[Mapping[str, Pose2D]] = None,
        kitchen_timeout_sec: float = DEFAULT_KITCHEN_TIMEOUT_SEC,
        table_timeout_sec: float = DEFAULT_TABLE_TIMEOUT_SEC,
        max_nav_retries: int = DEFAULT_MAX_NAV_RETRIES,
        *,
        require_standard_locations: bool = True,
        warnings: Optional[list[str]] = None,
    ) -> None:
        self._kitchen_timeout_sec = _validate_positive_float(
            "kitchen_timeout_sec", kitchen_timeout_sec
        )
        self._table_timeout_sec = _validate_positive_float(
            "table_timeout_sec", table_timeout_sec
        )
        self._max_nav_retries = _validate_non_negative_int(
            "max_nav_retries", max_nav_retries
        )

        source_locations = (
            dict(DEFAULT_LOCATIONS) if locations is None else dict(locations)
        )
        if not source_locations:
            raise LocationConfigError("At least one location must be configured")

        normalized: dict[str, Pose2D] = {}
        for raw_name, pose in source_locations.items():
            name = str(raw_name).strip()
            if not name:
                raise LocationConfigError("Location name cannot be empty")
            if not isinstance(pose, Pose2D):
                raise LocationConfigError(
                    f"Location '{name}' must be a Pose2D instance"
                )
            normalized[name] = pose

        if require_standard_locations:
            missing = [loc for loc in REQUIRED_LOCATIONS if loc not in normalized]
            if missing:
                raise LocationConfigError(
                    f"Missing required locations: {', '.join(missing)}"
                )

        self._locations = normalized
        self.warnings: list[str] = list(warnings or [])

    @classmethod
    def default(cls) -> LocationManager:
        """Create a LocationManager populated with safe default poses and timeouts."""
        return cls(
            locations=DEFAULT_LOCATIONS,
            kitchen_timeout_sec=DEFAULT_KITCHEN_TIMEOUT_SEC,
            table_timeout_sec=DEFAULT_TABLE_TIMEOUT_SEC,
            max_nav_retries=DEFAULT_MAX_NAV_RETRIES,
        )

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        *,
        fill_missing_defaults: bool = False,
        require_standard_locations: bool = True,
    ) -> LocationManager:
        """Load and validate configuration from a dictionary."""
        params = _unwrap_params_mapping(data)
        warnings: list[str] = []

        if "kitchen_timeout_sec" in params:
            kitchen_timeout = params["kitchen_timeout_sec"]
        else:
            kitchen_timeout = DEFAULT_KITCHEN_TIMEOUT_SEC
            warnings.append(
                f"kitchen_timeout_sec missing; using default {DEFAULT_KITCHEN_TIMEOUT_SEC}s"
            )

        if "table_timeout_sec" in params:
            table_timeout = params["table_timeout_sec"]
        else:
            table_timeout = DEFAULT_TABLE_TIMEOUT_SEC
            warnings.append(
                f"table_timeout_sec missing; using default {DEFAULT_TABLE_TIMEOUT_SEC}s"
            )

        if "max_nav_retries" in params:
            max_retries = params["max_nav_retries"]
        else:
            max_retries = DEFAULT_MAX_NAV_RETRIES
            warnings.append(
                f"max_nav_retries missing; using default {DEFAULT_MAX_NAV_RETRIES}"
            )

        raw_locations = params.get("locations")
        parsed_locations: dict[str, Pose2D] = {}

        if raw_locations is None:
            if not fill_missing_defaults:
                raise LocationConfigError("Configuration is missing 'locations' section")
            parsed_locations = dict(DEFAULT_LOCATIONS)
            warnings.append("locations section missing; using default locations")
        else:
            if not isinstance(raw_locations, Mapping):
                raise LocationConfigError(
                    f"'locations' must be a mapping, got {type(raw_locations).__name__}"
                )
            for raw_name, raw_pose in raw_locations.items():
                name = str(raw_name).strip()
                if not name:
                    raise LocationConfigError("Location name cannot be empty")
                parsed_locations[name] = _parse_pose(name, raw_pose)

            if fill_missing_defaults:
                for req_name in REQUIRED_LOCATIONS:
                    if req_name not in parsed_locations:
                        parsed_locations[req_name] = DEFAULT_LOCATIONS[req_name]
                        warnings.append(
                            f"Required location '{req_name}' missing; using default pose"
                        )

        return cls(
            locations=parsed_locations,
            kitchen_timeout_sec=kitchen_timeout,
            table_timeout_sec=table_timeout,
            max_nav_retries=max_retries,
            require_standard_locations=require_standard_locations,
            warnings=warnings,
        )

    @classmethod
    def from_yaml(
        cls,
        yaml_path: str | Path,
        *,
        fill_missing_defaults: bool = False,
        require_standard_locations: bool = True,
    ) -> LocationManager:
        """Load and validate locations and timeouts from a YAML file."""
        path = Path(yaml_path)
        if not path.is_file():
            raise FileNotFoundError(f"Configuration YAML not found: {path}")

        try:
            content = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise LocationConfigError(f"Failed to parse YAML '{path}': {exc}") from exc

        return cls.from_dict(
            content or {},
            fill_missing_defaults=fill_missing_defaults,
            require_standard_locations=require_standard_locations,
        )

    @classmethod
    def from_yaml_safe(cls, yaml_path: str | Path) -> LocationManager:
        """Load from YAML, falling back to safe defaults if the file is missing or invalid."""
        try:
            return cls.from_yaml(yaml_path, fill_missing_defaults=True)
        except (OSError, LocationConfigError) as exc:
            fallback = cls.default()
            fallback.warnings.append(
                f"Failed to load '{yaml_path}' ({exc}); using safe defaults"
            )
            return fallback

    @property
    def kitchen_timeout_sec(self) -> float:
        """Return configured kitchen confirmation timeout in seconds."""
        return self._kitchen_timeout_sec

    @property
    def table_timeout_sec(self) -> float:
        """Return configured table confirmation timeout in seconds."""
        return self._table_timeout_sec

    @property
    def max_nav_retries(self) -> int:
        """Return configured maximum navigation retry count."""
        return self._max_nav_retries

    @property
    def locations(self) -> dict[str, Pose2D]:
        """Return a shallow copy of configured locations."""
        return dict(self._locations)

    def has_location(self, name: str) -> bool:
        """Return True if location name is configured."""
        return name.strip() in self._locations

    def get_pose(self, name: str) -> Pose2D:
        """Return Pose2D for a configured location, raising UnknownLocationError if missing."""
        key = name.strip()
        if key not in self._locations:
            raise UnknownLocationError(f"Unknown location '{name}'")
        return self._locations[key]

    def list_locations(self) -> list[str]:
        """Return all configured location names."""
        return list(self._locations.keys())

    def get_table_names(self) -> list[str]:
        """Return configured delivery table names (excluding home and kitchen)."""
        return [
            name
            for name in self._locations
            if name not in {"home", "kitchen"}
        ]

    def is_delivery_table(self, name: str) -> bool:
        """Return True if name is a valid delivery table location."""
        key = name.strip()
        return key in self._locations and key not in {"home", "kitchen"}
