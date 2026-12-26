// K70 cam18 host checks for the actual ALS and scaler admission policies.
#include <cassert>
#include <cstdio>
#include "K70CameraBudget18.h"
#include "K70AmbientPolicy.h"
#include "K70MotionReport.h"

int main() {
    K70Ambient::State s{};
    uint64_t now = 0;
    auto next = [&](uint32_t lux, bool on=true, uint64_t manual=0) {
        now += 50000000;
        return s.update(now,lux,on,manual);
    };
    uint32_t result=0;
    for (int i=0; i<6; ++i) result+=next(26000);
    assert(result>=385 && result<675);
    for (int i=0; i<40; ++i) assert(!next(i%2 ? 25000 : 27000));
    for (int i=0; i<30; ++i) assert(!next(0,false));
    auto deadline=now+1500000000;
    for (int i=0; i<29; ++i) assert(!next(27000,true,deadline));
    for (int i=0; i<40; ++i) assert(!next(27000,true,deadline));
    uint32_t dark=0, light=0;
    for (int i=0; i<36; ++i) if (auto x=next(400)) dark=x;
    for (int i=0; i<36; ++i) if (auto x=next(800000)) light=x;
    assert(dark>=155 && dark<result && light>result && light<=2350);
    s.reset(false);
    for(int i=0; i<100; ++i) assert(!next(UINT32_MAX));
    s.reset(true);
    for(int i=0; i<10; ++i) assert(next(UINT32_MAX)<=2350);

    uint64_t budget=0;
    for(unsigned i=0;i<kK70PoolCount;++i) {
        auto shape=k70_output18(i,4032,3024,K70_PIXFMT_XF20);
        assert(k70_match18(shape,i==kK70Still?4032:1440,i==kK70Still?3024:1080,K70_PIXFMT_420F));
        if(i!=kK70Still) assert(!k70_match18(shape,4032,3024,K70_PIXFMT_420F));
        budget+=(uint64_t)shape.w*shape.h*3/2*shape.limit;
    }
    assert(budget<72ull*1024*1024);
    auto hd=k70_output18(kK70Primary,3840,2160,K70_PIXFMT_X420);
    assert(k70_match18(hd,1920,1080,K70_PIXFMT_420V));
    auto small=k70_output18(kK70Secondary,640,480,K70_PIXFMT_420F);
    assert(small.w==640 && small.h==480);
    K70Motion::OrientationTracker tr{};
    int32_t portrait[3]={0,9807,0},landscape[3]={9807,0,0},mask=0;
    uint8_t state=0;
    uint64_t tm=1;
    auto rotate=[&](int32_t *v){tm+=192000;return tr.update(tm,v,3,state,mask);};
    for(int i=0;i<30;i++) rotate(portrait);
    assert(state==1);
    for(int i=0;i<6;i++) assert(!rotate(landscape));
    assert(!rotate(portrait));
    for(int i=0;i<7;i++) assert(!rotate(landscape));
    assert(rotate(landscape) && state==3);
    for(int i=0;i<100;i++) assert(!rotate(landscape));
    for(int i=0;i<7;i++) assert(!rotate(portrait));
    assert(rotate(portrait) && state==1);
    printf("PASS cam18 dark=%u light=%u nominal YUV bytes=%llu; quarter-turn dwell checked\n",dark,light,(unsigned long long)budget);
}
