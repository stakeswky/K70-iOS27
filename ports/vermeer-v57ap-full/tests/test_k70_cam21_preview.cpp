// SPDX-License-Identifier: GPL-3.0-or-later
// Exercise the dimensions negotiated on 24A446, including padding and turns.
#include <cassert>
#include <cstdio>
#include <vector>
#include <algorithm>
#include "K70CameraDemosaicV7.h"
int main() {
    const unsigned w=3280,h=2464,stride=4100;
    std::vector<uint8_t> raw(h*stride);
    for(unsigned y=0;y<h;y++) {
        auto line=raw.data()+y*stride;
        for(unsigned x=0;x<w;x+=4){
            uint8_t v=(uint8_t)(34+y*145/h+x*32/w);
            memset(line+5*(x/4),v,4);
        }
    }
    K70RawFrameDesc src{};
    src.data=raw.data();src.dataBytes=raw.size();src.width=w;src.height=h;
    src.stride=stride;src.blackLevel=64;src.fastPreview=true;
    src.zoomFactor=1;src.ldcK1=-0.18f;src.ldcK2=0.02f;
    for(unsigned width: {960u,1280u,968u}) {
        unsigned height=720,pitch=width+24;
        std::vector<uint8_t> y(height*pitch+32,0xee),uv(height/2*pitch+32,0xee);
        std::vector<int64_t> times;
        for (unsigned j=0;j<96;j++) {
            src.quarterTurns=j<32 ? j&3 : 0;src.bayerOrder=(j>>2)&3;src.mirrorX=j<32 && (j&16)!=0;
            auto start=k70_now_us();
            assert(k70_raw10_to_nv12_ex(&src,y.data(),pitch,uv.data(),pitch,width,height,j%2==0));
            if(j>=32) times.push_back(k70_now_us()-start);
            auto mm=std::minmax_element(y.begin()+pitch*20,y.begin()+pitch*21-24);
            assert(*mm.first>0 && *mm.second>*mm.first);
            if(j==0) assert(y[10*pitch+width/2]<y[(height-10)*pitch+width/2]);
            for(unsigned k=0;k<height;k++)for(unsigned i=width;i<pitch;i++) {
                assert(y[k*pitch+i]==0xee);
                if(k<height/2) assert(uv[k*pitch+i]==0xee);
            }
            for(unsigned i=0;i<32;i++) assert(y[height*pitch+i]==0xee && uv[(height/2)*pitch+i]==0xee);
        }
        std::sort(times.begin(),times.end());
        printf("PASS width=%u h=720 32 transforms + 64 stable frames, padding/turns/mirror/Bayer median(us)=%lld p95=%lld\n",
            width,(long long)times[32],(long long)times[60]);
    }
    k70_demosaic_v7_release_cache();
}
