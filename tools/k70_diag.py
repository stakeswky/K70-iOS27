"""Bounded USB snapshots and local log replay for vermeer cam21 and later."""
import argparse
import collections
import datetime
import json
import os
from pathlib import Path
import plistlib
import re
import struct
import subprocess
import sys
import threading
import time
from k70_diag_policy import KEY, ROLE, needs_health

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "reports"
FAMILY = "camera-20261216-2318"
USB = {"HardwareModel": "V57AP", "ProductVersion": "27.0.1", "BuildVersion": "24A446"}
PROBES = {("ideviceinfo", "-k", k) for k in USB} | {
    ("idevicediagnostics", "ioregentry", "AppleCamera"),
    ("idevicediagnostics", "ioregentry", "AppleARMBacklight"),
    ("idevicesyslog", "pidlist"),
}
PROCESSES = ("SpringBoard", "backboardd", "cameracaptured", "mediaserverd", "Camera", "PairLab")
CAM_STATES = ("idle", "starting", "streaming", "stopping", "error")
PACKET = struct.Struct("<32I")
# The cam22 cold boot first enumerated at +136 s. The paired service was
# usable at +143 s. This budget covers discovery, never another boot command.
USB_READY_SECONDS = 240


class DiagnosticError(Exception):
    """Only fixed, non-device-specific errors may reach the console."""


def signed(n):
    return n - (1 << 32) if n & (1 << 31) else n


def decode(payload):
    if not isinstance(payload, bytes) or len(payload) != PACKET.size:
        raise DiagnosticError("invalid health record length or type")
    w = PACKET.unpack(payload)
    if payload[:4] != b"K7D1" or w[1] != PACKET.size or w[3] & ~7 or w[18] >= len(CAM_STATES) or w[22] > 1:
        raise DiagnosticError("unknown health record version or state")
    return {
        "uptime_ms32": w[2],
        "display": dict(on=bool(w[3] & 1), auto=bool(w[3] & 2), als_initialized=bool(w[3] & 4),
                        filtered_mlux=w[4], anchor=w[5], selected=w[6], sliders=w[7], auto_updates=w[8],
                        ignored=w[9], target=w[10], dsi_level=w[11], sent=w[12], errors=w[13],
                        last_error=signed(w[14]), longest_us=w[15]),
        "sensor": dict(stage=signed(w[16]), indications=w[17]),
        "camera": dict(state=CAM_STATES[w[18]], sequence=w[19] | (w[20] << 32),
                       last_error=signed(w[21]), worker=bool(w[22])),
        "video": dict(stage=signed(w[23]), irq=w[24], core=w[25], last_error=signed(w[26]),
                      recoveries=w[27], buffers=signed(w[28])),
        "gpu": dict(submits=w[29], waits=w[30], timeouts=w[31]),
    }


def compare(a, b):
    # A repeated counter at idle is expected. Avoid treating a stream reopen,
    # a reboot or a duplicate registry reply as a stalled or very fast camera.
    ms = (b["uptime_ms32"] - a["uptime_ms32"]) & 0xffffffff
    if not 0 < ms <= 30000:
        return {"clock_discontinuity": True}
    result = {"elapsed_ms": ms}
    for group, key in (("display", "errors"), ("display", "sliders"), ("display", "sent"),
                       ("display", "auto_updates"), ("display", "ignored"),
                       ("sensor", "indications"), ("video", "irq"), ("video", "recoveries"),
                       ("gpu", "submits"), ("gpu", "waits"), ("gpu", "timeouts")):
        delta = b[group][key] - a[group][key]
        result[group + "_" + key] = delta if delta >= 0 else None
    if a["camera"]["state"] == b["camera"]["state"] == "streaming":
        advance = b["camera"]["sequence"] - a["camera"]["sequence"]
        if advance >= 0:
            result["sequence_advance"] = advance
            result["ready_fps"] = round(advance * 1000 / ms, 2)
    return result


