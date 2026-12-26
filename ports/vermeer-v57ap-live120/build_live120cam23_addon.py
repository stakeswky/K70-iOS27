"""Create a separate camera and brightness candidate retaining the cam21 audio route."""
from build_live120cam19_addon import base, CACHE

if __name__ == "__main__":
    base.main(routes19=CACHE / "local-audio-21/out", cam20=True, cam21=True, cam22=True, cam23=True)
