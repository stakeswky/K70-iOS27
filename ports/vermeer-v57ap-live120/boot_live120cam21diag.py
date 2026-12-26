"""Offline check by default. Only --ram-boot runs the guarded temporary trial."""
import argparse
from pathlib import Path
import runpy

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ram-boot", action="store_true", help="request the standard temporary K70 boot")
    args = parser.parse_args()
    checked = runpy.run_path(str(Path(__file__).with_name("boot_live120cam21.py")),
                             init_globals={"K70_DIAGNOSTIC_SNAPSHOT": True},
                             run_name="__main__" if args.ram_boot else "offline_check")
    print("OFFLINE_CHECK", checked["role"], checked["spec"]["sha256"])
