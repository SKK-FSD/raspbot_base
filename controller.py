"""Mecanum wheel motor controller with 3-stage speed presets, trim, deadzone, and clamping."""

from __future__ import annotations

import threading
import time
from typing import Dict, List, Tuple

from config_manager import ConfigManager
from hardware.driver_adapter import BaseDriver


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


class MotorController:
    """Converts normalized (vx, vy, wz) commands into calibrated 4-wheel PWM outputs.

    Sign convention:
      - vx > 0 : forward, vx < 0 : backward
      - vy > 0 : strafe right, vy < 0 : strafe left
      - wz > 0 : turn right (CW, matches joystick right), wz < 0 : turn left (CCW)
    Motor order:
      - 0: M1 (Front-Left), 1: M2 (Rear-Left), 2: M3 (Front-Right), 3: M4 (Rear-Right)
    """

    def __init__(self, driver: BaseDriver, config_manager: ConfigManager) -> None:
        self.driver = driver
        self.config_manager = config_manager
        self._lock = threading.RLock()
        self._last_cmd: Tuple[float, float, float] = (0.0, 0.0, 0.0)
        self._last_pwms: List[int] = [0, 0, 0, 0]

    def compute_pwms(self, vx: float, vy: float, wz: float) -> List[int]:
        """Compute calibrated [M1, M2, M3, M4] PWM values without sending to hardware."""
        cfg = self.config_manager.get()
        vx = _clamp(float(vx), -1.0, 1.0)
        vy = _clamp(float(vy), -1.0, 1.0) if cfg.get("allow_strafe", False) else 0.0
        wz = _clamp(float(wz), -1.0, 1.0)

        if abs(vx) < 1e-3 and abs(vy) < 1e-3 and abs(wz) < 1e-3:
            return [0, 0, 0, 0]
        preset_name = cfg["active_preset"]
        preset = cfg["speed_presets"][preset_name]
        max_lin = float(preset["max_linear_pwm"])
        steer_gain = float(preset["steering_gain"])

        global_max = int(cfg["global_max_pwm"])
        deadzone = int(cfg["deadzone_pwm"])
        trims = cfg["motor_trim"]
        inverts = cfg["motor_invert"]

        # Scale linear and angular components with preset-specific steering gain
        lin_x = vx * max_lin
        lin_y = vy * max_lin
        ang_z = wz * max_lin * steer_gain

        # Mecanum inverse kinematics: [FL, RL, FR, RR]
        raw = [
            lin_x + lin_y + ang_z,
            lin_x - lin_y + ang_z,
            lin_x - lin_y - ang_z,
            lin_x + lin_y - ang_z,
        ]

        # Proportional saturation to preserve turning ratio within preset cap
        peak = max(abs(x) for x in raw)
        cap = min(max_lin, float(global_max))
        if peak > cap and peak > 0:
            scale = cap / peak
            raw = [x * scale for x in raw]

        out: List[int] = []
        for i, val in enumerate(raw):
            trimmed = val * float(trims[i])
            if abs(trimmed) < 1e-3:
                pwm = 0
            else:
                sign = 1 if trimmed > 0 else -1
                mag = abs(trimmed)
                if deadzone > 0 and mag < deadzone:
                    mag = float(deadzone)
                pwm = int(round(_clamp(mag, 0.0, float(global_max)))) * sign
            pwm *= int(inverts[i])
            pwm = int(_clamp(pwm, -global_max, global_max))
            out.append(pwm)

        return out

    def drive(self, vx: float, vy: float, wz: float) -> List[int]:
        """Apply (vx, vy, wz) command to hardware."""
        eff_vy = vy if self.config_manager.get().get("allow_strafe", False) else 0.0
        pwms = self.compute_pwms(vx, eff_vy, wz)
        with self._lock:
            self._last_cmd = (vx, eff_vy, wz)
            self._last_pwms = pwms
            self.driver.set_all_motors(pwms)
        return list(pwms)

    def stop_all(self) -> None:
        """Immediately stop all 4 motors."""
        with self._lock:
            self._last_cmd = (0.0, 0.0, 0.0)
            self._last_pwms = [0, 0, 0, 0]
            self.driver.stop_all_motors()

    def test_single_motor(self, motor_id: int, pwm: int = 55, duration_sec: float = 0.5) -> Dict[str, int]:
        """Spin a single motor briefly for Day-1 wiring/direction verification."""
        if motor_id not in (0, 1, 2, 3):
            raise ValueError("motor_id must be 0..3")
        cfg = self.config_manager.get()
        global_max = int(cfg["global_max_pwm"])
        invert = int(cfg["motor_invert"][motor_id])
        safe_pwm = int(_clamp(abs(int(pwm)), 20, min(100, global_max))) * invert
        safe_dur = _clamp(float(duration_sec), 0.1, 1.5)

        pwms = [0, 0, 0, 0]
        pwms[motor_id] = safe_pwm
        try:
            with self._lock:
                self._last_pwms = pwms
                self.driver.set_all_motors(pwms)
            time.sleep(safe_dur)
        finally:
            self.stop_all()
        return {"motor_id": motor_id, "applied_pwm": safe_pwm}

    def get_status(self) -> Dict[str, object]:
        with self._lock:
            return {
                "last_cmd": {
                    "vx": round(self._last_cmd[0], 3),
                    "vy": round(self._last_cmd[1], 3),
                    "wz": round(self._last_cmd[2], 3),
                },
                "pwms": list(self._last_pwms),
            }
