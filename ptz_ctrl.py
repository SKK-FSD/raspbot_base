"""2-axis PTZ servo controller with center calibration and hard 110-deg tilt safety clamp."""

from __future__ import annotations

import threading
from typing import Dict, Optional

from config_manager import ConfigManager, HARD_PAN_MAX, HARD_TILT_MAX
from hardware.driver_adapter import BaseDriver


class PTZController:
    """Manages Raspbot V2 Pan (id=1, 0..180) and Tilt (id=2, 0..110) servos."""

    def __init__(self, driver: BaseDriver, config_manager: ConfigManager) -> None:
        self.driver = driver
        self.config_manager = config_manager
        self._lock = threading.RLock()
        cfg = self.config_manager.get()["ptz"]
        self._pan: int = int(cfg["pan_center"])
        self._tilt: int = int(cfg["tilt_default"])

    def _clamp_pan(self, angle: int) -> int:
        cfg = self.config_manager.get()["ptz"]
        lo = max(0, int(cfg["pan_min"]))
        hi = min(HARD_PAN_MAX, int(cfg["pan_max"]))
        return max(lo, min(hi, int(angle)))

    def _clamp_tilt(self, angle: int) -> int:
        cfg = self.config_manager.get()["ptz"]
        lo = max(0, int(cfg["tilt_min"]))
        hi = min(HARD_TILT_MAX, int(cfg["tilt_max"]))
        return max(lo, min(hi, int(angle)))

    def set_angles(self, pan: Optional[int] = None, tilt: Optional[int] = None) -> Dict[str, int]:
        with self._lock:
            if pan is not None:
                self._pan = self._clamp_pan(pan)
                self.driver.set_servo(1, self._pan)
            if tilt is not None:
                self._tilt = self._clamp_tilt(tilt)
                self.driver.set_servo(2, self._tilt)
            return {"pan": self._pan, "tilt": self._tilt}

    def home(self) -> Dict[str, int]:
        cfg = self.config_manager.get()["ptz"]
        return self.set_angles(pan=int(cfg["pan_center"]), tilt=int(cfg["tilt_default"]))

    def save_current_as_center(self) -> Dict[str, int]:
        with self._lock:
            self.config_manager.update(
                {"ptz": {"pan_center": self._pan, "tilt_default": self._tilt}},
                persist=True,
            )
            return {"pan_center": self._pan, "tilt_default": self._tilt}

    def get_angles(self) -> Dict[str, int]:
        with self._lock:
            return {"pan": self._pan, "tilt": self._tilt}
