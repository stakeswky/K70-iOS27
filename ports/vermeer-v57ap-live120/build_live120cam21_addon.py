"""Build final K70 cam21 addon with local audio and bounded movie settings."""
from build_live120cam19_addon import base, build_audio

if __name__ == "__main__":
    base.main(routes19=build_audio(cam21=True),cam20=True,cam21=True)
