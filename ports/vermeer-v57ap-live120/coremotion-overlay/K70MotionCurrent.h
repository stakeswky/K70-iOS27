// SPDX-License-Identifier: BSD-2-Clause-Patent
// Bounded, read-only snapshot of an already accepted physical report.
// There is no timer, interpolation, synthesis or last-known-good replay.
// The single SSC worker publishes. Calls may overlap an OS read or stop.
#pragma once
#include "K70MotionFeature.h"
namespace K70Motion {
struct Current {
    struct Sample {
        uint64_t sensor,arrival;
        unsigned stamp,slot,epoch,interval;
        Payload raw;
    };
    uint64_t sensor=0,arrival=0;
    unsigned version=0,slot=0,epoch=0,period=0,stopped=0;
    int32_t axis[3]={};
    template<class T> static T load(const T &v){return __atomic_load_n(&v,__ATOMIC_SEQ_CST);}
    template<class T> static void put(T &v,T n){__atomic_store_n(&v,n,__ATOMIC_SEQ_CST);}
    void close(){put(stopped,1u);}
    static bool input(unsigned which,unsigned gen,unsigned interval){
        return Period::slotEnabled(which) && gen && interval && interval<=100000;
    }
    bool publish(unsigned which,unsigned gen,unsigned interval,uint64_t ticks,
                 uint64_t us,const Payload &p){
        if(!input(which,gen,interval) || !ticks || !us || load(stopped))return false;
        const unsigned seq=load(version);
        if((seq&1) || seq>UINT32_MAX-2u || (seq && (load(slot)!=which ||
           gen<load(epoch) || us<load(arrival) || (gen==load(epoch) && ticks<=load(sensor)))))return false;
        put(version,seq+1u);
        put(sensor,ticks);put(arrival,us);put(slot,which);put(epoch,gen);put(period,interval);
        for(unsigned k=0;k<3;k++)put(axis[k],p.axis[k]);
        put(version,seq+2u);
        return !load(stopped);
    }
    bool valid(const Sample &v,unsigned which,unsigned gen,unsigned interval,uint64_t us)const{
        return v.stamp && !(v.stamp&1) && input(which,gen,interval) && v.sensor && v.arrival &&
            v.epoch==gen && v.slot==which && v.interval==interval && us>=v.arrival &&
            us-v.arrival<=interval && !load(stopped) && v.stamp==load(version);
    }
    bool copy(unsigned which,unsigned gen,unsigned id,uint64_t length,unsigned interval,
              uint64_t now,Sample &dst)const{
        if(id || length!=sizeof(Payload) || !input(which,gen,interval) || load(stopped))return false;
        Sample v{};
        v.stamp=load(version);
        if(!v.stamp || (v.stamp&1))return false;
        v.sensor=load(sensor);v.arrival=load(arrival);v.slot=load(slot);
        v.epoch=load(epoch);v.interval=load(period);
        for(unsigned i=0;i<3;i++)v.raw.axis[i]=load(axis[i]);
        if(!valid(v,which,gen,interval,now))return false;
        dst=v;
        return true;
    }
};

// Seqlock-protected latest physical report for discrete on-change streams:
//   - slot 2 (ALS):         4-byte int32_t millilux
//   - slot 3 (Proximity):   1-byte uint8_t near/far
//   - slot 5 (Orientation): 9-byte OrientationReport {mask, monotonic mach_absolute_time()}
// Supports IOHIDDevice::getReport(kIOHIDReportTypeInput) on initial query / resubscribe
// without synthesizing values prior to the first physical SSC sample.
struct DiscreteCurrent {
    static constexpr size_t kMaxBytes = 12;
    unsigned version = 0, slot = 0, epoch = 0, len = 0, stopped = 0;
    uint8_t raw[kMaxBytes] = {};

    template<class T> static T load(const T &v) { return __atomic_load_n(&v, __ATOMIC_SEQ_CST); }
    template<class T> static void put(T &v, T n) { __atomic_store_n(&v, n, __ATOMIC_SEQ_CST); }
    void close() { put(stopped, 1u); }

    static size_t expectedLen(unsigned which) {
        if (which == 2u) return sizeof(int32_t);
        if (which == 3u) return sizeof(uint8_t);
        if (which == 5u) return sizeof(OrientationReport);
        return 0;
    }

    bool publish(unsigned which, unsigned gen, const void *bytes, size_t n) {
        const size_t want = expectedLen(which);
        if (!want || n != want || !gen || !bytes || load(stopped)) return false;
        const unsigned seq = load(version);
        if ((seq & 1u) || seq > UINT32_MAX - 2u || (seq && (load(slot) != which || gen < load(epoch))))
            return false;
        put(version, seq + 1u);
        put(slot, which);
        put(epoch, gen);
        put(len, unsigned(n));
        const auto *src = static_cast<const uint8_t *>(bytes);
        for (size_t i = 0; i < n; i++) put(raw[i], src[i]);
        put(version, seq + 2u);
        return !load(stopped);
    }

    bool copy(unsigned which, unsigned gen, unsigned id, uint64_t length, void *dst) const {
        const size_t want = expectedLen(which);
        if (!want || id || length != want || !gen || !dst || load(stopped)) return false;
        const unsigned seq0 = load(version);
        if (!seq0 || (seq0 & 1u)) return false;
        const unsigned s = load(slot), e = load(epoch), n = load(len);
        uint8_t tmp[kMaxBytes] = {};
        for (size_t i = 0; i < want; i++) tmp[i] = load(raw[i]);
        const unsigned seq1 = load(version);
        if (seq0 != seq1 || load(stopped) || s != which || e != gen || n != want) return false;
        memcpy(dst, tmp, want);
        return true;
    }
};
}
