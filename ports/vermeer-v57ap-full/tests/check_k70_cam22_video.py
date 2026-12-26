"""Verify every decoded frame and every second of the generated test tone."""
import array
import json
import subprocess
import sys


def verify(file, tone):
    streams = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_streams", "-of", "json", file]))["streams"]
    video, = [s for s in streams if s["codec_type"] == "video"]
    assert video["codec_name"] == "hevc" and (video["width"], video["height"]) == (960, 720)
    assert video["avg_frame_rate"] == "30/1" and float(video["duration"]) == 61
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", file]
    rows = subprocess.check_output(cmd+["-map", "0:v:0", "-f", "framemd5", "-"], text=True)
    frames = [line.split(",") for line in rows.splitlines() if not line.startswith("#")]
    assert len(frames) == int(video["nb_frames"]) == 1830
    assert len({row[-1] for row in frames}) == 1830
    assert [int(row[2]) for row in frames] == list(range(1830))
    print("PASS 1830 distinct frames, 30 fps, continuous PTS, 960x720 HEVC, 61 s")
    if not tone:
        return
    audio, = [s for s in streams if s["codec_type"] == "audio"]
    assert audio["codec_name"] == "aac" and int(audio["sample_rate"]) == 48000 and audio["channels"] == 1
    assert abs(float(audio["duration"])-61) < .05 and abs(float(audio["start_time"])) < .05
    pcm = array.array("h",subprocess.check_output(cmd+["-map", "0:a:0", "-f", "s16le", "-"]))
    assert abs(len(pcm)-48000*61) <= 2048
    for i in range(61):
        samples = pcm[i*48000:(i+1)*48000]
        assert max(samples)>2500 and min(samples)<-2500
        up = sum(a <= 0 < b for a,b in zip(samples,samples[1:]))
        assert 420 <= up <= 460, (i,up)
    print("PASS mono AAC, 48 kHz, decoded 440 Hz test tone in each of 61 seconds")


if __name__ == "__main__":
    verify(sys.argv[1],sys.argv[2]=="realtime")
