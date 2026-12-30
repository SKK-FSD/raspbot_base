"""Status indicator manager: maps normalized speed (%) & PWM to RGB LED bar and OLED screen."""

from __future__ import annotations

import threading
import time
from typing import Dict, List, Tuple

from config_manager import ConfigManager
from controller import MotorController
from hardware.driver_adapter import BaseDriver
from state_machine import StateMachine

# Base RGB color per State Machine mode
MODE_COLORS: Dict[str, Tuple[int, int, int]] = {
    "NORMAL": (56, 189, 248),     # Cyan-Blue
    "PAUSED": (245, 158, 11),     # Amber/Yellow
    "AUTO_RULE": (168, 85, 247),  # Purple
    "AUTO_E2E": (251, 146, 60),   # Orange
    "ESTOP": (239, 68, 68),       # Red
}

NUM_LED_BAR_SEGMENTS = 8


def compute_speed_pct(pwms: List[int], global_max_pwm: int) -> Tuple[int, int]:
    """Return (abs_speed_pct 0..100, signed_avg_pct -100..100) from actual commanded PWMs."""
    if not pwms:
        return 0, 0
    denom = max(1, int(global_max_pwm))
    avg_signed = sum(pwms) / len(pwms)
    peak_abs = max(abs(p) for p in pwms)
    abs_pct = int(round(min(100.0, (peak_abs / denom) * 100.0)))
    signed_pct = int(round(max(-100.0, min(100.0, (avg_signed / denom) * 100.0))))
    return abs_pct, signed_pct


class StatusIndicator:
    """Updates physical RGB LED strip, OLED display, and virtual UI indicator state."""

    def __init__(
        self,
        driver: BaseDriver,
        config_manager: ConfigManager,
        controller: MotorController,
        state_machine: StateMachine,
        ip_address: str = "127.0.0.1",
    ) -> None:
        self._driver = driver
        self._config_manager = config_manager
        self._controller = controller
        self._state_machine = state_machine
        self._ip_address = ip_address
        self._lock = threading.RLock()

        self._last_rgb: Tuple[int, int, int] = (0, 0, 0)
        self._last_oled: List[str] = []
        self._last_speed_pct: int = 0
        self._last_signed_pct: int = 0
        self._last_lit_segments: int = 0
        self._last_update_ts: float = 0.0

    def set_ip(self, ip_address: str) -> None:
        with self._lock:
            self._ip_address = ip_address

    def update(self, force: bool = False) -> Dict[str, object]:
        """Compute current speed %, RGB LED color/brightness, and OLED lines and push to hardware."""
        now = time.monotonic()
        if not force and (now - self._last_update_ts) < 0.08:
            return self.get_status()

        cfg = self._config_manager.get()
        global_max = int(cfg["global_max_pwm"])
        mode = self._state_machine.state.value
        motor_st = self._controller.get_status()
        pwms: List[int] = motor_st["pwms"]  # type: ignore[assignment]
        cmd = motor_st["last_cmd"]  # type: ignore[assignment]

        speed_pct, signed_pct = compute_speed_pct(pwms, global_max)
        base_r, base_g, base_b = MODE_COLORS.get(mode, (56, 189, 248))

        # Scale LED brightness: idle keeps 20% dim mode glow; higher speed ramps up to 100%
        if mode == "ESTOP":
            brightness = 1.0
            lit_segments = NUM_LED_BAR_SEGMENTS
        elif mode == "PAUSED":
            brightness = 0.35
            lit_segments = 2
        else:
            brightness = 0.18 + 0.82 * (speed_pct / 100.0)
            lit_segments = max(1, int(round((speed_pct / 100.0) * NUM_LED_BAR_SEGMENTS))) if speed_pct > 0 else 1

        rgb = (
            int(round(base_r * brightness)),
            int(round(base_g * brightness)),
            int(round(base_b * brightness)),
        )

        # Build compact 4-line OLED readout (max ~21 chars/line)
        oled_lines = [
            f"IP {self._ip_address}",
            f"{mode[:9]:9s} SPD {speed_pct:3d}%",
            f"vx {cmd['vx']:+.2f} wz {cmd['wz']:+.2f}",
            f"M:{pwms[0]:+4d} {pwms[1]:+4d} {pwms[2]:+4d} {pwms[3]:+4d}",
        ]

        with self._lock:
            rgb_changed = rgb != self._last_rgb
            oled_changed = oled_lines != self._last_oled
            self._last_rgb = rgb
            self._last_oled = oled_lines
            self._last_speed_pct = speed_pct
            self._last_signed_pct = signed_pct
            self._last_lit_segments = lit_segments
            self._last_update_ts = now

        if force or rgb_changed:
            self._driver.set_rgb_color(*rgb)
        if force or oled_changed:
            self._driver.set_oled_lines(oled_lines)

        return self.get_status()

    def get_status(self) -> Dict[str, object]:
        with self._lock:
            return {
                "speed_pct": self._last_speed_pct,
                "signed_speed_pct": self._last_signed_pct,
                "rgb": list(self._last_rgb),
                "rgb_hex": f"#{self._last_rgb[0]:02x}{self._last_rgb[1]:02x}{self._last_rgb[2]:02x}",
                "led_segments": NUM_LED_BAR_SEGMENTS,
                "led_lit": self._last_lit_segments,
                "oled_lines": list(self._last_oled),
            }