def run(argv):
    try:
        p = subprocess.run(argv, capture_output=True, timeout=6)
    except (OSError, subprocess.TimeoutExpired):
        raise DiagnosticError("USB query unavailable or timed out") from None
    if p.returncode:
        raise DiagnosticError("USB query failed")
    return p.stdout


def latest_profile():
    """Use accepted receipts. Building a new image never advances the device."""
    candidates = []
    prefix = "full-" + FAMILY + "-"
    for path in REPORTS.glob(prefix + "live120cam*-boot.json"):
        role = path.name[len(prefix):-len("-boot.json")]
        if not ROLE.fullmatch(role):
            continue
        try:
            receipt = json.loads(path.read_bytes())
            if receipt.get("command_accepted") is not True:
                continue
            accepted = datetime.datetime.fromisoformat(receipt["accepted_at"])
            if accepted.tzinfo is None:
                raise ValueError
            candidates.append((accepted, role))
        except (AttributeError, OSError, KeyError, ValueError, TypeError):
            raise DiagnosticError("cannot establish latest accepted boot") from None
    if not candidates:
        raise DiagnosticError("no supported boot receipt")
    candidates.sort()
    if len(candidates) > 1 and candidates[-2][0] == candidates[-1][0]:
        raise DiagnosticError("ambiguous boot receipts")
    return candidates[-1][1]


class Device:
    def __init__(self, profile):
        if not ROLE.fullmatch(profile):
            raise DiagnosticError("unsupported profile")
        try:
            proof = json.loads((REPORTS / FAMILY / (profile + "-proof.json")).read_bytes())
            boot = json.loads((REPORTS / ("full-" + FAMILY + "-" + profile + "-boot.json")).read_bytes())
            self.uid = proof["usb_serial_udid"]
            digest = proof["sha256"]
            ok = (proof["role"] == profile and re.fullmatch("[0-9a-fA-F]{40}", self.uid)
                  and (not needs_health(profile) or proof.get("diagnostic_snapshot") == KEY)
                  and int(self.uid, 16) and re.fullmatch("[0-9a-f]{64}", digest)
                  and boot["image_sha256"] == digest and boot["command_accepted"] is True
                  and boot["flash"] is False and boot["partition_writes"] == 0)
        except (OSError, KeyError, ValueError, TypeError):
            ok = False
        if not ok:
            raise DiagnosticError("missing or invalid local build proof / boot receipt")
        self.expected = {"profile": profile, "receipt_sha256": digest}
        self.read_retries = 0
        for k, v in USB.items():
            if self._read("ideviceinfo", "-k", k).strip() != v.encode():
                raise DiagnosticError("model or OS mismatch")

    def command(self, tool, *args):
        if run(["idevice_id", "-l"]).splitlines() != [self.uid.encode()]:
            raise DiagnosticError("expected exactly the paired K70 on USB")
        return [tool, "-u", self.uid, *args]

    def _read(self, tool, *args):
        # Only retry the three read-only probes. Bind the USB target afresh
        # before both calls. Never retry a mismatched identity or bad packet.
        if (tool, *args) not in PROBES:
            raise DiagnosticError("unsupported USB probe")
        argv = self.command(tool, *args)
        try:
            return run(argv)
        except DiagnosticError:
            time.sleep(0.4)
            self.read_retries += 1
            return run(self.command(tool, *args))

    def registry(self, name):
        raw = self._read("idevicediagnostics", "ioregentry", name)
        try:
            reg = plistlib.loads(raw)["IORegistry"]
            if isinstance(reg, dict):
                return reg
        except (ValueError, TypeError, KeyError, plistlib.InvalidFileException):
            pass
        raise DiagnosticError("invalid registry response")

    def processes(self):
        listing = self._read("idevicesyslog", "pidlist")
        return {name: bool(re.search(rb"\b" + name.encode() + rb"\b", listing)) for name in PROCESSES}

    def sample(self):
        reg = self.registry("AppleARMBacklight")
        try:
            level = reg["IODisplayParameters"]["brightness"]["value"]
        except (KeyError, TypeError):
            level = None
        if type(level) is not int or not 0 <= level <= 2866:
            raise DiagnosticError("missing or invalid brightness")
        result = {"published_level": level}
        if KEY in reg:
            result["health"] = decode(reg[KEY])
        return result


