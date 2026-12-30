"""Hardware driver adapter for Yahboom Raspbot V2 (Raspbot_Lib) + MockDriver."""

from __future__ import annotations

import abc
import logging
import sys
import threading
import time
from typing import Callable, List, Optional, Tuple

logger = logging.getLogger(__name__)

# Common paths where Yahboom Raspbot_Lib may be installed on Raspberry Pi OS
DEFAULT_LIB_PATHS = [
    "/home/pi/Raspbot/raspbot",
    "/home/pi/software/Raspbot",
    "/home/pi/Raspbot_Lib",
]


class BaseDriver(abc.ABC):
    """Abstract interface for Raspbot V2 expansion board control."""

    @property
    @abc.abstractmethod
    def is_mock(self) -> bool:
        ...

    @abc.abstractmethod
    def set_motor(self, motor_id: int, speed: int) -> None:
        """Set single motor speed (-255..255) for motor_id 0..3."""

    @abc.abstractmethod
    def set_all_motors(self, speeds: List[int]) -> None:
        """Set all 4 motors [M1, M2, M3, M4]."""

    @abc.abstractmethod
    def stop_all_motors(self) -> None:
        """Force all 4 motors to PWM 0 immediately."""

    @abc.abstractmethod
    def set_servo(self, servo_id: int, angle: int) -> None:
        """Set PTZ servo angle (servo_id: 1=Pan, 2=Tilt)."""

    @abc.abstractmethod
    def set_rgb_color(self, r: int, g: int, b: int) -> None:
        """Set WS2812 RGB light strip color/brightness (0..255)."""

    @abc.abstractmethod
    def set_oled_lines(self, lines: List[str]) -> None:
        """Display up to 4 short status lines on OLED (0x3C)."""

    @abc.abstractmethod
    def beep(self, duration_sec: float = 0.08) -> None:
        """Short non-blocking or brief buzzer beep."""

    @abc.abstractmethod
    def get_last_motors(self) -> List[int]:
        ...

    @abc.abstractmethod
    def close(self) -> None:
        ...


