#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/../../.."
P=ports/vermeer-v57ap-live120
F=ports/vermeer-v57ap-full
W=$(mktemp -d)
trap 'rm -f "$W"/{test,K70GeneratedDelivery.inc}; rmdir "$W"' EXIT
common=(-O2 -Wall -Wextra -Werror -Wno-unused-function -fblocks -fsanitize=undefined -fno-sanitize-recover=all -I"$P" -I"$F/camera" -I"$W" -DK70_CAM21=1 -DK70_CAM22=1 -DK70_720P_SCALERS=1)
for version in 22 23; do
    flags=("${common[@]}")
    if [[ $version == 23 ]]; then flags+=(-DK70_CAM23=1); fi
    echo "cam$version"
    xcrun clang -std=gnu17 "${flags[@]}" "$F/tests/test_k70_cam23_exposure.c" -framework IOKit -framework CoreFoundation -o "$W/test"
    "$W/test"
    bin/host python -B - "$P" "$W" "$version" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from cam22_isp import patch_source_v19
from cam23_isp import patch_source_v20
s = (patch_source_v20 if sys.argv[3] == '23' else patch_source_v19)(Path('src/UniXNU-fuxi/camera/FuxiIspCapture.m').read_text())
lo = s.index('static void fuxi_deliver_frame(')
hi = s.index('static void fuxi_stream_stop_timer_locked(',lo)
(Path(sys.argv[2])/'K70GeneratedDelivery.inc').write_text(s[lo:hi])
PY
    xcrun clang -fobjc-arc "${flags[@]}" "$F/tests/test_k70_cam23_queue.m" -framework CoreVideo -framework Foundation -framework CoreMedia -o "$W/test"
    "$W/test"
done
xcrun clang++ -std=c++17 -fobjc-arc "${common[@]}" "$F/tests/test_k70_cam23_auto.mm" -framework Foundation -o "$W/test"
"$W/test"
