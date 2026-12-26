// SPDX-License-Identifier: GPL-3.0-or-later
// Use the actual snapshot and frame gates with a deterministic, staged RAW10 source.
#include <assert.h>
#include <stdio.h>
#include <IOKit/IOKitLib.h>
#include "K70CameraShm.h"
static struct K70CamShmHeader header;
static uint8_t raw[80*64];
static uint64_t ready;
static unsigned copies;
static kern_return_t feed(io_connect_t client, uint32_t selector, const uint64_t *in,
                          uint32_t count, uint64_t *out, uint32_t *outCount) {
    assert(client == 1);
    if (selector == K70_CAM_SEL_STOP_STREAM) return KERN_SUCCESS;
    assert(selector == K70_CAM_SEL_ACQUIRE_FRAME && count == 1 && *outCount == 9);
    if (!ready) return kIOReturnNoMedia;
    if (*in == ready) return kIOReturnStillOpen;
    ++copies;
    header.hostNs = 1000 * ready;
    header.seq = ready;
    memset(raw,(int)(ready % 240) + 1,sizeof raw);
    const uint64_t r[9] = {ready,2,64,64,80,0,64,1,ready};
    memcpy(out,r,sizeof r);
    return KERN_SUCCESS;
}
#define IOConnectCallScalarMethod feed
#include "K70CameraClientV7.h"
static bool render(const K70RawFrameDesc *frame, void *unused) {
    (void)unused;
    assert(frame->data && frame->data != raw && frame->dataBytes == sizeof raw);
    assert(frame->data[0] == raw[0] && frame->data[sizeof raw-1] == raw[sizeof raw-1]);
    return true;
}
static bool take(bool preview) {
    bool fresh=false;
    uint64_t seq=0,host=0;
    bool ok=k70_cam_with_real_frame_v8(false,true,preview,1,0,0,&seq,NULL,NULL,&host,&fresh,render,NULL);
    if (ok) assert(fresh && seq==ready && host==header.hostNs);
    return ok;
}
int main(void) {
    gK70CamConn=1;
    gK70CamActiveSlot=2;
    gK70CamBuf=raw;
    gK70CamBufLen=sizeof raw;
    gK70CamHdr=&header;
    assert(!take(true) && !take(false));
    unsigned previews=0,stills=0;
    for (ready=1; ready<=300; ++ready) {
        if (ready%2) { stills+=take(false); previews+=take(true); }
        else { previews+=take(true); stills+=take(false); }
        assert(!take(true) && !take(false));
    }
    printf("300 exposures, preview=%u still=%u staged_copies=%u\n",previews,stills,copies);
    assert(copies==300);
#ifdef K70_CAM23
    assert(previews==300 && stills==300);
    k70_cam_stop(false);
    assert(!take(true));
    gK70CamActiveSlot=2;
    ready=300; // Same number, new stream.
    assert(take(true) && take(false));
    ++ready;
    assert(take(true));
    gK70StagedUs-=50000;
    assert(!take(false)); // Never label an old shared exposure fresh.
    ++ready;
    assert(take(false) && take(true));
#else
    assert(previews==150 && stills==150);
#endif
    k70_cam_stop(false);
    return 0;
}
