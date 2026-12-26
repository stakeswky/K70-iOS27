"""Shared rules for K70 live camera images, boot receipts and USB readings."""
import re

KEY = "K70HealthV1"
ROLE = re.compile(r"live120cam(?:21diag|(?:2[1-9]|[3-9][0-9]|[1-9][0-9]{2,}))")


def needs_health(name):
    # Accept either the role alone or the canonical batch + variant name.
    for number, suffix in re.findall(r"(?:^|-)live120cam([0-9]+)([a-z]*)", name.lower()):
        if int(number) >= 22 or (number == "21" and suffix == "diag"):
            return True
    return False


def check_health_marker(name, kernel):
    if needs_health(name) and KEY.encode() not in kernel:
        raise ValueError("mandatory K70HealthV1 property missing from camera kernel")


def check_trial(role, build, proof):
    """Require matching evidence before switching the bound phone out of Android."""
    if not (ROLE.fullmatch(role) and needs_health(role) and proof.get("role") == role
            and proof.get("diagnostic_snapshot") == KEY
            and proof.get("variant") == build["variant"]
            and proof.get("sha256") == build["sha256"]
            and re.fullmatch("[0-9a-fA-F]{40}", proof.get("usb_serial_udid", ""))
            and int(proof["usb_serial_udid"], 16)):
        raise ValueError("mismatched diagnostic camera trial")
    return proof["usb_serial_udid"]