SIGNALS = {
    "orientation": "[k70-orient]", "stale_orientation": "Skipping stale orientation",
    "invalid_orientation": "Received invalid orientation", "als_vector": "[k70-als-vector]",
    "ambient_command": "[k70-backlight] als mlux=", "backlight_hold": "holdoff ignored level=",
    "driver_auto_off": "[k70-backlight] automatic=0", "driver_auto_on": "[k70-backlight] automatic=1",
    "still_stopped": "[k70-still23] rejected stopped stream",
    "still_route_installed": "[k70-still21] single YUV route installed",
    "still_request_restored": "[k70-still21] restored request",
    "still_resources_failed": "Resource coordinator setup previously failed",
    "movie_scaler_installed": "[k70-movie21] scaler input enabled",
    "movie_abi_unsupported": "[k70-movie21] unsupported compressor ABI",
    "preview_timeout": "Preview monitor timeout",
    "graph_stop_timeout": "Timed out while stopping graph",
    "compressor_timeout_suspected": "possible hang in BWVideoCompressorNode",
    "recording_unfinished": "RecordingSuccessfullyFinishedKey=false",
    "persistence_error": "Persistence cannot continue due to a capture error",
    "pairlab_gpu_completed": "[PairLab-Metal] GPU completed ",
    "pairlab_frame_reported": "[PairLab-iOS] GPU frame displayed ",
    "pairlab_metal_error": "[PairLab-Metal] failed ",
    "corrupt_frame": "[k70-cam-live] drop-corrupt",
    "still_queue_request": "[k70-still22] queued ",
    "pool_drop": "cam18 pool pressure drop=",
    "missing_photo_settings": "Missing requested settings",
    "photo_encoder_input": "BWPhotoEncoderNode renderSampleBuffer",
}
SELECT = re.compile(r"k70-|PairLab-|fuxi-camera-hal|VCPRateControlSession|cameracaptured|Camera\(|orientation|BWGraph|AVFoundationErrorDomain|DisplayAutoBrightnessStatus")
AUTO_STATUS = re.compile(r"Set BrightnessSystem property:DisplayAutoBrightnessStatus to:\{DisplayAutoBrightnessActive:\s*([01])\}")
AUTO_WRITE = re.compile(r"\[k70-panel18\] k70-auto=([01]) rc=([a-fA-F0-9]+)\b")
AUTO_SOURCE = re.compile(r"\[k70-panel23\] auto=([01]) setter=([01]) sent=([01])\b")
CADENCE = re.compile(r"newFps=(\d{1,4}(?:\.\d{1,3})?) new=(\d{1,9}) dup=(\d{1,9})")
DIM = re.compile(r"VCPRateControlSession .{0,80}?\((\d{1,5})x(\d{1,5})\)")
RENDER = re.compile(r"render#\d+(\(STILL\))?.{0,250}?tot=(\d{1,10}) us")
LUX = re.compile(r"\[k70-als-(?:vector|lux)\].{0,220}?\bmlux=(\d{1,10})\b")
ERRORS = re.compile(r"(?<!\d)-(16808|11800|11819)\b")
CLOCK = re.compile(r"^(?:[A-Za-z]{3}\s+\d+\s+)?(\d\d:\d\d:\d\d)(?:\.\d+)?")
POOL = re.compile(r"\[k70-pool22\] rc=(-?\d+) count=(\d+) retries=(\d+) waitUs=(\d+)")


