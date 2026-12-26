"""Keep the cam18 ISP and renderer. Use the K70 local audio endpoint policy."""
from pathlib import Path
import os, json, subprocess, sys, shutil
import build_live120cam18_addon as base

HERE = Path(__file__).resolve().parent
SRC = HERE.parents[1] / 'src/UniXNU-fuxi'
CACHE = Path('/Volumes/data2/dev/K70-iOS27-build-cache-20261217')


def build_audio(*,cam21=False):
    os.umask(0o077)
    assert os.path.ismount('/Volumes/data2')
    stage = CACHE / ('local-audio-21' if cam21 else 'local-audio-19')
    for name in ['scripts/build-audio-hal.py', 'hal/Info.plist', 'package/ShengAudioAbi.h']:
        dst = stage / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SRC/name, dst)
    shutil.copyfile(HERE/'K70AudioRoutes19.h',stage/'hal/K70AudioRoutes19.h')
    original = (SRC/'hal/ShengAudioPlugIn.c').read_text()
    key = '    if (!CFEqual(type, kAudioServerPlugInTypeUUID)) return NULL;'
    assert original.count(key) == 1
    out = original.replace('#include "ShengAudioAbi.h"', '''#include "ShengAudioAbi.h"
#define K70_AUDIO_ROUTE_SETUP 1
#include "K70AudioRoutes19.h"''')
    (stage/'hal/ShengAudioPlugIn.c').write_text(out.replace(key,key+'\n    K70ConfigureLocalAudio();'))
    product = stage/'out'
    subprocess.run([sys.executable, '-B',str(stage/'scripts/build-audio-hal.py'),str(product),'ios27'],check=True)
    binary = product/'ShengAudio.driver/ShengAudio'
    assert b'[k70-route19]' in binary.read_bytes()
    assert b'EndpointManagerDenyList' in binary.read_bytes()
    assert json.loads((product/'report.json').read_text())['target']=='ios27'
    return product


if __name__ == '__main__':
    audio=build_audio()
    base.main(routes19=audio)
