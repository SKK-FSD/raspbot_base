"""State Machine for Raspbot V2 with safe stop-on-transition and hand-gesture STOP/GO hooks."""

from __future__ import annotations

import logging
import threading
from enum import Enum
from typing import Callable, Dict, Literal, Optional

from config_manager import ConfigManager

logger = logging.getLogger(__name__)

GestureCmd = Literal["STOP", "GO", "NONE"]


class RobotState(str, Enum):
    NORMAL = "NORMAL"
    PAUSED = "PAUSED"
    AUTO_RULE = "AUTO_RULE"
    AUTO_E2E = "AUTO_E2E"
    ESTOP = "ESTOP"


class StateMachine:
    """Manages operating modes, guarantees motor stop on every transition, and supports gesture hooks."""

    def __init__(
        self,
        stop_callback: Callable[[], None],
        config_manager: ConfigManager,
        beep_callback: Optional[Callable[[], None]] = None,
    ) -> None:
        self._stop_callback = stop_callback
        self._config_manager = config_manager
        self._beep_callback = beep_callback
        self._lock = threading.RLock()

        self._state: RobotState = RobotState.NORMAL
        self._prev_active_state: RobotState = RobotState.NORMAL
        self._last_reason: str = "init"

        # Gesture debouncing state
        self._pending_gesture: str = "NONE"
        self._pending_count: int = 0

        # Future autonomous handler hooks (stubbed for Base firmware)
        self._auto_handlers: Dict[RobotState, Callable[[], None]] = {}

    @property
    def state(self) -> RobotState:
        with self._lock:
            return self._state

    def register_auto_handler(self, mode: RobotState, handler: Callable[[], None]) -> None:
        """Register future AUTO_RULE or AUTO_E2E control callback."""
        if mode not in (RobotState.AUTO_RULE, RobotState.AUTO_E2E):
            raise ValueError("Only AUTO_RULE or AUTO_E2E handlers can be registered.")
        with self._lock:
            self._auto_handlers[mode] = handler

    def set_mode(self, target: RobotState | str, reason: str = "user") -> Dict[str, object]:
        """Transition safely to target mode. Always stops motors first."""
        target_state = RobotState(target)
        with self._lock:
            if target_state == RobotState.ESTOP:
                return self.trigger_estop(reason=reason)

            if self._state == RobotState.ESTOP:
                return {
                    "changed": False,
                    "state": self._state.value,
                    "reason": "E-STOP 상태에서는 먼저 E-STOP을 해제해야 합니다.",
                }

            # Always stop motors before switching modes (anti-surge safety)
            self._stop_callback()

            if target_state in (RobotState.NORMAL, RobotState.AUTO_RULE, RobotState.AUTO_E2E):
                self._prev_active_state = target_state

            prev = self._state
            self._state = target_state
            self._last_reason = reason
            self._pending_gesture = "NONE"
            self._pending_count = 0

            if prev != target_state and self._beep_callback:
                self._beep_callback()

            logger.info("State transition: %s -> %s (%s)", prev.value, target_state.value, reason)
            return {
                "changed": prev != target_state,
                "state": self._state.value,
                "prev_active_state": self._prev_active_state.value,
                "reason": reason,
            }

    def trigger_estop(self, reason: str = "estop_button") -> Dict[str, object]:
        """Immediately halt all motors and lock state to ESTOP."""
        with self._lock:
            self._stop_callback()
            self._state = RobotState.ESTOP
            self._last_reason = reason
            self._pending_gesture = "NONE"
            self._pending_count = 0
            if self._beep_callback:
                self._beep_callback()
            logger.warning("E-STOP triggered (%s)", reason)
            return {"changed": True, "state": self._state.value, "reason": reason}

    def release_estop(self, reason: str = "user_release") -> Dict[str, object]:
        """Explicitly release E-STOP back to safe stopped NORMAL state."""
        with self._lock:
            self._stop_callback()
            self._state = RobotState.NORMAL
            self._prev_active_state = RobotState.NORMAL
            self._last_reason = reason
            logger.info("E-STOP released -> NORMAL (%s)", reason)
            return {"changed": True, "state": self._state.value, "reason": reason}

    def apply_gesture(self, cmd: GestureCmd, force_immediate: bool = False) -> Dict[str, object]:
        """Debounced hand-gesture event hook for STOP (Open Palm) and GO (Thumbs Up)."""
        norm = str(cmd).upper()
        if norm not in ("STOP", "GO", "NONE"):
            norm = "NONE"

        with self._lock:
            if self._state == RobotState.ESTOP:
                return {
                    "accepted": False,
                    "state": self._state.value,
                    "reason": "ESTOP 중에는 수신호 GO로 해제할 수 없습니다.",
                }

            if norm == "NONE":
                self._pending_gesture = "NONE"
                self._pending_count = 0
                return {"accepted": False, "state": self._state.value, "pending_count": 0}

            required = 1 if force_immediate else int(
                self._config_manager.get()["safety"]["gesture_confirm_frames"]
            )

            if norm == self._pending_gesture:
                self._pending_count += 1
            else:
                self._pending_gesture = norm
                self._pending_count = 1

            if self._pending_count < required:
                return {
                    "accepted": False,
                    "state": self._state.value,
                    "pending_gesture": self._pending_gesture,
                    "pending_count": self._pending_count,
                    "required": required,
                }

            # Confirmed gesture!
            self._pending_gesture = "NONE"
            self._pending_count = 0

            if norm == "STOP":
                if self._state in (RobotState.NORMAL, RobotState.AUTO_RULE, RobotState.AUTO_E2E):
                    self._prev_active_state = self._state
                self._stop_callback()
                self._state = RobotState.PAUSED
                self._last_reason = "gesture_STOP"
                if self._beep_callback:
                    self._beep_callback()
                return {
                    "accepted": True,
                    "action": "STOP",
                    "state": self._state.value,
                    "prev_active_state": self._prev_active_state.value,
                }

            if norm == "GO":
                if self._state == RobotState.PAUSED:
                    self._stop_callback()
                    self._state = self._prev_active_state
                    self._last_reason = "gesture_GO"
                    if self._beep_callback:
                        self._beep_callback()
                    return {
                        "accepted": True,
                        "action": "GO",
                        "state": self._state.value,
                    }
                return {"accepted": False, "state": self._state.value, "reason": "이미 동작 중인 상태입니다."}

            return {"accepted": False, "state": self._state.value}

    def allow_manual_drive(self) -> bool:
        with self._lock:
            return self._state == RobotState.NORMAL

    def get_status(self) -> Dict[str, object]:
        with self._lock:
            return {
                "state": self._state.value,
                "prev_active_state": self._prev_active_state.value,
                "last_reason": self._last_reason,
                "auto_stub_notice": (
                    "자율주행 모듈 대기 중 (Base 펌웨어 안전 정지 유지)"
                    if self._state in (RobotState.AUTO_RULE, RobotState.AUTO_E2E)
                    and self._state not in self._auto_handlers
                    else ""
                ),
            }