class Events:
    """Bounded, allowlisted aggregation. Raw lines and process identifiers never leave feed()."""
    def __init__(self):
        self.lines = 0
        self.counts = collections.Counter()
        self.values = {}
        self.first = {}
        self.windows = collections.deque(maxlen=180)
        self.camera_pid = None

    def value(self, key, n):
        v = self.values.setdefault(key, dict(count=0, min=n, max=n))
        v.update(count=v["count"]+1, min=min(v["min"], n), max=max(v["max"], n), last=n)

    def feed(self, raw):
        self.lines += 1
        line = raw[:8192].decode(errors="replace")
        if not SELECT.search(line):
            return

        def hit(name):
            self.counts[name] += 1
            if name not in self.first:
                m = CLOCK.match(line)
                self.first[name] = dict(line=self.lines, time=m[1] if m else None)

        for key, tag in SIGNALS.items():
            if tag in line:
                hit(key)
        if (m := AUTO_STATUS.search(line)):
            hit("system_auto_on" if m[1] == "1" else "system_auto_off")
        if (m := AUTO_WRITE.search(line)):
            if int(m[2], 16):
                hit("panel_auto_write_error")
            else:
                hit("panel_auto_on" if m[1] == "1" else "panel_auto_off")
        if (m := AUTO_SOURCE.search(line)):
            origin = "automatic_setter" if m[2] == "1" else "automatic_startup"
            hit(origin + ("_failed" if m[3] == "0" else "_on" if m[1] == "1" else "_off"))
        if (m := re.search(r"\bcameracaptured(?:\([^)]{1,80}\))?\[(\d{1,8})\]", line)):
            if self.camera_pid and m[1] != self.camera_pid:
                hit("camera_pid_changed")
            self.camera_pid = m[1]
        if "Camera(" in line or "cameracaptured" in line or "AVFoundationErrorDomain" in line:
            for code in set(ERRORS.findall(line)):
                hit("error_-" + code)
        if (m := LUX.search(line)):
            self.value("mlux", int(m[1]))
        if (m := CADENCE.search(line)):
            hit("cadence")
            self.value("new_fps", float(m[1]))
            self.value("duplicates_per_window", int(m[3]))
            stamp = CLOCK.match(line)
            self.windows.append(dict(line=self.lines, time=stamp[1] if stamp else None,
                                     new_fps=float(m[1]), new=int(m[2]), duplicate=int(m[3])))
        if (m := RENDER.search(line)):
            self.value("still_render_us" if m[1] else "preview_render_us", int(m[2]))
        if (m := DIM.search(line)):
            self.value("encoder_pixels", int(m[1]) * int(m[2]))
            if (int(m[1]), int(m[2])) == (4032, 3024):
                hit("encoder_4032x3024")
        if "[k70-movie21]" in line and " -> " in line:
            hit("movie_dimensions_adjusted")
        if (m := POOL.search(line)):
            hit("pool_recovered" if m[1] == "0" else "pool_expired")
            self.value("pool_wait_us", int(m[4]))
        if "[k70-still22] queued " in line and "hasID=0" in line:
            hit("missing_shutter_id")
        if (m := re.search(r"\[k70-still22\] queue rc=(-?\d+)", line)):
            hit("photo_enqueued" if m[1] == "0" else "photo_enqueue_failed")

    def result(self):
        return dict(lines=self.lines, signals=dict(self.counts), ranges=self.values, first=self.first,
                    last_cadence_windows=list(self.windows))


def read_stream(stream, events):
    while line := stream.readline(8193):
        if len(line) > 8192:
            while line and not line.endswith(b"\n"):
                line = stream.readline(8193)
            continue
        events.feed(line)


