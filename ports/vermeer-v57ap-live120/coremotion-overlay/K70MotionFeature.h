// SPDX-License-Identifier: BSD-2-Clause-Patent
// HID Sensor Property: Report Interval (0x20, 0x030e) in microseconds.
// An observed physical configuration is the only source of this property.
// The input report remains an unnumbered, three-axis, 12 byte report.
#pragma once
#include "K70MotionReport.h"
namespace K70Motion {
struct FeatureDescriptor {
    uint8_t data[80];unsigned n;
    bool build(unsigned slot,bool configured){
        Descriptor base={};n=0;
        if(!base.build(slot) || !base.n || base.data[base.n-1]!=0xc0)return false;
        const bool accepts=slot==0 || slot==1;
        if(configured!=accepts)return false;
        if(!accepts){n=base.n;memcpy(data,base.data,n);return true;}
        // Unit is SI seconds x 10^-6. This is not an extra input axis.
        const uint8_t tail[]={0x0a,0x0e,3,0x15,1,0x27,0x00,0xca,0x9a,0x3b,0x55,0x0a,
                             0x66,1,0x10,0x75,32,0x95,1,0xb1,2,0xc0};
        const bool nested=base.n>=2 && base.data[base.n-2]==0xc0;
        const unsigned keep=nested?base.n-2:base.n-1;
        if(keep+sizeof tail+(nested?1u:0u)>sizeof data)return false;
        n=keep;memcpy(data,base.data,n);memcpy(data+n,tail,sizeof tail);n+=sizeof tail;
        if(nested)data[n++]=0xc0;
        return true;
    }
};
struct Period {
    uint64_t stamp=0;
    static bool slotEnabled(unsigned slot){return slot==0 || slot==1;}
    bool publish(unsigned slot,unsigned epoch,uint32_t us){
        if(!epoch || !slotEnabled(slot) || !us || us>1000000000u)return false;
        uint64_t value=uint64_t(epoch)<<32|us;
        __atomic_store_n(&stamp,value,__ATOMIC_RELEASE);return true;
    }
    void revoke(){__atomic_store_n(&stamp,0ull,__ATOMIC_RELEASE);}
    uint32_t current(unsigned slot,unsigned epoch,unsigned id,uint64_t size) const{
        const auto s=__atomic_load_n(&stamp,__ATOMIC_ACQUIRE);
        if(!slotEnabled(slot) || !epoch || (s>>32)!=epoch || id || size!=sizeof(uint32_t))return 0;
        return uint32_t(s);
    }
};
}