class MockDriver(BaseDriver):
    """In-memory mock driver for PC development and automated testing."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._motors: List[int] = [0, 0, 0, 0]
        self._servos = {1: 90, 2: 45}
        self._rgb: Tuple[int, int, int] = (0, 0, 0)
        self._oled_lines: List[str] = []
        self.beep_count = 0
        self.stop_calls = 0

    @property
    def is_mock(self) -> bool:
        return True

    def set_motor(self, motor_id: int, speed: int) -> None:
        if motor_id not in (0, 1, 2, 3):
            raise ValueError(f"Invalid motor_id: {motor_id}")
        clamped = max(-255, min(255, int(speed)))
        with self._lock:
            self._motors[motor_id] = clamped

    def set_all_motors(self, speeds: List[int]) -> None:
        if len(speeds) != 4:
            raise ValueError("speeds must contain exactly 4 values")
        with self._lock:
            for i, s in enumerate(speeds):
                self._motors[i] = max(-255, min(255, int(s)))

    def stop_all_motors(self) -> None:
        with self._lock:
            self._motors = [0, 0, 0, 0]
            self.stop_calls += 1

    def set_servo(self, servo_id: int, angle: int) -> None:
        if servo_id not in (1, 2):
            raise ValueError(f"Invalid servo_id: {servo_id}")
        with self._lock:
            self._servos[servo_id] = int(angle)

    def set_rgb_color(self, r: int, g: int, b: int) -> None:
        with self._lock:
            self._rgb = (
                max(0, min(255, int(r))),
                max(0, min(255, int(g))),
                max(0, min(255, int(b))),
            )

    def set_oled_lines(self, lines: List[str]) -> None:
        with self._lock:
            self._oled_lines = [str(line)[:22] for line in lines[:4]]

    def beep(self, duration_sec: float = 0.08) -> None:
        with self._lock:
            self.beep_count += 1

    def get_last_motors(self) -> List[int]:
        with self._lock:
            return list(self._motors)

    def get_last_servos(self) -> dict[int, int]:
        with self._lock:
            return dict(self._servos)

    def get_last_rgb(self) -> Tuple[int, int, int]:
        with self._lock:
            return self._rgb

    def get_last_oled_lines(self) -> List[str]:
        with self._lock:
            return list(self._oled_lines)

    def close(self) -> None:
        self.stop_all_motors()
        self.set_rgb_color(0, 0, 0)


class RaspbotDriver(BaseDriver):
    """Real hardware driver wrapping Yahboom official Raspbot_Lib (I2C 0x2b)."""

    def __init__(self) -> None:
        for p in DEFAULT_LIB_PATHS:
            if p not in sys.path:
                sys.path.append(p)
        try:
            from Raspbot_Lib import Raspbot  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "Raspbot_Lib를 찾을 수 없습니다. Raspberry Pi 5에서 Yahboom 공식 드라이버를 설치하거나 "
                "`python3 main.py --mock`으로 가상 모드를 실행해 주세요."
            ) from exc

        self._lock = threading.RLock()
        self._bot = Raspbot()
        self._motors: List[int] = [0, 0, 0, 0]
        self._use_ctrl_muto = hasattr(self._bot, "Ctrl_Muto")
        self._oled = self._try_init_oled()
        logger.info(
            "RaspbotDriver initialized (Ctrl_Muto=%s, OLED=%s)",
            self._use_ctrl_muto,
            self._oled is not None,
        )

    def _try_init_oled(self):
        try:
            from yahboom_oled import Yahboom_OLED  # type: ignore

            oled = Yahboom_OLED()
            oled.begin()
            return oled
        except Exception:
            logger.debug("Optional yahboom_oled unavailable; OLED output disabled safely.")
            return None

    @property
    def is_mock(self) -> bool:
        return False

    def _write_motor_unlocked(self, motor_id: int, speed: int) -> None:
        clamped = max(-255, min(255, int(speed)))
        if self._use_ctrl_muto:
            self._bot.Ctrl_Muto(motor_id, clamped)
        else:
            direction = 0 if clamped >= 0 else 1
            self._bot.Ctrl_Car(motor_id, direction, abs(clamped))
        self._motors[motor_id] = clamped

    def set_motor(self, motor_id: int, speed: int) -> None:
        if motor_id not in (0, 1, 2, 3):
            raise ValueError(f"Invalid motor_id: {motor_id}")
        with self._lock:
            self._write_motor_unlocked(motor_id, speed)

    def set_all_motors(self, speeds: List[int]) -> None:
        if len(speeds) != 4:
            raise ValueError("speeds must contain exactly 4 values")
        with self._lock:
            for i, s in enumerate(speeds):
                self._write_motor_unlocked(i, s)

    def stop_all_motors(self) -> None:
        with self._lock:
            for i in range(4):
                try:
                    self._write_motor_unlocked(i, 0)
                except Exception as exc:  # pragma: no cover
                    logger.error("Failed stopping motor %d: %s", i, exc)

    def set_servo(self, servo_id: int, angle: int) -> None:
        if servo_id not in (1, 2):
            raise ValueError(f"Invalid servo_id: {servo_id}")
        with self._lock:
            self._bot.Ctrl_Servo(servo_id, int(angle))

    def set_rgb_color(self, r: int, g: int, b: int) -> None:
        r_c = max(0, min(255, int(r)))
        g_c = max(0, min(255, int(g)))
        b_c = max(0, min(255, int(b)))
        with self._lock:
            try:
                if hasattr(self._bot, "Ctrl_WQ2812_brightness_ALL"):
                    self._bot.Ctrl_WQ2812_brightness_ALL(r_c, g_c, b_c)
            except Exception as exc:  # pragma: no cover
                logger.debug("RGB LED update skipped: %s", exc)

    def set_oled_lines(self, lines: List[str]) -> None:
        if self._oled is None:
            return
        with self._lock:
            try:
                self._oled.clear()
                for idx, text in enumerate(lines[:4]):
                    self._oled.add_line(str(text)[:21], idx + 1)
                self._oled.refresh()
            except Exception as exc:  # pragma: no cover
                logger.debug("OLED update skipped: %s", exc)

    def beep(self, duration_sec: float = 0.08) -> None:
        def _worker() -> None:
            try:
                with self._lock:
                    if hasattr(self._bot, "Ctrl_BEEP_Switch"):
                        self._bot.Ctrl_BEEP_Switch(1)
                time.sleep(max(0.02, min(0.5, duration_sec)))
            except Exception:
                pass
            finally:
                try:
                    with self._lock:
                        if hasattr(self._bot, "Ctrl_BEEP_Switch"):
                            self._bot.Ctrl_BEEP_Switch(0)
                except Exception:
                    pass

        threading.Thread(target=_worker, daemon=True).start()

    def get_last_motors(self) -> List[int]:
        with self._lock:
            return list(self._motors)

    def close(self) -> None:
        self.stop_all_motors()
        self.set_rgb_color(0, 0, 0)


class GpioKey1Watcher:
    """Optional hardware KEY1 (GPIO 18) watcher to trigger E-STOP on Raspberry Pi 5."""

    def __init__(self, on_press: Callable[[], None], enabled: bool = True) -> None:
        self._on_press = on_press
        self._enabled = enabled
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._active = False

    @property
    def is_active(self) -> bool:
        return self._active

    def start(self) -> None:
        if not self._enabled:
            return
        try:
            from gpiozero import Button  # type: ignore

            btn = Button(18, pull_up=True, bounce_time=0.1)
            btn.when_pressed = self._on_press
            self._btn = btn
            self._active = True
            logger.info("KEY1 (GPIO 18) E-STOP hardware button active.")
        except Exception:
            self._active = False
            logger.debug("GPIO KEY1 watcher unavailable (non-Pi or mock environment).")

    def stop(self) -> None:
        self._stop_event.set()
        btn = getattr(self, "_btn", None)
        if btn is not None:
            try:
                btn.close()
            except Exception:
                pass


def create_driver(use_mock: bool = False) -> BaseDriver:
    """Factory returning MockDriver or real RaspbotDriver."""
    if use_mock:
        logger.info("Starting with MockDriver (--mock).")
        return MockDriver()
    return RaspbotDriver()