def crash_summary(path):
    """A local Apple IPS file supplied for this run. Never collect the phone's crash directory."""
    try:
        data = path.read_bytes()
        try:
            body = json.loads(data)
        except ValueError:
            body = json.loads(data.split(b"\n", 1)[1])
        if body["procName"] not in PROCESSES:
            raise DiagnosticError("out-of-scope crash report")
        stamp = re.match(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", body["captureTime"])
        kind = body.get("exception", {}).get("type", "")
        termination = body.get("termination", {})
        code = termination.get("code")
        return dict(process=body["procName"], time=stamp[0] if stamp else None,
                    exception=kind if re.fullmatch(r"EXC_[A-Z_]{1,30}", kind) else None,
                    signal=code if termination.get("namespace") == "SIGNAL" and type(code) is int else None)
    except (IndexError, AttributeError, KeyError, ValueError, TypeError):
        raise DiagnosticError("invalid crash report") from None


def summarize(result):
    """Separate current policy and window deltas from cumulative boot counts."""
    rows = result["samples"]
    if not rows or not all("health" in r for r in rows):
        return {}
    samples = [r["health"] for r in rows]
    panels = [s["display"] for s in samples]
    last = panels[-1]
    stats = result.get("events", {}).get("signals", {})
    summary = {
        "auto_at_start": panels[0]["auto"], "auto_at_end": last["auto"],
        "auto_switches": sum(a["auto"] != b["auto"] for a, b in zip(panels, panels[1:])),
        "als_reports": stats.get("als_vector", 0),
        "panel_codes_match_at_end": (last["target"] == last["dsi_level"] == rows[-1]["published_level"]
                                     if last["on"] and last["sent"] else None),
        "streaming_samples": sum(s["camera"]["state"] == "streaming" for s in samples),
    }
    # Do not turn a point reading, a reset, or a gap into a zero error rate.
    deltas = [compare(a, b) for a, b in zip(samples, samples[1:])]
    if deltas and all("elapsed_ms" in d for d in deltas):
        for name in ("elapsed_ms", "display_sliders", "display_sent", "display_errors", "display_ignored",
                     "display_auto_updates", "gpu_submits", "gpu_waits", "gpu_timeouts", "sensor_indications",
                     "video_irq", "video_recoveries"):
            if all(d.get(name) is not None for d in deltas):
                summary[name] = sum(d[name] for d in deltas)
    return summary


def live(profile, seconds, interval):
    device = Device(profile)
    cam = device.registry("AppleCamera")
    mask = cam.get("K70SensorsFoundMask")
    if cam.get("K70CameraBoard") != "vermeer-sm8550" or type(mask) is not int:
        raise DiagnosticError("camera registry mismatch")
    result = dict(mode="usb", complete=False, expected_from_receipt=device.expected, usb=USB, camera_detected_mask=mask,
                  started=datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                  running_before=device.processes(), samples=[])
    events = Events()
    proc = thread = None
    try:
        if seconds:
            proc = subprocess.Popen(device.command("idevicesyslog"), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            thread = threading.Thread(target=read_stream, args=(proc.stdout, events), daemon=True)
            thread.start()
        start = time.monotonic()
        stop = start + seconds
        while True:
            sample = device.sample()
            now = time.monotonic()
            sample["at_ms"] = round((now - start) * 1000)
            previous = result["samples"][-1] if result["samples"] else {}
            if previous and ("health" in sample) != ("health" in previous):
                raise DiagnosticError("inconsistent registry snapshots")
            if "health" in sample and "health" in previous:
                sample["delta"] = compare(previous["health"], sample["health"])
            result["samples"].append(sample)
            if proc and (proc.poll() is not None or not thread.is_alive()):
                raise DiagnosticError("syslog closed before deadline")
            if now >= stop:
                break
            time.sleep(min(interval, stop - now))
            if time.monotonic() >= stop:
                break
    except DiagnosticError as exc:
        # Keep the last good samples on a device reset or USB interruption.
        result["interrupted"] = str(exc)
    finally:
        if proc:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            if thread and thread.is_alive():
                thread.join(timeout=2)
            proc.stdout.close()
    if seconds and thread:
        if thread.is_alive() or events.lines == 0:
            result.setdefault("interrupted", "no complete syslog window")
        result["events"] = events.result()
    if "interrupted" not in result:
        try:
            result["running_after"] = device.processes()
        except DiagnosticError as exc:
            result["interrupted"] = str(exc)
    snapshots = [row["health"] for row in result["samples"] if "health" in row]
    result["observed_snapshot"] = KEY if snapshots else None
    if needs_health(profile) != bool(snapshots):
        result.setdefault("interrupted", "health property does not match the expected profile")
    if any(row.get("delta", {}).get("clock_discontinuity") for row in result["samples"]):
        result.setdefault("interrupted", "diagnostic property appears cached or device restarted")
    result["read_retries"] = device.read_retries
    if snapshots:
        result["window"] = summarize(result)
    result["complete"] = "interrupted" not in result
    return result


def after_boot(profile, uid, output, timeout=USB_READY_SECONDS):
    """After a single accepted RAM boot, poll only USB readiness, never the boot command."""
    start = time.monotonic()
    until = start + timeout
    first_usb_ms = None
    attempts = 0
    while time.monotonic() < until:
        try:
            ids = run(["idevice_id", "-l"]).splitlines()
            if ids and ids != [uid.encode()]:
                raise SystemExit("Unexpected USB device after boot. No retry of the boot command.")
            if ids:
                if first_usb_ms is None:
                    first_usb_ms = round((time.monotonic() - start) * 1000)
                attempts += 1
                result = live(profile, 8, 2)
                break
        except DiagnosticError:
            pass  # USB can enumerate well before lockdown or the registry.
        time.sleep(3)
    else:
        write_result(output, dict(mode="usb", complete=False, profile=profile, samples=[],
                                  interrupted="paired USB readiness timed out", first_usb_ms=first_usb_ms,
                                  readiness_attempts=attempts, readiness_budget_s=timeout))
        raise SystemExit("Boot accepted, paired diagnostics unavailable. Do not repeat boot.")
    result.update(first_usb_ms=first_usb_ms, readiness_attempts=attempts, readiness_budget_s=timeout)
    write_result(output, result)
    if not result["complete"] or len(result["samples"]) < 2 or result["observed_snapshot"] != KEY:
        raise SystemExit("Boot accepted, diagnostic self-check incomplete. Do not repeat boot.")
    print("USB_HEALTH_VERIFIED", profile, KEY, len(result["samples"]), flush=True)


def write_result(output, result):
    data = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if output:
        with output.open("x", encoding="utf-8") as out:
            out.write(data)
    else:
        sys.stdout.write(data)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="auto", help="auto selects latest accepted cam21 or newer boot")
    parser.add_argument("--seconds", type=int, default=0, help="0 for a snapshot, 1..180 for timed syslog and samples")
    parser.add_argument("--interval", type=int, default=2, help="seconds between registry reads, 1..10")
    parser.add_argument("--replay", type=Path, help="read a local syslog instead of opening USB")
    parser.add_argument("--ips", type=Path, help="summarize a local crash report alongside --replay")
    parser.add_argument("--out", type=Path, help="write a new private JSON file instead of stdout")
    args = parser.parse_args()
    if not 0 <= args.seconds <= 180 or not 1 <= args.interval <= 10 or (args.replay and args.seconds):
        parser.error("invalid capture duration/interval or replay with live options")
    if args.out and args.out.exists():
        parser.error("output already exists")
    if args.ips and not args.replay:
        parser.error("--ips requires --replay")
    if args.replay:
        events = Events()
        with args.replay.open("rb") as f:
            read_stream(f, events)
        result = {"mode": "replay", "events": events.result()}
        if args.ips:
            result["local_crash"] = crash_summary(args.ips)
    else:
        result = live(latest_profile() if args.profile == "auto" else args.profile, args.seconds, args.interval)
    write_result(args.out, result)
    if result.get("complete") is False:
        sys.exit("incomplete capture: " + result["interrupted"])


if __name__ == "__main__":
    try:
        main()
    except DiagnosticError as exc:
        sys.exit(str(exc))
    except OSError:
        sys.exit("file or diagnostic tool unavailable")
    except KeyboardInterrupt:
        sys.exit(130)
