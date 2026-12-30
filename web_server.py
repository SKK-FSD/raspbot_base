"""FastAPI + WebSocket server for Raspbot V2 mobile/PC web controller and tuning API."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from camera import CameraStream
from config_manager import ConfigManager
from controller import MotorController
from hardware.driver_adapter import BaseDriver
from indicators import StatusIndicator
from ptz_ctrl import PTZController
from safety import SafetyWatchdog
from state_machine import RobotState, StateMachine

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"


class ModeRequest(BaseModel):
    mode: str = Field(..., description="NORMAL | PAUSED | AUTO_RULE | AUTO_E2E | ESTOP")


class GestureTestRequest(BaseModel):
    cmd: str = Field(..., description="STOP | GO | NONE")
    immediate: bool = False


class MotorTestRequest(BaseModel):
    motor_id: int = Field(..., ge=0, le=3)
    pwm: int = Field(55, ge=20, le=100)
    duration_sec: float = Field(0.5, ge=0.1, le=1.5)


class PtzMoveRequest(BaseModel):
    pan: Optional[int] = None
    tilt: Optional[int] = None


class GuidelineRequest(BaseModel):
    enabled: bool


def create_app(
    driver: BaseDriver,
    config_manager: ConfigManager,
    controller: MotorController,
    ptz: PTZController,
    state_machine: StateMachine,
    watchdog: SafetyWatchdog,
    camera: CameraStream,
    indicator: StatusIndicator,
) -> FastAPI:
    app = FastAPI(title="Raspbot V2 Base Firmware", version="1.2.0")

    def build_status(force_indicator: bool = False) -> Dict[str, Any]:
        cfg = config_manager.get()
        ind = indicator.update(force=force_indicator)
        return {
            "is_mock": driver.is_mock,
            "state": state_machine.get_status(),
            "motor": controller.get_status(),
            "ptz": ptz.get_angles(),
            "watchdog": watchdog.get_status(),
            "indicator": ind,
            "active_preset": cfg["active_preset"],
            "show_guideline": cfg["camera"]["show_guideline"],
        }

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/manifest.json")
    async def manifest() -> FileResponse:
        return FileResponse(STATIC_DIR / "manifest.json", media_type="application/manifest+json")

    @app.get("/sw.js")
    async def service_worker() -> FileResponse:
        return FileResponse(STATIC_DIR / "sw.js", media_type="application/javascript")

    @app.get("/icon-192.png")
    async def icon_192() -> FileResponse:
        return FileResponse(STATIC_DIR / "icon-192.png", media_type="image/png")

    @app.get("/icon-512.png")
    async def icon_512() -> FileResponse:
        return FileResponse(STATIC_DIR / "icon-512.png", media_type="image/png")

    @app.get("/icon.svg")
    async def icon_svg() -> FileResponse:
        return FileResponse(STATIC_DIR / "icon.svg", media_type="image/svg+xml")

    @app.get("/video_feed")
    async def video_feed() -> StreamingResponse:
        return StreamingResponse(
            camera.mjpeg_generator(),
            media_type="multipart/x-mixed-replace; boundary=frame",
        )

    @app.get("/api/status")
    async def get_status() -> Dict[str, Any]:
        return build_status()

    @app.get("/api/config")
    async def get_config() -> Dict[str, Any]:
        return config_manager.get()

    @app.post("/api/config")
    async def update_config(payload: Dict[str, Any]) -> Dict[str, Any]:
        persist = bool(payload.pop("_persist", False))
        updated = config_manager.update(payload, persist=persist)
        indicator.update(force=True)
        return {"ok": True, "persisted": persist, "config": updated}

    @app.post("/api/config/save")
    async def save_config() -> Dict[str, Any]:
        saved = config_manager.save()
        return {"ok": True, "config": saved}

    @app.post("/api/config/reset")
    async def reset_config() -> Dict[str, Any]:
        controller.stop_all()
        cfg = config_manager.reset(persist=True)
        ptz.home()
        indicator.update(force=True)
        return {"ok": True, "config": cfg}

    @app.post("/api/mode")
    async def set_mode(req: ModeRequest) -> Dict[str, Any]:
        try:
            res = state_machine.set_mode(req.mode, reason="web_button")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        watchdog.clear()
        return {"ok": True, "result": res, "status": build_status(force_indicator=True)}

    @app.post("/api/estop")
    async def trigger_estop() -> Dict[str, Any]:
        res = state_machine.trigger_estop(reason="web_estop")
        watchdog.clear()
        return {"ok": True, "result": res, "status": build_status(force_indicator=True)}

    @app.post("/api/estop/release")
    async def release_estop() -> Dict[str, Any]:
        res = state_machine.release_estop(reason="web_release")
        watchdog.clear()
        return {"ok": True, "result": res, "status": build_status(force_indicator=True)}

    @app.post("/api/gesture/test")
    async def gesture_test(req: GestureTestRequest) -> Dict[str, Any]:
        res = state_machine.apply_gesture(req.cmd, force_immediate=req.immediate)  # type: ignore[arg-type]
        return {"ok": True, "result": res, "status": build_status(force_indicator=True)}

    @app.post("/api/motor/test")
    async def motor_test(req: MotorTestRequest) -> Dict[str, Any]:
        if state_machine.state != RobotState.NORMAL:
            raise HTTPException(
                status_code=409,
                detail=f"개별 모터 테스트는 NORMAL 상태에서만 가능합니다 (현재: {state_machine.state.value}).",
            )
        res = await asyncio.to_thread(
            controller.test_single_motor, req.motor_id, req.pwm, req.duration_sec
        )
        return {"ok": True, "result": res, "status": build_status(force_indicator=True)}

    @app.post("/api/ptz")
    async def move_ptz(req: PtzMoveRequest) -> Dict[str, Any]:
        angles = ptz.set_angles(pan=req.pan, tilt=req.tilt)
        return {"ok": True, "ptz": angles}

    @app.post("/api/ptz/home")
    async def ptz_home() -> Dict[str, Any]:
        angles = ptz.home()
        return {"ok": True, "ptz": angles}

    @app.post("/api/ptz/save_center")
    async def ptz_save_center() -> Dict[str, Any]:
        saved = ptz.save_current_as_center()
        return {"ok": True, "saved": saved, "config": config_manager.get()}

    @app.post("/api/camera/guideline")
    async def set_guideline(req: GuidelineRequest) -> Dict[str, Any]:
        config_manager.update({"camera": {"show_guideline": req.enabled}}, persist=False)
        return {"ok": True, "show_guideline": req.enabled}

    @app.websocket("/ws/control")
    async def ws_control(ws: WebSocket) -> None:
        await ws.accept()
        try:
            await ws.send_json({"type": "status", "data": build_status(force_indicator=True)})
            while True:
                msg = await ws.receive_json()
                mtype = msg.get("type", "drive")
                if mtype == "drive":
                    vx = float(msg.get("vx", 0.0))
                    vy = float(msg.get("vy", 0.0))
                    wz = float(msg.get("wz", 0.0))
                    is_moving = (abs(vx) > 1e-3) or (abs(vy) > 1e-3) or (abs(wz) > 1e-3)

                    if state_machine.allow_manual_drive():
                        watchdog.feed(is_moving=is_moving)
                        if is_moving:
                            controller.drive(vx, vy, wz)
                        else:
                            controller.stop_all()
                    else:
                        controller.stop_all()
                        watchdog.clear()
                elif mtype == "stop":
                    controller.stop_all()
                    watchdog.clear()
                elif mtype == "preset":
                    preset = str(msg.get("preset", "low"))
                    if preset in ("low", "mid", "high"):
                        config_manager.update({"active_preset": preset}, persist=False)
                await ws.send_json({"type": "status", "data": build_status()})
        except WebSocketDisconnect:
            controller.stop_all()
            watchdog.clear()
            indicator.update(force=True)
        except Exception as exc:
            logger.warning("WebSocket error (%s) -> forcing motor stop.", exc)
            controller.stop_all()
            watchdog.clear()
            indicator.update(force=True)

    return app
