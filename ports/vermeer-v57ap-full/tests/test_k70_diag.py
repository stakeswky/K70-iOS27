"""No USB access. Test packet decoding, filtering, and receipt binding."""
import io
import json
import sys
from pathlib import Path
import unittest
import tempfile
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools"))
import k70_diag as diag
from k70_diag_policy import check_health_marker, check_trial, needs_health


def packet(**fields):
    w = [0x3144374b, 128, 2222, 7] + [0] * 28
    for key, value in fields.items():
        w[int(key[1:])] = value
    return diag.PACKET.pack(*w)


class Tests(unittest.TestCase):
    def test_trial_proof(self):
        build = dict(variant="next-live120cam23", sha256="1"*64)
        proof = dict(**build, role="live120cam23", diagnostic_snapshot="K70HealthV1", usb_serial_udid="1"*40)
        self.assertEqual(check_trial("live120cam23", build, proof), "1"*40)
        for key in ("role", "sha256", "variant", "diagnostic_snapshot", "usb_serial_udid"):
            with self.assertRaises(ValueError):
                check_trial("live120cam23", build, dict(proof, **{key: "different"}))

    def test_all_future_profiles_require_health(self):
        for profile in ("live120cam21diag", "live120cam22", "live120cam23",
                        "r2-d6-xyz-live120cam32-k3-live120cam32", "live120cam100"):
            self.assertTrue(needs_health(profile))
            with self.assertRaises(ValueError):
                check_health_marker(profile, b"kernel without property")
            check_health_marker(profile, b"kernel K70HealthV1")
        for legacy in ("live120cam18", "live120cam21", "recovery"):
            self.assertFalse(needs_health(legacy))

    def test_receipt_selection(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(diag, "REPORTS", Path(tmp)):
            def save(role, hour, accepted):
                (Path(tmp) / ("full-" + diag.FAMILY + "-" + role + "-boot.json")).write_text(
                    json.dumps(dict(accepted_at=f"2026-12-22T{hour}:00:00+08:00", command_accepted=accepted)))
            save("live120cam22", 12, True)
            save("live120cam21", 11, True)
            save("live120cam23", 13, False)
            self.assertEqual(diag.latest_profile(), "live120cam22")
            save("live120cam23", 12, True)
            with self.assertRaises(diag.DiagnosticError):
                diag.latest_profile()

    def test_post_boot_requires_fresh_observations(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(diag, "run", return_value=b"test\n") as query, \
                patch.object(diag, "live") as capture:
            path = Path(tmp) / "boot.json"
            capture.return_value = dict(complete=True, samples=[{}, {}], observed_snapshot=None)
            with self.assertRaises(SystemExit):
                diag.after_boot("live120cam22", "test", path)
            self.assertTrue(path.exists())
            query.assert_called_once_with(["idevice_id", "-l"])
            capture.assert_called_once_with("live120cam22", 8, 2)

    def test_cold_usb_after_old_deadline(self):
        # USB appeared at +136 s on cam22. Only paired at +143 s.
        clock = [0]

        def query(args):
            self.assertEqual(args, ["idevice_id", "-l"])
            return b"test\n" if clock[0] >= 136 else b""

        def capture(profile, seconds, interval):
            if clock[0] < 143:
                raise diag.DiagnosticError("USB query failed")
            return dict(complete=True, observed_snapshot=diag.KEY, samples=[{}, {}])

        with tempfile.TemporaryDirectory() as tmp, patch.object(diag, "run", side_effect=query), \
                patch.object(diag, "live", side_effect=capture), \
                patch.object(diag.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(diag.time, "sleep", side_effect=lambda n: clock.__setitem__(0, clock[0]+n)):
            path = Path(tmp) / "boot.json"
            diag.after_boot("live120cam22", "test", path)
            result = json.loads(path.read_bytes())
            self.assertTrue(result["complete"])
            self.assertEqual(result["first_usb_ms"], 138000)
            self.assertEqual(result["readiness_attempts"], 3)
            self.assertEqual(clock[0], 144)

    def test_probes_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(diag, "run", return_value=b"other\n"), \
                patch.object(diag, "live") as capture:
            path = Path(tmp) / "boot.json"
            with self.assertRaisesRegex(SystemExit, "Unexpected USB"):
                diag.after_boot("live120cam22", "test", path)
            self.assertFalse(path.exists())
            with self.assertRaisesRegex(SystemExit, "unavailable"):
                diag.after_boot("live120cam22", "test", path, timeout=0)
            self.assertFalse(json.loads(path.read_bytes())["complete"])
            capture.assert_not_called()

    def test_probe_rebinds_before_retry(self):
        d = object.__new__(diag.Device)
        d.uid, d.read_retries = "test", 0
        err = diag.DiagnosticError("USB query failed")
        with patch.object(diag.time, "sleep"), patch.object(diag, "run") as r:
            r.side_effect = [b"test\n", err, b"test\n", b"V57AP\n"]
            self.assertEqual(d._read("ideviceinfo", "-k", "HardwareModel"), b"V57AP\n")
            self.assertEqual(d.read_retries, 1)
            self.assertEqual(r.call_args_list[0], r.call_args_list[2])
            self.assertEqual(r.call_args_list[1], r.call_args_list[3])
            r.reset_mock()
            r.side_effect = [b"test\n", err, b"other\n"]
            with self.assertRaisesRegex(diag.DiagnosticError, "expected exactly"):
                d._read("idevicesyslog", "pidlist")
            self.assertEqual(r.call_count, 3)
            with self.assertRaisesRegex(diag.DiagnosticError, "unsupported USB"):
                d._read("idevicediagnostics", "other")
            self.assertEqual(r.call_count, 3)

    def test_window_not_lifetime(self):
        a = diag.decode(packet(w2=1000, w10=158, w11=158, w12=11, w30=11, w31=5))
        b = diag.decode(packet(w2=2000, w3=1, w10=158, w11=158, w12=11, w30=16, w31=7))
        def window(*samples):
            return diag.summarize(dict(samples=[dict(health=s, published_level=158) for s in samples],
                                       events=dict(signals=dict(als_vector=3))))
        summary = window(a, b)
        self.assertEqual(summary["auto_switches"], 1)
        self.assertFalse(summary["auto_at_end"])
        self.assertEqual(summary["als_reports"], 3)
        self.assertTrue(summary["panel_codes_match_at_end"])
        self.assertEqual(summary["gpu_waits"], 5)
        self.assertEqual(summary["gpu_timeouts"], 2)
        self.assertEqual(summary["streaming_samples"], 0)
        self.assertNotIn("gpu_timeouts", window(a))
        self.assertNotIn("gpu_timeouts", window(a, a))
        b["gpu"]["timeouts"] = 0
        self.assertNotIn("gpu_timeouts", window(a, b))
        b["display"]["on"] = False
        self.assertIsNone(window(a, b)["panel_codes_match_at_end"])

    def test_auto_signals(self):
        events = diag.Events()
        for line in (b"Set BrightnessSystem property:DisplayAutoBrightnessStatus to:{DisplayAutoBrightnessActive: 1}",
                     b"[k70-panel23] auto=1 setter=0 sent=1", b"[k70-panel23] auto=0 setter=1 sent=1",
                     b"[k70-panel23] auto=1 setter=1 sent=0", b"[k70-backlight] automatic=0",
                     b"[k70-panel18] k70-auto=0 rc=0", b"[k70-panel18] k70-auto=1 rc=e00002be"):
            events.feed(line)
        self.assertEqual(events.result()["signals"], {"system_auto_on": 1, "panel_auto_off": 1,
                                                      "automatic_startup_on": 1, "automatic_setter_off": 1,
                                                      "automatic_setter_failed": 1, "driver_auto_off": 1,
                                                      "panel_auto_write_error": 1})

    def test_instrumentation(self):
        events = diag.Events()
        for line in (b"[k70-pool22] rc=0 count=1 retries=4 waitUs=1392",
                     b"[k70-pool22] rc=-6689 count=1 retries=35 waitUs=30090",
                     b"[k70-still22] queued gen=3 hasID=0", b"[k70-still22] queue rc=-1",
                     b"[k70-still22] queue rc=0"):
            events.feed(line)
        for key in ("pool_recovered", "pool_expired", "missing_shutter_id", "photo_enqueue_failed", "photo_enqueued"):
            self.assertEqual(events.result()["signals"][key], 1)
        self.assertEqual(events.result()["ranges"]["pool_wait_us"]["max"], 30090)

    def test_decode(self):
        state = diag.decode(packet(w4=3478, w19=1, w20=1, w21=0xfffffff5, w31=4))
        self.assertEqual(state["camera"]["sequence"], 2**32 + 1)
        self.assertEqual(state["camera"]["last_error"], -11)
        self.assertEqual(state["gpu"]["timeouts"], 4)
        self.assertTrue(state["display"]["auto"])
        self.assertEqual(state["display"]["filtered_mlux"], 3478)

    def test_invalid(self):
        for raw in (None, packet()[:-4], packet()+b"1", packet(w0=1), packet(w1=32),
                    packet(w3=8), packet(w18=10), packet(w22=45)):
            with self.assertRaises(diag.DiagnosticError):
                diag.decode(raw)

    def test_delta(self):
        a = diag.decode(packet(w2=0xffffff00, w18=2, w19=70))
        b = diag.decode(packet(w2=744, w18=2, w19=100, w29=43, w31=1))
        self.assertEqual(diag.compare(a, b)["ready_fps"], 30)
        self.assertEqual(diag.compare(a, b)["gpu_timeouts"], 1)
        self.assertTrue(diag.compare(a, a)["clock_discontinuity"])
        b["camera"]["sequence"] = 5
        self.assertNotIn("ready_fps", diag.compare(a, b))
        a["camera"]["state"] = "idle"
        self.assertNotIn("ready_fps", diag.compare(a, b))

    def test_filter(self):
        src = b"""Dec 21 11:11:13.89 cameracaptured(CMCapture)[7] private-path err=-16808
Dec 21 11:11:14.8 cameracaptured(Camera)[7] possible hang in BWVideoCompressorNode
Dec 21 11:11:15.8 cameracaptured(hal)[19] [fuxi-camera-hal] newFps=28.7 new=40 dup=1
[PairLab-Metal] GPU completed 219 size=42x42
random secret -11800
[k70-als-vector] mlux=599
[k70-movie21] 4032x3024 -> 1280x720
"""
        events = diag.Events()
        diag.read_stream(io.BytesIO(src), events)
        result = events.result()
        self.assertEqual(result["signals"]["camera_pid_changed"], 1)
        self.assertIn("compressor_timeout_suspected", result["signals"])
        self.assertEqual(result["first"]["error_-16808"]["time"], "11:11:13")
        self.assertEqual(result["ranges"]["new_fps"]["min"], 28.7)
        self.assertEqual(result["ranges"]["mlux"]["max"], 599)
        self.assertEqual(result["signals"]["pairlab_gpu_completed"], 1)
        self.assertNotIn("pairlab_frame_reported", result["signals"])
        for word in ("private-path", "secret", "-11800", "cameracaptured"):
            self.assertNotIn(word, json.dumps(result))

    def test_scope(self):
        file = Mock()
        file.read_bytes.return_value = b'{}\n{"procName":"Unrelated","captureTime":"2026-12-21 12:00:00"}'
        with self.assertRaises(diag.DiagnosticError):
            diag.crash_summary(file)

    def test_binding(self):
        d = object.__new__(diag.Device)
        d.uid = "1" * 40
        for ls in (b"", b"other", (d.uid + "\nother").encode()):
            with patch.object(diag, "run", return_value=ls) as query:
                with self.assertRaises(diag.DiagnosticError):
                    d.command("ideviceinfo")
                query.assert_called_once_with(["idevice_id", "-l"])
        with patch.object(Path, "read_bytes", return_value=b"{}"), patch.object(diag, "run") as query:
            with self.assertRaises(diag.DiagnosticError):
                diag.Device("live120cam21")
            query.assert_not_called()

    def test_incomplete(self):
        with patch.object(diag, "Device") as device:
            d = device.return_value
            d.expected = {}
            d.registry.return_value = dict(K70CameraBoard="vermeer-sm8550", K70SensorsFoundMask=4)
            d.processes.side_effect = [{}, diag.DiagnosticError("USB query failed")]
            d.sample.return_value = {"published_level": 444}
            result = diag.live("live120cam21", 0, 1)
            self.assertFalse(result["complete"])
            self.assertEqual(result["samples"][0]["published_level"], 444)
            self.assertNotIn("events", result)


if __name__ == "__main__":
    unittest.main()
