"""Background OpenCV camera capture with MJPEG streaming, alignment guideline overlay, and Mock pattern."""

from __future__ import annotations

import logging
import threading
import time
from typing import Iterator, Optional

import cv2
import numpy as np

from config_manager import ConfigManager

logger = logging.getLogger(__name__)


class CameraStream:
    """Captures camera frames on a daemon thread and serves JPEG frames with optional crosshair."""

    def __init__(
        self,
        config_manager: ConfigManager,
        camera_index: int = 0,
        use_mock: bool = False,
    ) -> None:
        self.config_manager = config_manager
        self.camera_index = camera_index
        self.use_mock = use_mock

        self._lock = threading.RLock()
        self._latest_jpeg: Optional[bytes] = None
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._is_real_camera = False
        self._frame_count = 0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="camera-stream", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def _draw_guideline(self, frame: np.ndarray) -> np.ndarray:
        h, w = frame.shape[:2]
        cx, cy = w // 2, h // 2

        # 3x3 rule-of-thirds grid (subtle cyan)
        grid_color = (140, 210, 240)
        for frac in (1 / 3, 2 / 3):
            x = int(w * frac)
            y = int(h * frac)
            cv2.line(frame, (x, 0), (x, h), grid_color, 1, cv2.LINE_AA)
            cv2.line(frame, (0, y), (w, y), grid_color, 1, cv2.LINE_AA)

        # Center vertical alignment axis (bright green) for Pan zeroing
        cv2.line(frame, (cx, 0), (cx, h), (50, 230, 110), 2, cv2.LINE_AA)
        # Center horizontal horizon reference
        cv2.line(frame, (cx - 45, cy), (cx + 45, cy), (50, 230, 110), 2, cv2.LINE_AA)
        cv2.circle(frame, (cx, cy), 14, (50, 230, 110), 2, cv2.LINE_AA)

        # Perspective lane guide lines from bottom corners toward horizon
        cv2.line(frame, (int(w * 0.12), h), (int(w * 0.42), int(h * 0.55)), (0, 200, 255), 1, cv2.LINE_AA)
        cv2.line(frame, (int(w * 0.88), h), (int(w * 0.58), int(h * 0.55)), (0, 200, 255), 1, cv2.LINE_AA)
        return frame

    def _make_mock_frame(self, width: int, height: int) -> np.ndarray:
        frame = np.full((height, width, 3), (22, 28, 38), dtype=np.uint8)
        # Subtle floor perspective grid
        for y in range(height // 2, height, 32):
            cv2.line(frame, (0, y), (width, y), (38, 48, 64), 1)
        # Animated scanning dot so user sees live feed is running
        self._frame_count += 1
        dot_x = int((width * 0.2) + ((self._frame_count * 6) % int(width * 0.6)))
        cv2.circle(frame, (dot_x, int(height * 0.78)), 8, (56, 189, 248), -1)

        cv2.putText(
            frame,
            "RASPBOT V2  |  MOCK CAMERA FEED",
            (20, 34),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            (226, 232, 240),
            2,
            cv2.LINE_AA,
        )
        cv2.putText(
            frame,
            f"RES {width}x{height}  FRAME #{self._frame_count}",
            (20, 62),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.52,
            (148, 163, 184),
            1,
            cv2.LINE_AA,
        )
        return frame

    def _loop(self) -> None:
        cfg = self.config_manager.get()["camera"]
        width = int(cfg["width"])
        height = int(cfg["height"])
        fps = max(5, int(cfg["fps"]))
        interval = 1.0 / fps

        cap = None
        if not self.use_mock:
            cap = cv2.VideoCapture(self.camera_index)
            if cap.isOpened():
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
                cap.set(cv2.CAP_PROP_FPS, fps)
                self._is_real_camera = True
                logger.info("Opened real camera index %d (%dx%d@%dfps)", self.camera_index, width, height, fps)
            else:
                logger.warning("Camera index %d unavailable; falling back to mock pattern.", self.camera_index)
                cap.release()
                cap = None

        try:
            while not self._stop_event.is_set():
                t0 = time.monotonic()
                cam_cfg = self.config_manager.get()["camera"]
                show_guide = bool(cam_cfg.get("show_guideline", True))

                if cap is not None:
                    ok, frame = cap.read()
                    if not ok or frame is None:
                        frame = self._make_mock_frame(width, height)
                else:
                    frame = self._make_mock_frame(width, height)

                if show_guide:
                    frame = self._draw_guideline(frame)

                ok, encoded = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
                if ok:
                    with self._lock:
                        self._latest_jpeg = encoded.tobytes()

                sleep_time = interval - (time.monotonic() - t0)
                if sleep_time > 0:
                    self._stop_event.wait(sleep_time)
        finally:
            if cap is not None:
                cap.release()

    def get_latest_jpeg(self) -> bytes:
        with self._lock:
            if self._latest_jpeg is not None:
                return self._latest_jpeg
        # Fallback single frame if requested before first thread tick
        cfg = self.config_manager.get()["camera"]
        frame = self._make_mock_frame(int(cfg["width"]), int(cfg["height"]))
        if cfg.get("show_guideline", True):
            frame = self._draw_guideline(frame)
        _, encoded = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
        return encoded.tobytes()

    def mjpeg_generator(self) -> Iterator[bytes]:
        while not self._stop_event.is_set():
            jpg = self.get_latest_jpeg()
            yield (
                b"--frame\r\n"
                b"Content-Type: image/jpeg\r\n\r\n" + jpg + b"\r\n"
            )
            time.sleep(0.05)
