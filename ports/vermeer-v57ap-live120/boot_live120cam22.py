"""Offline preflight by default. An explicit temporary boot includes a bounded USB self-check."""
import argparse
from pathlib import Path
import runpy

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ram-boot", action="store_true")
    args = parser.parse_args()
    checked = runpy.run_path(str(Path(__file__).with_name("boot_live120cam21.py")),
                             init_globals={"K70_CAM22": True},
                             run_name="__main__" if args.ram_boot else "offline_check")
    print("OFFLINE_CHECK", checked["role"], checked["spec"]["sha256"])
