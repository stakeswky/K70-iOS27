// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once
#include "K70CameraHalPolicy.h"

enum { kK70Primary, kK70Secondary, kK70Intermediate, kK70Still, kK70PoolCount };
typedef struct { uint32_t w,h,fmt,limit; } K70Output18;
static inline K70Output18 k70_output18(unsigned channel, uint32_t w, uint32_t h, uint32_t fmt) {
    int32_t x = (int32_t)w, y = (int32_t)h;
    if (channel != kK70Still)
#if defined(K70_720P_SCALERS)
        k70_cap_preview_dims(x,y,1280,720,&x,&y);
#else
        k70_cap_preview_dims(x,y,1920,1080,&x,&y);
#endif
    K70Output18 out = {(uint32_t)x, (uint32_t)y, k70_sanitize_sdr_pixfmt(fmt),
                       channel == kK70Primary ? 7u : channel == kK70Secondary ? 6u : 2u};
    return out;
}
static inline bool k70_match18(K70Output18 p, uint32_t w,uint32_t h,uint32_t fmt) {
    return p.w==w && p.h==h && p.fmt==fmt;
}
