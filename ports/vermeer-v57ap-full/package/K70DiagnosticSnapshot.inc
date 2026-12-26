// SPDX-License-Identifier: BSD-2-Clause-Patent
// Called by IORegistry serialization. No user arguments, register access,
// stream creation, timers, or logging. Never publish entire stats arrays:
// adjacent slots in those arrays can hold addresses or hardware identifiers.
extern "C" {
void k70_cam_live_status(uint64_t out[5]);
extern volatile int32_t native_video_stats[24];
extern volatile int32_t k70_sensor_stats[8];
extern volatile uint32_t native_adreno_submit_ibs[4];
extern volatile uint32_t native_adreno_fence_wait[8];
}

static bool k70SerializeHealth(void *, void *, OSSerialize *stream) {
    // Little-endian V1, 32 words, paired with tools/k70_diag.py.
    // Policy values share a lock. Device counters are independent observations.
    uint32_t w[32];
    w[0] = 0x3144374bu; // K7D1
    w[1] = sizeof w;
    w[2] = (uint32_t)(continuousNs() / 1000000);
    IOLockLock(gPolicyLock);
    w[3] = (uint32_t)__atomic_load_n(&gDisplayPowered, __ATOMIC_RELAXED)
         | ((uint32_t)gAmbient.enabled << 1) | ((uint32_t)gAmbient.initialized << 2);
    w[4] = gAmbient.filtered;
    w[5] = gAmbient.anchor;
    w[6] = gAmbient.selected;
    w[7] = gPolicy.sliderCount;
    w[8] = gPolicy.autoCount;
    w[9] = gPolicy.holdoffIgnoredCount;
    w[10] = __atomic_load_n(&gLastLit, __ATOMIC_RELAXED);
    IOLockUnlock(gPolicyLock);
    w[11] = (uint32_t)native_backlight_stats[2]; // last successful DCS brightness
    w[12] = (uint32_t)native_backlight_stats[7];
    w[13] = (uint32_t)native_backlight_stats[8];
    w[14] = (uint32_t)native_backlight_stats[9];
    w[15] = (uint32_t)native_backlight_stats[10];
    w[16] = (uint32_t)k70_sensor_stats[0];
    w[17] = (uint32_t)k70_sensor_stats[6];
    uint64_t cam[5] = {};
    k70_cam_live_status(cam);
    w[18] = (uint32_t)cam[0];
    w[19] = (uint32_t)cam[2];
    w[20] = (uint32_t)(cam[2] >> 32);
    w[21] = (uint32_t)cam[3];
    w[22] = (uint32_t)((cam[4] >> 8) & 1u);
    w[23] = (uint32_t)native_video_stats[0];
    w[24] = (uint32_t)native_video_stats[3];
    w[25] = (uint32_t)native_video_stats[5];
    w[26] = (uint32_t)native_video_stats[6];
    w[27] = (uint32_t)native_video_stats[7];
    w[28] = (uint32_t)native_video_stats[17];
    w[29] = native_adreno_submit_ibs[0];
    w[30] = native_adreno_fence_wait[0];
    w[31] = native_adreno_fence_wait[1];
    // Only after dropping the policy lock may we allocate or serialize.
    OSData *data = OSData::withBytes(w, sizeof w);
    if (!data) return false;
    const bool ok = data->serialize(stream);
    data->release();
    return ok;
}
