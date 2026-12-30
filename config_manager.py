"""Thread-safe configuration manager with validation and atomic persistence."""

from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict

HARD_TILT_MAX = 110
HARD_PAN_MAX = 180
HARD_PWM_MAX = 255

DEFAULT_CONFIG: Dict[str, Any] = {
    "active_preset": "low",
    "allow_strafe": False,
    "speed_presets": {
        "low": {"label": "저속 (정밀/튜닝)", "max_linear_pwm": 65, "steering_gain": 0.95},
        "mid": {"label": "중속 (기본 주행)", "max_linear_pwm": 105, "steering_gain": 0.72},
        "high": {"label": "고속 (테스트)", "max_linear_pwm": 150, "steering_gain": 0.55},
    },
    "motor_invert": [1, 1, 1, 1],
    "motor_trim": [1.0, 1.0, 1.0, 1.0],
    "deadzone_pwm": 20,
    "global_max_pwm": 180,
    "ptz": {
        "pan_center": 90,
        "tilt_default": 45,
        "pan_min": 0,
        "pan_max": 180,
        "tilt_min": 0,
        "tilt_max": 110,
    },
    "safety": {
        "watchdog_timeout_sec": 0.4,
        "gesture_confirm_frames": 4,
        "enable_gpio_key1": True,
    },
    "camera": {
        "width": 640,
        "height": 480,
        "fps": 20,
        "show_guideline": True,
    },
}


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    result = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = copy.deepcopy(v)
    return result


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def validate_config(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Merge with defaults and enforce hardware safety bounds."""
    cfg = _deep_merge(DEFAULT_CONFIG, raw or {})

    if cfg.get("active_preset") not in ("low", "mid", "high"):
        cfg["active_preset"] = "low"

    cfg["global_max_pwm"] = int(_clamp(int(cfg.get("global_max_pwm", 180)), 30, HARD_PWM_MAX))
    cfg["deadzone_pwm"] = int(_clamp(int(cfg.get("deadzone_pwm", 20)), 0, 80))
    cfg["allow_strafe"] = bool(cfg.get("allow_strafe", False))

    # Presets validation
    presets = cfg.get("speed_presets", {})
    for key in ("low", "mid", "high"):
        p = presets.get(key, DEFAULT_CONFIG["speed_presets"][key])
        p["max_linear_pwm"] = int(_clamp(int(p.get("max_linear_pwm", 80)), 15, HARD_PWM_MAX))
        p["steering_gain"] = round(float(_clamp(float(p.get("steering_gain", 0.75)), 0.1, 2.0)), 3)
        p["label"] = str(p.get("label", DEFAULT_CONFIG["speed_presets"][key]["label"]))
        presets[key] = p
    cfg["speed_presets"] = presets

    # 4-motor invert & trim
    invert = list(cfg.get("motor_invert", [1, 1, 1, 1]))
    invert = (invert + [1, 1, 1, 1])[:4]
    cfg["motor_invert"] = [-1 if int(x) < 0 else 1 for x in invert]

    trim = list(cfg.get("motor_trim", [1.0, 1.0, 1.0, 1.0]))
    trim = (trim + [1.0, 1.0, 1.0, 1.0])[:4]
    cfg["motor_trim"] = [round(float(_clamp(float(x), 0.5, 1.5)), 3) for x in trim]

    # PTZ safety bounds (Tilt hard-capped at 110 deg)
    ptz = cfg["ptz"]
    ptz["pan_min"] = int(_clamp(int(ptz.get("pan_min", 0)), 0, HARD_PAN_MAX))
    ptz["pan_max"] = int(_clamp(int(ptz.get("pan_max", HARD_PAN_MAX)), ptz["pan_min"], HARD_PAN_MAX))
    ptz["pan_center"] = int(_clamp(int(ptz.get("pan_center", 90)), ptz["pan_min"], ptz["pan_max"]))

    ptz["tilt_min"] = int(_clamp(int(ptz.get("tilt_min", 0)), 0, HARD_TILT_MAX))
    ptz["tilt_max"] = int(_clamp(int(ptz.get("tilt_max", HARD_TILT_MAX)), ptz["tilt_min"], HARD_TILT_MAX))
    ptz["tilt_default"] = int(_clamp(int(ptz.get("tilt_default", 45)), ptz["tilt_min"], ptz["tilt_max"]))

    # Safety
    safety = cfg["safety"]
    safety["watchdog_timeout_sec"] = round(
        float(_clamp(float(safety.get("watchdog_timeout_sec", 0.4)), 0.15, 2.0)), 3
    )
    safety["gesture_confirm_frames"] = int(_clamp(int(safety.get("gesture_confirm_frames", 4)), 1, 15))
    safety["enable_gpio_key1"] = bool(safety.get("enable_gpio_key1", True))

    # Camera
    cam = cfg["camera"]
    cam["width"] = int(_clamp(int(cam.get("width", 640)), 160, 1280))
    cam["height"] = int(_clamp(int(cam.get("height", 480)), 120, 720))
    cam["fps"] = int(_clamp(int(cam.get("fps", 20)), 5, 30))
    cam["show_guideline"] = bool(cam.get("show_guideline", True))

    return cfg


class ConfigManager:
    """Loads, updates, validates, and atomically saves config.json."""

    def __init__(self, config_path: Path | str):
        self.path = Path(config_path)
        self._lock = threading.RLock()
        self._config: Dict[str, Any] = self._load_from_disk()

    def _load_from_disk(self) -> Dict[str, Any]:
        if self.path.exists():
            try:
                with self.path.open("r", encoding="utf-8") as f:
                    data = json.load(f)
                return validate_config(data)
            except (json.JSONDecodeError, OSError):
                return copy.deepcopy(DEFAULT_CONFIG)
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        self._atomic_write(cfg)
        return cfg

    def _atomic_write(self, data: Dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix=".config_", suffix=".tmp", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self.path)
        except Exception:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise

    def get(self) -> Dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._config)

    def update(self, patch: Dict[str, Any], persist: bool = False) -> Dict[str, Any]:
        with self._lock:
            merged = _deep_merge(self._config, patch)
            validated = validate_config(merged)
            self._config = validated
            if persist:
                self._atomic_write(validated)
            return copy.deepcopy(self._config)

    def save(self) -> Dict[str, Any]:
        with self._lock:
            self._atomic_write(self._config)
            return copy.deepcopy(self._config)

    def reset(self, persist: bool = True) -> Dict[str, Any]:
        with self._lock:
            self._config = copy.deepcopy(DEFAULT_CONFIG)
            if persist:
                self._atomic_write(self._config)
            return copy.deepcopy(self._config)
