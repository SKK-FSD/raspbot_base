"""Main entry point for Raspbot V2 Base Firmware."""

from __future__ import annotations

import argparse
import atexit
import logging
import signal
import socket
import sys
from pathlib import Path

import uvicorn

from camera import CameraStream
from config_manager import ConfigManager
from controller import MotorController
from hardware.driver_adapter import GpioKey1Watcher, create_driver
from indicators import StatusIndicator
from ptz_ctrl import PTZController
from safety import SafetyWatchdog
from state_machine import StateMachine
from web_server import create_app

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("raspbot_base")


def _detect_local_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def build_runtime(
    config_path: Path,
    use_mock: bool = False,
    camera_index: int = 0,
    ip_address: str = "127.0.0.1",
):
    config_manager = ConfigManager(config_path)
    driver = create_driver(use_mock=use_mock)
    controller = MotorController(driver=driver, config_manager=config_manager)
    ptz = PTZController(driver=driver, config_manager=config_manager)
    state_machine = StateMachine(
        stop_callback=controller.stop_all,
        config_manager=config_manager,
        beep_callback=lambda: driver.beep(0.06),
    )
    indicator = StatusIndicator(
        driver=driver,
        config_manager=config_manager,
        controller=controller,
        state_machine=state_machine,
        ip_address=ip_address,
    )
    watchdog = SafetyWatchdog(
        stop_callback=lambda: (controller.stop_all(), indicator.update(force=True)),
        config_manager=config_manager,
    )
    camera = CameraStream(
        config_manager=config_manager,
        camera_index=camera_index,
        use_mock=use_mock,
    )
    key1_watcher = GpioKey1Watcher(
        on_press=lambda: (state_machine.trigger_estop(reason="gpio_key1"), indicator.update(force=True)),
        enabled=(not use_mock) and bool(config_manager.get()["safety"].get("enable_gpio_key1", True)),
    )

    app = create_app(
        driver=driver,
        config_manager=config_manager,
        controller=controller,
        ptz=ptz,
        state_machine=state_machine,
        watchdog=watchdog,
        camera=camera,
        indicator=indicator,
    )
    return {
        "app": app,
        "driver": driver,
        "config_manager": config_manager,
        "controller": controller,
        "ptz": ptz,
        "state_machine": state_machine,
        "watchdog": watchdog,
        "camera": camera,
        "indicator": indicator,
        "key1_watcher": key1_watcher,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Raspbot V2 Base Firmware (Linux + Python)")
    parser.add_argument("--mock", action="store_true", help="하드웨어 없이 PC/가상 모드로 실행")
    parser.add_argument("--host", default="0.0.0.0", help="웹 서버 바인드 주소 (기본: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8000, help="웹 서버 포트 (기본: 8000)")
    parser.add_argument("--camera-index", type=int, default=0, help="OpenCV 카메라 인덱스 (기본: 0)")
    parser.add_argument(
        "--config",
        default=str(Path(__file__).resolve().parent / "config.json"),
        help="설정 파일 경로 (기본: config.json)",
    )
    args = parser.parse_args()

    local_ip = _detect_local_ip()
    rt = build_runtime(
        config_path=Path(args.config),
        use_mock=args.mock,
        camera_index=args.camera_index,
        ip_address=local_ip,
    )

    def _safe_shutdown(*_args) -> None:
        logger.info("Shutting down safely -> forcing all motors to PWM 0.")
        rt["controller"].stop_all()
        rt["watchdog"].stop()
        rt["camera"].stop()
        rt["key1_watcher"].stop()
        rt["driver"].close()

    atexit.register(_safe_shutdown)
    signal.signal(signal.SIGINT, lambda s, f: (_safe_shutdown(), sys.exit(0)))
    signal.signal(signal.SIGTERM, lambda s, f: (_safe_shutdown(), sys.exit(0)))

    # Initialize PTZ to saved center, update LED/OLED & start safety/camera threads
    rt["controller"].stop_all()
    rt["ptz"].home()
    rt["indicator"].update(force=True)
    rt["watchdog"].start()
    rt["camera"].start()
    rt["key1_watcher"].start()
    rt["driver"].beep(0.08)

    mode_tag = "MOCK (가상 테스트)" if args.mock else "REAL (Raspbot V2 실기)"
    print("=" * 60)
    print(f"Raspbot V2 Base Firmware 실행 중  |  모드: {mode_tag}")
    print(f"  - PC 로컬 접속  : http://localhost:{args.port}")
    print(f"  - 스마트폰 접속 : http://{local_ip}:{args.port}")
    print("  - 본체 LED/OLED : 속도 % + 모드 색상 + M1~M4 PWM 표시")
    print("  - 종료 시 자동 Fail-safe 정지 (Ctrl+C)")
    print("=" * 60)

    try:
        uvicorn.run(rt["app"], host=args.host, port=args.port, log_level="warning")
    finally:
        _safe_shutdown()


if __name__ == "__main__":
    main()
