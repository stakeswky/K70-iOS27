#!/bin/bash
set -euo pipefail
set -x
P=ports/vermeer-v57ap-full
K="$P/package"
U=src/UniXNU-fuxi/package
W="$(mktemp -d)"
trap 'rm -f "$W"/{auth.o,geni.o,rpmh.o,test}; rmdir "$W"' EXIT
inc=(-I"$K" -I"$P/tools" -I"$U" -Isrc/UniXNU/kits/ArmSmmu4K -Wall -Wextra -Werror)
python3 -B "$P/tests/test_k70_cam_handoff.py"
python3 -B "$P/tests/test_k70_armcpu_park.py"
python3 -B "$P/tests/test_k70_panel_parser.py"
python3 -B "$P/tests/test_k70_usb_inventory.py"
python3 -B "$P/tests/test_k70_diag.py"
xcrun clang++ -std=c++17 "${inc[@]}" "$P/tests/test_k70_diag_snapshot.cpp" -o "$W/test"
"$W/test"
xcrun clang++ -std=c++17 "${inc[@]}" -Iports/vermeer-v57ap-live120 "$P/tests/test_k70_cam22.cpp" -o "$W/test"
"$W/test"
bash "$P/tests/run_cam23_checks.sh"
xcrun clang "${inc[@]}" -c "$K/K70ChargeAuth.c" -o "$W/auth.o"
xcrun clang "${inc[@]}" -c "$U/GeniI2c.c" -o "$W/geni.o"
xcrun clang "${inc[@]}" -c "$U/QcomRpmh.c" -o "$W/rpmh.o"
for stage in 1 2; do
    xcrun clang++ -std=c++17 "${inc[@]}" -DK70_WIDE_SELECT=$stage "$P/tests/test_k70_cam_wide_vote.cpp" "$W/rpmh.o" -o "$W/test"
    "$W/test"
done
xcrun clang "${inc[@]}" "$P/tests/test_k70_qrtr_resume.c" "$K/QcomQrtr.c" -o "$W/test"
"$W/test"
receiver=(ram_scratch cam_phy cam_settle cam_dphy cam_prepare cam_arm_fail cam_buffers imx355_dma cam_transfer panel_trace panel_follow ssc_minimum cam_aux_cci cam_wide_power)
# Compile the actual MMIO adapter, including its AArch64 DSB barriers.
if [[ "$(uname -m)" == arm64 || "$(uname -m)" == aarch64 ]]; then
    receiver+=(cam_mapped cam_arm cam_timing cam_fixed cam_irq_queue cam_irq_port cam_dry cam_dry_fail cam_sealed cam_sealed_fail)
fi
for suite in wifi_rssi_bounds metal_limits frame_stats charge_ring charge_auth round2 capture_paths goodix_digest route_view lease_status usb_policy "${receiver[@]}"; do
    xcrun clang++ -std=c++17 "${inc[@]}" "$P/tests/test_k70_$suite.cpp" "$W/auth.o" "$W/geni.o" -o "$W/test"
    "$W/test"
done
xcrun clang -std=c11 "${inc[@]}" "$P/tests/test_k70_usb_receipt.c" -o "$W/test"
"$W/test"
