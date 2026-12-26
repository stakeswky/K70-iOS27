#!/bin/bash
# Mac only. Synthetic signals, no camera, microphone, media library or phone.
set -euo pipefail
umask 077
cd "$(dirname "$0")/../../.."
F=ports/vermeer-v57ap-full
P=ports/vermeer-v57ap-live120
W=$(mktemp -d)
trap 'rm -f "$W"/{test,stress.mov,realtime.mov}; rmdir "$W"' EXIT
common=(-O2 -Wall -Wextra -Werror -Wno-unused-function -fblocks -fsanitize=undefined -fno-sanitize-recover=all -I"$P" -I"$F/package" -DK70_CAM22=1 -DK70_CAM21=1)
av=(-fobjc-arc -framework CoreVideo -framework CoreMedia -framework CoreFoundation -framework Foundation -framework AVFoundation -framework VideoToolbox)
xcrun clang++ -std=c++17 "${common[@]}" "$F/tests/test_k70_cam21_preview.cpp" -o "$W/test"
"$W/test"
for name in cam22_pool cam21_still compressor21; do
    xcrun clang "${common[@]}" "${av[@]}" "$F/tests/test_k70_$name.m" -o "$W/test"
    "$W/test"
done
xcrun clang++ -std=c++17 "${common[@]}" "${av[@]}" -framework CoreImage -framework CoreGraphics -framework Metal -framework ImageIO "$F/tests/test_k70_cam22_photo.mm" -o "$W/test"
"$W/test"
for mode in stress realtime; do
    extra=(-framework AudioToolbox)
    if [[ $mode == realtime ]]; then extra+=(-DK70_TEST_MONO22=1); fi
    xcrun clang "${common[@]}" "${av[@]}" "${extra[@]}" "$F/tests/test_k70_cam21.m" -o "$W/test"
    "$W/test" "$W/$mode.mov" "$mode"
    bin/host python -B "$F/tests/check_k70_cam22_video.py" "$W/$mode.mov" "$mode"
done
