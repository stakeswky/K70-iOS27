"""Offline only. Inherit cam22 diagnostic and capture guards."""
from pathlib import Path
import runpy

if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).with_name("build_live120cam18.py")),
                   init_globals={"K70_LOCAL_AUDIO": True, "K70_CAM20": True, "K70_CAM21": True,
                                 "K70_CAM22": True, "K70_CAM23": True}, run_name="__main__")
