"""Automated verification tests for Raspbot V2 Base Firmware (compatible with unittest & pytest)."""

from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config_manager import ConfigManager
from controller import MotorController
from hardware.driver_adapter import MockDriver
from indicators import StatusIndicator, compute_speed_pct
from main import build_runtime
from ptz_ctrl import PTZController
from safety import SafetyWatchdog
from state_machine import RobotState, StateMachine


class TestRaspbotBaseFirmware(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.tmpdir.name) / "config.json"
        self.cfg = ConfigManager(self.cfg_path)
        self.driver = MockDriver()
        self.ctrl = MotorController(self.driver, self.cfg)
        self.ptz = PTZController(self.driver, self.cfg)
        self.sm = StateMachine(self.ctrl.stop_all, self.cfg)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_state_machine_transitions_stop_motors(self) -> None:
        self.ctrl.drive(0.8, 0.0, 0.0)
        self.assertTrue(any(p != 0 for p in self.driver.get_last_motors()))

        res = self.sm.set_mode(RobotState.AUTO_RULE)
        self.assertTrue(res["changed"])
        self.assertEqual(self.sm.state, RobotState.AUTO_RULE)
        self.assertEqual(self.driver.get_last_motors(), [0, 0, 0, 0])

        self.sm.trigger_estop("test")
        self.assertEqual(self.sm.state, RobotState.ESTOP)
        blocked = self.sm.set_mode(RobotState.NORMAL)
        self.assertFalse(blocked["changed"])
        self.assertEqual(self.sm.state, RobotState.ESTOP)

        self.sm.release_estop()
        self.assertEqual(self.sm.state, RobotState.NORMAL)

    def test_gesture_debouncing_stop_go_and_estop_immunity(self) -> None:
        self.cfg.update({"safety": {"gesture_confirm_frames": 4}})
        self.ctrl.drive(0.6, 0.0, 0.0)

        for _ in range(3):
            r = self.sm.apply_gesture("STOP")
            self.assertFalse(r["accepted"])
            self.assertEqual(self.sm.state, RobotState.NORMAL)

        r4 = self.sm.apply_gesture("STOP")
        self.assertTrue(r4["accepted"])
        self.assertEqual(self.sm.state, RobotState.PAUSED)
        self.assertEqual(self.driver.get_last_motors(), [0, 0, 0, 0])

        for _ in range(3):
            self.assertFalse(self.sm.apply_gesture("GO")["accepted"])
        r_go = self.sm.apply_gesture("GO")
        self.assertTrue(r_go["accepted"])
        self.assertEqual(self.sm.state, RobotState.NORMAL)

        self.sm.trigger_estop()
        r_blocked = self.sm.apply_gesture("GO", force_immediate=True)
        self.assertFalse(r_blocked["accepted"])
        self.assertEqual(self.sm.state, RobotState.ESTOP)

    def test_mecanum_and_speed_preset_steering_gain(self) -> None:
        self.cfg.update({"active_preset": "low"})
        low_pwms = self.ctrl.compute_pwms(0.0, 0.0, 0.5)
        self.assertGreater(low_pwms[0], 0)
        self.assertGreater(low_pwms[1], 0)
        self.assertLess(low_pwms[2], 0)
        self.assertLess(low_pwms[3], 0)

        self.cfg.update({"speed_presets": {"low": {"steering_gain": 0.4}}})
        low_soft = self.ctrl.compute_pwms(0.0, 0.0, 0.5)
        self.assertLess(abs(low_soft[0]), abs(low_pwms[0]))

    def test_invert_trim_deadzone_and_global_clamp(self) -> None:
        self.cfg.update(
            {
                "active_preset": "high",
                "motor_invert": [-1, 1, 1, 1],
                "motor_trim": [1.0, 1.2, 0.8, 1.0],
                "deadzone_pwm": 25,
                "global_max_pwm": 120,
            }
        )
        tiny = self.ctrl.compute_pwms(0.05, 0.0, 0.0)
        self.assertEqual(tiny[0], -25)
        self.assertGreaterEqual(tiny[1], 25)

        full = self.ctrl.compute_pwms(1.0, 0.0, 0.0)
        for p in full:
            self.assertLessEqual(abs(p), 120)
        self.assertLess(full[0], 0)

    def test_ptz_hard_tilt_clamp_110(self) -> None:
        res = self.ptz.set_angles(pan=200, tilt=150)
        self.assertEqual(res["pan"], 180)
        self.assertEqual(res["tilt"], 110)
        self.assertEqual(self.driver.get_last_servos()[2], 110)

    def test_watchdog_timeout_auto_stop(self) -> None:
        self.cfg.update({"safety": {"watchdog_timeout_sec": 0.2}})
        wd = SafetyWatchdog(self.ctrl.stop_all, self.cfg, poll_interval_sec=0.02)
        wd.start()
        try:
            self.ctrl.drive(0.7, 0.0, 0.0)
            wd.feed(is_moving=True)
            self.assertTrue(any(p != 0 for p in self.driver.get_last_motors()))
            time.sleep(0.35)
            self.assertEqual(self.driver.get_last_motors(), [0, 0, 0, 0])
            self.assertTrue(wd.get_status()["triggered"])
        finally:
            wd.stop()

    def test_config_atomic_save_and_reload(self) -> None:
        self.cfg.update({"deadzone_pwm": 33, "ptz": {"pan_center": 95, "tilt_default": 52}}, persist=True)
        reloaded = ConfigManager(self.cfg_path).get()
        self.assertEqual(reloaded["deadzone_pwm"], 33)
        self.assertEqual(reloaded["ptz"]["pan_center"], 95)
        self.assertEqual(reloaded["ptz"]["tilt_default"], 52)

    def test_speed_pct_rgb_led_and_oled_indicator(self) -> None:
        abs_pct, signed_pct = compute_speed_pct([90, 90, 90, 90], 180)
        self.assertEqual(abs_pct, 50)
        self.assertEqual(signed_pct, 50)

        ind = StatusIndicator(self.driver, self.cfg, self.ctrl, self.sm, ip_address="192.168.0.10")
        self.cfg.update({"active_preset": "mid", "global_max_pwm": 180})
        self.ctrl.drive(1.0, 0.0, 0.0)
        st = ind.update(force=True)
        self.assertGreater(st["speed_pct"], 40)
        self.assertGreaterEqual(st["led_lit"], 4)
        self.assertEqual(self.driver.get_last_oled_lines()[0], "IP 192.168.0.10")

        # ESTOP forces solid red full bar
        self.sm.trigger_estop("test")
        st_estop = ind.update(force=True)
        self.assertEqual(st_estop["rgb"], [239, 68, 68])
        self.assertEqual(st_estop["led_lit"], 8)

    def test_fastapi_endpoints_in_mock_mode(self) -> None:
        rt = build_runtime(self.cfg_path, use_mock=True, ip_address="192.168.0.20")
        rt["camera"].start()
        rt["watchdog"].start()
        try:
            client = TestClient(rt["app"])
            self.assertEqual(client.get("/").status_code, 200)
            self.assertEqual(client.get("/api/config").status_code, 200)
            r_status = client.get("/api/status")
            self.assertEqual(r_status.status_code, 200)
            self.assertIn("indicator", r_status.json())

            r_mode = client.post("/api/mode", json={"mode": "AUTO_RULE"})
            self.assertEqual(r_mode.status_code, 200)
            self.assertEqual(r_mode.json()["status"]["state"]["state"], "AUTO_RULE")

            r_estop = client.post("/api/estop")
            self.assertEqual(r_estop.status_code, 200)
            self.assertEqual(r_estop.json()["status"]["state"]["state"], "ESTOP")
            self.assertEqual(r_estop.json()["status"]["indicator"]["rgb"], [239, 68, 68])

            r_rel = client.post("/api/estop/release")
            self.assertEqual(r_rel.status_code, 200)
            self.assertEqual(r_rel.json()["status"]["state"]["state"], "NORMAL")
        finally:
            rt["watchdog"].stop()
            rt["camera"].stop()
            rt["driver"].close()



    def test_pwa_assets_served(self) -> None:
        from fastapi.testclient import TestClient
        import main as app_main

        rt = app_main.build_runtime(use_mock=True, config_path=self.cfg_path)
        try:
            client = TestClient(rt["app"])
            r_m = client.get("/manifest.json")
            self.assertEqual(r_m.status_code, 200)
            self.assertEqual(r_m.json()["display"], "standalone")
            self.assertEqual(client.get("/sw.js").status_code, 200)
            self.assertEqual(client.get("/icon-192.png").status_code, 200)
            self.assertEqual(client.get("/icon-512.png").status_code, 200)
            self.assertEqual(client.get("/icon.svg").status_code, 200)
        finally:
            rt["watchdog"].stop(); rt["camera"].stop(); rt["driver"].close()



    def test_allow_strafe_lock_2dof_vs_3dof(self) -> None:
        self.cfg.update({"allow_strafe": False, "active_preset": "mid"}, persist=False)
        self.assertEqual(self.ctrl.compute_pwms(0.0, 1.0, 0.0), [0, 0, 0, 0])
        self.cfg.update({"allow_strafe": True, "active_preset": "mid"}, persist=False)
        pwms = self.ctrl.compute_pwms(0.0, 1.0, 0.0)
        self.assertGreater(pwms[0], 0)
        self.assertLess(pwms[1], 0)
        self.assertLess(pwms[2], 0)
        self.assertGreater(pwms[3], 0)


if __name__ == "__main__":
    unittest.main()
