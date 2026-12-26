"""Keep cam21 Metal and audio. Use the bounded, capture-specific cam22 ISP."""
from build_live120cam19_addon import base, CACHE

if __name__ == "__main__":
    base.main(routes19=CACHE / "local-audio-21/out", cam20=True, cam21=True, cam22=True)
