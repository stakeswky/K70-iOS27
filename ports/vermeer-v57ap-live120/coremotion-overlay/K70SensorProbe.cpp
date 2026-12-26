// SPDX-License-Identifier: BSD-2-Clause-Patent
// Real K70 (vermeer / SM8550) ADSP SSC SEE Sensor client over QRTR (QMI service 0x190 = 400).
// Hardware sensors verified on live K70 (SOURCE_LIVE_DEVICE):
//   - STMicro lsm6dsv (accel + gyro, SSC SPI bus 3)
//   - AMS/OSRAM TCS3720ALSPRX (ambient_light + proximity, SSC I2C bus 4 @ 0x39)
//   - QST qmc630x (mag, SSC I2C bus 2 @ 0x2c)
// Pure integer IEEE-754 float32 -> milli-unit conversion (compatible with -mgeneral-regs-only).
#include <IOKit/IOLib.h>
#include <kern/debug.h>
#include <kern/thread.h>
#include <pexpert/pexpert.h>
#include <stdint.h>
#include <string.h>
#include "QcomQrtr.h"
#include <kern/clock.h>
#include "K70SscWire.h"
#include "K70SscAttribute.h"
#include "K70SscAux.h"
#include "K70SscBatch.h"
#include "K70MotionReport.h"
extern "C" void k70_backlight_ambient(int32_t mlux);
#ifndef K70_MAG_PROFILE
#define K70_MAG_PROFILE 0
#endif
static_assert(K70_MAG_PROFILE>=0 && K70_MAG_PROFILE<=4,"unknown QMC630x profile");
#if K70_MAG_PROFILE==3 || K70_MAG_PROFILE==4
#if !defined(K70_SSC_ROUTE_TEST) || K70_SSC_ROUTE_TEST!=7 || !defined(K70_MOTION_INTERVAL)
#error The physical magnetometer comparison is only for isolated SSC profile 7
#endif
#include "K70SscMinimum.h"
#endif

extern "C" {
extern volatile int32_t native_qrtr_stats[16];
#if defined(K70_MOTION_INTERVAL)
int k70_motion_report_configured(unsigned,unsigned,uint64_t,const int32_t *,unsigned,int32_t);
#else
int k70_motion_report(unsigned,unsigned,uint64_t,const int32_t *,unsigned);
#endif
int k70_qrtr_register_port(uint32_t port, QcomQrtrReceive receive, void *context);
int k70_qrtr_find_service(uint32_t service, uint32_t *node_out, uint32_t *port_out, uint32_t *inst_out);
int k70_qrtr_send_pkt(uint32_t from_port, uint32_t node, uint32_t port, const uint8_t *data, uint32_t length);
void k70_qrtr_dump_all_services(void);
void k70_rpc_status(void);
int k70_adsp_attach_sensors(int32_t *);
uint32_t k70_qrtr_epoch(void);

// [0] stage (0 init, 1 disabled, 2 wait qrtr, 3 pd_spawn_tried, 4 svc_found, 5 suid_queried, 6 streaming, <0 err)
// [1] ssc_node, [2] ssc_port, [3] sensorspd_rpc_ret, [4] qmi_tx, [5] qmi_rsp, [6] qmi_ind,
// [7] suid_found_mask (bit0=accel, bit1=gyro, bit2=als, bit3=prox, bit4=mag, bit5=registry)
volatile int32_t k70_sensor_stats[8];
}

namespace {

constexpr uint32_t kSscService = 0x190u;  // 400 = QMI_SERVICE_SSC (SNS_CLIENT_SVC)
constexpr uint32_t kClientPort = 0x420u;
constexpr uint16_t kQmiMsgControl = 0x0020u;
constexpr uint16_t kQmiIndSmall   = 0x0021u;
constexpr uint16_t kQmiIndLarge   = 0x0022u;

constexpr uint64_t kSuidLookupLow  = 0xababababababababULL;
constexpr uint64_t kSuidLookupHigh = 0xababababababababULL;
constexpr uint32_t kMsgSuidReq     = 512u;
constexpr uint32_t kMsgSuidResp    = 768u;
constexpr uint32_t kMsgEnableCont  = 513u;
constexpr uint32_t kMsgEnableOnChg = 514u;
constexpr uint32_t kMsgMeasProx    = 769u;

enum SensorIdx { kAcc = 0, kGyro = 1, kAls = 2, kProx = 3, kMag = 4, kReg = 5, kMagCal = 6, kLightAux = 7, kProxLogical = 8, kNumSensors = 9 };
static bool alsStream=false,magNoWake=false,withAux=false;
static bool compareProximity=false;
static K70Ssc::ProximityComparison logicalProx={};
static bool fieldOnly=false;
static uint32_t fieldCounts[4];
static uint32_t epochSeen,boundInst,dropCount,configured,sampled;
#if K70_MAG_PROFILE==2
static K70Ssc::DispatchReceipt magDispatch;
static unsigned invalidHeaders,unmatchedHeaders;
#endif
static const char *kSensorNames[kNumSensors] = {
    "accel", "gyro", "ambient_light", "proximity_cal_strm", "mag", "registry", "mag_cal", "ambient_light_cal_strm", "proximity"
};

struct SensorSlot {
    uint64_t lookup,client,last,firstNs,lastNs,candidates[4][2];unsigned count;
    K70Ssc::Attributes attrs;
    K70Ssc::PhysicalConfig physical;
    uint64_t attrClient;
    unsigned candidate,seen,match,enableTxn,offer,configBytes;
    bool lookupReady,hasSuid,attrReady,ready,confirmed;
    bool enabled;
    uint64_t suidLow;
    uint64_t suidHigh;
    uint32_t samples,aux,auxBad;uint64_t auxLast;
    int32_t vMilli[4];  // decoded milli-units (milli-m/s^2, milli-rad/s, milli-lux, milli-uT)
    uint32_t nVals;
};

static SensorSlot gSensors[kNumSensors];
static uint32_t gSscNode = 0, gSscPort = 0;
static uint16_t gTxId = 1;

inline void put16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
inline void put32(uint8_t *p, uint32_t v) { put16(p, (uint16_t)v); put16(p + 2, (uint16_t)(v >> 16)); }
inline void put64(uint8_t *p, uint64_t v) { put32(p, (uint32_t)v); put32(p + 4, (uint32_t)(v >> 32)); }
inline uint16_t get16(const uint8_t *p) { return (uint16_t)(p[0] | ((uint16_t)p[1] << 8)); }
inline uint32_t get32(const uint8_t *p) { return (uint32_t)get16(p) | ((uint32_t)get16(p + 2) << 16); }
inline uint64_t get64(const uint8_t *p) { return (uint64_t)get32(p) | ((uint64_t)get32(p + 4) << 32); }

static K70Ssc::Pending pending[16];
unsigned pbPutVarint(uint8_t *dst, unsigned cap, unsigned pos, uint64_t v) {
    do {
        if (pos >= cap) return cap + 1;
        uint8_t b = (uint8_t)(v & 0x7fu);
        v >>= 7;
        if (v) b |= 0x80u;
        dst[pos++] = b;
    } while (v);
    return pos;
}

// Send QMI Control (0x0020) wrapping SscClientRequest protobuf to SSC service 0x190.
int sendSscRequest(uint64_t suidLow, uint64_t suidHigh, uint32_t msgId,
                   const uint8_t *innerMsg, uint32_t innerLen,unsigned slot,K70Ssc::Request op) {
    uint8_t pb[256];
    unsigned p = 0;
    // field 1: SscUid (18 bytes: 0x09 <fixed64 low> 0x11 <fixed64 high>)
    pb[p++] = (1u << 3) | 2u;
    pb[p++] = 18u;
    pb[p++] = (1u << 3) | 1u; put64(pb + p, suidLow); p += 8;
    pb[p++] = (2u << 3) | 1u; put64(pb + p, suidHigh); p += 8;
    // field 2: fixed32 msg_id
    pb[p++] = (2u << 3) | 5u; put32(pb + p, msgId); p += 4;
    // libsnsapi.so 0x2669b0: APSS = 1. sns_client_delivery_Name uses two entries
    // at 0x266fe0. Non-wakeup is 1. Only change physical rate subscriptions.
    bool nonWake=op==K70Ssc::Request::Rate && ((slot==kMag && magNoWake) || (slot==kAls && alsStream) || slot==kLightAux);
    pb[p++] = (3u << 3) | 2u;
    pb[p++] = 4u;
    pb[p++] = (1u << 3) | 0u; pb[p++] = 1u;
    pb[p++] = (2u << 3) | 0u; pb[p++] = nonWake ? 1u : 0u;
    // field 4: sns_std_request, optional batching (1), payload (2).
    uint8_t body[160];
    unsigned b = K70Ssc::batchPrefix(K70_MAG_PROFILE==1?1u:0u,slot,op,msgId,body,sizeof body);
    if(b>sizeof body || (b && (!innerMsg || innerLen!=5 || innerMsg[0]!=13)))return -3;
    if (innerMsg && innerLen > 0 && innerLen < 140) {
        body[b++] = (2u << 3) | 2u;
        b = pbPutVarint(body, sizeof body, b, innerLen);
        memcpy(body + b, innerMsg, innerLen);
        b += innerLen;
    }
    pb[p++] = (4u << 3) | 2u;
    p = pbPutVarint(pb, sizeof pb, p, b);
    if (p + b > sizeof pb) return -1;
    if (b) { memcpy(pb + p, body, b); p += b; }
#if K70_MAG_PROFILE==3 || K70_MAG_PROFILE==4
    const bool minimum=slot==kMag && op==K70Ssc::Request::Rate;
    if(minimum){
        const auto &s=gSensors[kMag];
        if(!s.ready || s.enabled || s.match!=1 || s.suidLow!=suidLow || s.suidHigh!=suidHigh ||
           !epochSeen || epochSeen!=k70_qrtr_epoch() || !K70Ssc::minimumRequest(pb,sizeof pb,p,s.attrs,
              slot,op,msgId,innerMsg,innerLen))return -5;
    }
#endif

    // QMI message: 7-byte header + TLV 0x01 (u16 len + pb bytes) + TLV 0x10 (u8 report_type = 0 small)
    uint8_t qmi[320];
    const uint16_t tlv1Len = (uint16_t)(2u + p);
    const uint16_t tlvPayloadLen = (uint16_t)(3u + tlv1Len + 4u);
    if (QCOM_QMI_HEADER + tlvPayloadLen > sizeof qmi) return -2;
    qmi[0] = QCOM_QMI_REQUEST;
    const unsigned txn=K70Ssc::reserveTxn(gTxId,pending,slot);
    if(!txn)return -1;
    put16(qmi + 1,(uint16_t)txn);
    put16(qmi + 3, kQmiMsgControl);
    put16(qmi + 5, tlvPayloadLen);
    uint8_t *t = qmi + QCOM_QMI_HEADER;
    t[0] = 0x01; put16(t + 1, tlv1Len); put16(t + 3, (uint16_t)p);
    memcpy(t + 5, pb, p);
    t += 3u + tlv1Len;
    t[0] = 0x10; put16(t + 1, 1u); t[3] = 0u;  // QMI_SSC_REPORT_TYPE_SMALL (fits QRTR)

#if K70_MAG_PROFILE==2
    if(op==K70Ssc::Request::Flush && (slot!=kMag || msgId!=K70Ssc::FlushRequest || b || innerMsg || innerLen ||
       !gSensors[kMag].confirmed || gSensors[kMag].suidLow!=suidLow || gSensors[kMag].suidHigh!=suidHigh ||
       epochSeen!=k70_qrtr_epoch() || !magDispatch.begin(epochSeen,gSensors[kMag].enableTxn,txn)))return -4;
#endif
    const int rc = k70_qrtr_send_pkt(kClientPort, gSscNode, gSscPort, qmi, QCOM_QMI_HEADER + tlvPayloadLen);
#if K70_MAG_PROFILE==3 || K70_MAG_PROFILE==4
    if(minimum)printf("[k70-minimum] epoch=%u slot=4 txn=%u field=5 type=1 filter=1 nonwake=%d pb=%u rc=%d\n",
        epochSeen,txn,nonWake,p,rc);
#endif
#if K70_MAG_PROFILE==2
    if(op==K70Ssc::Request::Flush){
        magDispatch.failed=rc!=0;
        printf("[k70-drain] stage=send slot=4 sub=%u txn=%u bytes=%u id=%u rc=%d\n",magDispatch.rateTxn,txn,b,msgId,rc);
    }
#endif
#if K70_MAG_PROFILE==1
    if(slot==kMag && op==K70Ssc::Request::Rate)
        printf("[k70-schedule] slot=4 txn=%u period_us=0 spec=1 body=%u msg=%u sent=%d\n",txn,b,msgId,rc);
#endif
    if(!rc) {
        if(!K70Ssc::commitTxn(pending,txn,slot,op))return -3;
        __atomic_fetch_add(&k70_sensor_stats[4],1,__ATOMIC_RELAXED);
    }
    return rc;
}

using namespace K70Ssc;
static bool publishMotion, publishProximity, publishTilt;
static K70Motion::OrientationTracker orientTracker;
static K70Motion::AlsThrottle alsThrottle;
static int32_t lastProxPublished = -1;
static unsigned alsPubCount = 0, orientPubCount = 0;
static bool decodeCalLightVector(Reader r, int64_t fMilli[8], unsigned &dimsOut, unsigned &statusOut) {
    unsigned key = 0, n = 0, dims = 0, status = 0;
    uint64_t b = 0;
    const uint8_t *v = nullptr;
    int64_t vals[8] = {};
    while (r.next(key, b, v, n)) {
        if (key == 16 && !status && b > 0 && b <= 3) { status = (unsigned)b; continue; }
        if ((key != 10 && key != 13) || !n || n % 4 || n > (16 - dims) * 4) return false;
        for (unsigned j = 0; j < n; j += 4) {
            uint32_t bits = 0;
            memcpy(&bits, v + j, 4);
            if (((bits >> 23) & 255u) == 255u) return false;
            if (dims < 8u && !K70Motion::floatBitsToMilli64(bits, vals[dims])) return false;
            ++dims;
        }
    }
    if (r.bad || dims != 16u || !status) return false;
    memcpy(fMilli, vals, sizeof(vals));
    dimsOut = dims;
    statusOut = status;
    return true;
}
struct Packet {uint32_t node,port,epoch,len;uint8_t data[4064];};
static Packet rx[24];
static unsigned producer,consumer;
void sensorQrtrRx(void *, QcomQrtr *, uint32_t local, uint32_t node, uint32_t port,
                  const uint8_t *data, uint32_t length) {
    unsigned seq=__atomic_load_n(&producer,__ATOMIC_RELAXED);
    if(local!=kClientPort || !data || length<7 || length>sizeof(rx[0].data)
        || seq-__atomic_load_n(&consumer,__ATOMIC_ACQUIRE)>=24) {
        __atomic_fetch_add(&dropCount,1u,__ATOMIC_RELAXED);return;
    }
    Packet &p=rx[seq%24];p.node=node;p.port=port;p.epoch=k70_qrtr_epoch();p.len=length;
    memcpy(p.data,data,length);__atomic_store_n(&producer,seq+1,__ATOMIC_RELEASE);
}
static bool suids(Reader r,uint64_t client) {
    const uint8_t *p,*name=nullptr;unsigned n,tag,sz=0,got=0;uint64_t v,lo[4]={},hi[4]={};
    while(r.next(tag,v,p,n)) {
        if(tag==10 && !name) {name=p;sz=n;}
        else if(tag==18 && got<4) {
            if(!uid({p,n},lo[got],hi[got]))return false;
            ++got;
        } else return false;
    }
    if(r.bad || !name)return false;
    if(sz && name[sz-1]==0)--sz;
    if(!got)return false;
    for(unsigned i=0;i<kNumSensors;++i) {
        SensorSlot &s=gSensors[i];
        if(!s.lookupReady || s.lookup!=client || strlen(kSensorNames[i])!=sz || memcmp(name,kSensorNames[i],sz))continue;
        if(s.count) {
            if(s.count!=got)return false;
            for(unsigned j=0;j<got;j++)
                if(s.candidates[j][0]!=lo[j] || s.candidates[j][1]!=hi[j])return false;
            return true;
        }
        for(unsigned j=0;j<got;j++) {
            for(unsigned k=0;k<j;k++)if(lo[j]==lo[k] && hi[j]==hi[k])return false;
            s.candidates[j][0]=lo[j];s.candidates[j][1]=hi[j];
        }
        s.count=got;
        printf("[k70-offer] epoch=%u slot=%u candidates=%u\n",epochSeen,i,got);
        if(i==kReg)__atomic_fetch_or(&k70_sensor_stats[7],1<<i,__ATOMIC_RELAXED);
        return true;
    }
    return false;
}
static bool body(Reader r,uint64_t lo,uint64_t hi,uint64_t client,bool commit) {
    EventHeader header={};
    if(!header.parse(r,K70_MAG_PROFILE==2)){
#if K70_MAG_PROFILE==2
        if(!commit && ++invalidHeaders<=12)
            printf("[k70-drain] stage=invalid id=%u size=%u envelope=%u\n",header.id,header.size,r.n);
#endif
        return false;
    }
    const auto *msg=header.payload;
    const unsigned id=header.id,len=header.size;
    const uint64_t stamp=header.ticks;
    if(!commit)return true;
#if defined(K70_SENSOR_HEXDUMP) && K70_SENSOR_HEXDUMP
    if(id==130){static unsigned ec=0; if(++ec<=16){printf("[k70-ssc-err] id=130 len=%u lo=%llx client=%llu hex=",len,(unsigned long long)lo,(unsigned long long)client);for(unsigned z=0;z<len&&z<32;z++)printf("%02x",msg[z]);printf("\n");}}
#endif
#if defined(K70_SSC_ERROR_TRACE) && K70_SSC_ERROR_TRACE
    if(id==130){
        // Some errors are emitted after lookup but before the channel is
        // enabled. Match with the physical, candidate and lookup identities
        // separately. Never export service identifiers or payload bytes.
        unsigned activeMask=0,candidates=0,clientMask=0,enabledMask=0;
        for(unsigned index=0;index<kNumSensors;index++){
            const auto &sensor=gSensors[index];
            if(sensor.ready && sensor.suidLow==lo && sensor.suidHigh==hi)activeMask|=1u<<index;
            if(sensor.enabled)enabledMask|=1u<<index;
            if(sensor.enabled && sensor.client==client)clientMask|=1u<<index;
            for(unsigned j=0;j<sensor.count && j<4;j++)
                if(sensor.candidates[j][0]==lo && sensor.candidates[j][1]==hi)candidates|=1u<<index;
        }
        static unsigned logged=0;
        if(++logged<=20)
            printf("[k70-service-error] epoch=%u id=130 code=%d lookup=%u selected=0x%x candidate=0x%x client=0x%x enabled=0x%x bytes=%u\n",
                epochSeen,K70Ssc::errorCode({msg,len}),lo==kSuidLookupLow && hi==kSuidLookupHigh,
                activeMask,candidates,clientMask,enabledMask,len);
        // Continue through the regular selection, counters and rejection.
    }
#endif
    if(lo==kSuidLookupLow && hi==kSuidLookupHigh && id==kMsgSuidResp)return suids({msg,len},client);
    for(unsigned i=0;i<kNumSensors;i++) {
        if(i==kReg)continue;
        SensorSlot &s=gSensors[i];
        if(id==128 && s.attrReady && !s.ready && s.candidate<s.count && s.attrClient==client &&
           s.candidates[s.candidate][0]==lo && s.candidates[s.candidate][1]==hi) {
            Attributes info={};
            unsigned attrIndex=i==kLightAux?kAls:i==kMagCal?kMag:i==kProxLogical?kProx:i;
            bool parsed=info.parse({msg,len},attrIndex,kSensorNames[i]);
            printf("[k70-attr] epoch=%u slot=%u candidate=%u bytes=%u parse=%d flags=0x%x chip=%d type=%d available=%d physical=%d stream=%u mhz=%d axes=%u\n",
                epochSeen,i,s.candidate,len,parsed,info.mask,info.known,info.type,info.available,info.physical,info.stream,info.rateMilli,info.axisCount);
#if defined(K70_SENSOR_HEXDUMP) && K70_SENSOR_HEXDUMP
            if(i==kMag || i==kMagCal || i==kAls){
                for(unsigned off=0;off<len;off+=64){
                    printf("[k70-mag-attr] slot=%u off=%u len=%u hex=",i,off,len);
                    for(unsigned z=off;z<len&&z<off+64;z++)printf("%02x",msg[z]);
                    printf("\n");
                }
            }
#endif
            if(!parsed && ++s.seen<=2) {
                Reader ar={msg,len};uint64_t av=0;unsigned t,z;const uint8_t *v;
                for(unsigned b=0;b<38 && ar.next(t,av,v,z);++b){
                    if(t!=10 || !z)break;
                    Reader aa={v,z};if(!aa.next(t,av,v,z)||t!=8)break;
                    unsigned at=(unsigned)av;
                    if(at!=0 && at!=2 && at!=3 && at!=6 && at!=16 && at!=20 && at!=21)continue;
                    if(!aa.next(t,av,v,z) || t!=18)break;
                    Reader array={v,z};
                    if(!array.next(t,av,v,z) || t!=10)continue;
                    Reader first={v,z};if(!first.next(t,av,v,z))continue;
                    printf("[k70-attrkey] slot=%u id=%u tag=%u len=%u rest=%u\n",i,at,t,z,first.n);
                }
            }
            if(!parsed)return false;
            bool regular=info.usable() && ((i!=kProx && i!=kLightAux && !(i==kAls && alsStream)) || info.stream==0);
            if((i==kMagCal || i==kProxLogical)?requestCalEvents(info):regular) {
                s.attrs=info;s.suidLow=lo;s.suidHigh=hi;s.match++;
            }
            // The separate "proximity" algorithm is not a physical measurement.
            s.attrReady=false;s.candidate++;
            if(s.candidate==s.count && s.match==1) {
                if(i>=kMagCal) {
                    // Only the matched, separate service may be used. Never
                    // include its SUID or configuration in the physical masks.
                    SensorSlot &primary=gSensors[i==kMagCal?kMag:i==kProxLogical?kProx:kAls];
                    if(!(i==kProxLogical?compareProximity:(withAux||i==kMagCal)) || !primary.ready ||
                       (primary.suidLow==s.suidLow && primary.suidHigh==s.suidHigh))return false;
                    s.ready=s.hasSuid=true;
                    printf("[k70-aux] epoch=%u slot=%u select=1 separate=1 stream=%u\n",epochSeen,i,info.stream);
                    return true;
                }
                s.ready=s.hasSuid=true;
                if(i==kProx)printf("[k70-prx-stream] epoch=%u physical=1 type_match=1\n",epochSeen);
                __atomic_fetch_or(&k70_sensor_stats[7],1<<i,__ATOMIC_RELAXED);
                printf("[k70-ssc] epoch=%u event=suid slot=%u candidates=1 physical=1 offers=%u\n",epochSeen,i,s.count);
            }
            return true;
        }
        if(!s.enabled || !s.ready || s.client!=client || s.suidLow!=lo || s.suidHigh!=hi)continue;
#if K70_MAG_PROFILE==2
        if(id==FlushEvent){
            if(i!=kMag || !s.confirmed || !magDispatch.event(epochSeen,s.enableTxn,id,stamp,len))return false;
            printf("[k70-drain] stage=event slot=4 sub=%u txn=%u bytes=%u id=%u ticks=%llu paired=%u\n",
                   s.enableTxn,magDispatch.flushTxn,len,id,(unsigned long long)stamp,magDispatch.complete());
            return true;
        }
#endif
        if(i==kProxLogical){
            // The logical on-change service does not require streaming
            // configuration. No synthetic state and no HID input from it.
            if(!compareProximity || !s.enableTxn || s.attrs.physical || s.attrs.stream!=1)return false;
            if(id!=kMsgMeasProx)return id==1031 || id==768 || id==1022;
            bool changed=false;
            if(!logicalProx.accept(id,{msg,len},stamp,changed))return false;
            const SensorSlot &p=gSensors[kProx];
            if(changed || !(logicalProx.observations%128))
                printf("[k70-near-compare] epoch=%u txn=%u logical_tick=%llu state=%d physical_tick=%llu physical=%d count=%u changes=%u invalid=%u hid=0\n",
                    epochSeen,s.enableTxn,stamp,logicalProx.state,p.last,
                    (p.enabled && p.confirmed && p.last)?p.vMilli[0]:-1,logicalProx.observations,
                    logicalProx.changes,logicalProx.invalid);
            return true;
        }
        // Count the IDs on the selected physical subscription independently
        // of content and quality validation. Never publish a rejected value.
        if(i==kMag){
            __atomic_fetch_add(&fieldCounts[K70Ssc::fieldClass(id)],1u,__ATOMIC_RELAXED);
            static unsigned mc=0; if(++mc<=12){
                printf("[k70-mag-raw] n=%u id=%u len=%u tick=%llu\n",mc,id,len,(unsigned long long)stamp);
            }
        }
        if(i==kMagCal){
            // Passive on-change subscription as in the stock HAL. Only keep
            // event IDs, never calibration contents. No persistent updates.
            if(stamp<=s.auxLast)return false;
            s.auxLast=stamp;
            ++s.aux;
            return true;
        }
        if(id==768) {
            PhysicalConfig c={};
            bool ok=c.parse({msg,len},s.attrs.stream==0);
            printf("[k70-ssc] epoch=%u event=config slot=%u txn=%u ok=%u result=0 code=0 hz_milli=%d bytes=%u\n",
                epochSeen,i,s.enableTxn,ok,c.rateMilli,len);
            s.confirmed=ok;
            s.configBytes=ok?len:0;
            if(i==kLightAux){if(ok)s.physical=c;return ok;}
            if(ok){s.physical=c;configured|=1u<<i;}else configured&=~(1u<<i);
            return ok;
        }
        if(!s.confirmed)return false;
        // A TCS3720 calibration stream sends both sns_proximity_event (769)
        // and a distinct float vector (1025). Only the typed event is the state.
        if(i==kProx && id==1025){
            if(!auxiliaryProx({msg,len},stamp,s.auxLast)){++s.auxBad;return false;}
            s.auxLast=stamp;++s.aux;return true;
        }
        if(id==1022)return true; // metadata, never a measurement
        // TCS3720 under-OLED ambient_light_cal_strm emits float[16] with calibrated
        // RGBC channels (f[2]=gain, f[3]=atime_us, f[4..7]=C,R,G,B). Compute real
        // calibrated millilux using vermeer factory coefficients and throttle HID updates.
        if(i==kLightAux || (i==kAls && alsStream)) {
            int64_t fMilli[8]={};
            unsigned dims=0,status=0;
            if(id!=1025 || !stamp || stamp<=s.auxLast || !decodeCalLightVector({msg,len},fMilli,dims,status))return false;
            s.auxLast=stamp;++s.aux;
            const int32_t f0=(fMilli[0]>0x7fffffffLL?0x7fffffff:(fMilli[0]<-0x7fffffffLL?-0x7fffffff:int32_t(fMilli[0])));
#if defined(K70_SENSOR_HEXDUMP) && K70_SENSOR_HEXDUMP
            if(s.aux<=5){printf("[k70-als-hex] seq=%u f0=%d dim=%u status=%u len=%u hex=",s.aux,f0,dims,status,len);for(unsigned z=0;z<len&&z<48;z++)printf("%02x",msg[z]);printf("\n");}
#endif
            if(i==kAls && alsStream) {
                int32_t mlux=0;
                if(K70Motion::decodeTcs3720Millilux(fMilli,mlux)) {
                    if (status && publishMotion && k70_qrtr_epoch()==epochSeen) k70_backlight_ambient(mlux);
                    uint64_t ns=0;absolutetime_to_nanoseconds(mach_absolute_time(),&ns);
                    s.last=stamp;s.nVals=1;s.vMilli[0]=mlux;
                    if(!s.samples)s.firstNs=ns;
                    s.lastNs=ns;s.samples++;sampled|=1u<<kAls;
                    if(publishMotion && k70_qrtr_epoch()==epochSeen && alsThrottle.shouldPublish(stamp,mlux)) {
#if defined(K70_MOTION_INTERVAL)
                        int rc=k70_motion_report_configured(epochSeen,kAls,stamp,&mlux,1,0);
#else
                        int rc=k70_motion_report(epochSeen,kAls,stamp,&mlux,1);
#endif
                        if(!rc)alsThrottle.record(stamp,mlux);
                        ++alsPubCount;
                        if(alsPubCount<=12 || !(alsPubCount%64))
                            printf("[k70-als-lux] epoch=%u pub=%u mlux=%d gain=%lld atime=%lld ticks=%llu rc=0x%x\n",
                                   epochSeen,alsPubCount,mlux,(long long)((fMilli[2]+500LL)/1000LL),
                                   (long long)(fMilli[3]/1000LL),(unsigned long long)stamp,(unsigned)rc);
                    }
                }
            } else {
                s.vMilli[0]=f0;
            }
            if(s.aux<=5 || !(s.aux%100))printf("[k70-als-vector] epoch=%u seq=%u ticks=%llu dim=%u status=%u f0=%d mlux=%d\n",epochSeen,s.aux,(unsigned long long)stamp,dims,status,f0,s.vMilli[0]);
            if(withAux && stamp==gSensors[kAls].last)
                printf("[k70-als-pair] ticks=%llu equal_first=%d units=unconfirmed\n",(unsigned long long)stamp,f0==gSensors[kAls].vMilli[0]);
            return true;
        }
        Sample value={};
#if K70_MAG_PROFILE==3 || K70_MAG_PROFILE==4
        if(i==kMag){
            // Report this path separately. It cannot set a direct sample
            // bit, populate the raw vector or feed an iOS consumer.
            if(epochSeen!=k70_qrtr_epoch() || !s.enableTxn || !s.configBytes || !s.attrs.usable() ||
               !sample(i,id,stamp,s.auxLast,{msg,len},value) || value.count!=3){
                ++s.auxBad;return false;
            }
            s.auxLast=stamp;
            uint64_t ns;absolutetime_to_nanoseconds(mach_absolute_time(),&ns);
            if(++s.aux<=160 || !(s.aux%100))
                printf("[k70-mag-filtered] epoch=%u txn=%u n=%u tick=%llu ns=%llu xyz=%d,%d,%d rejected=%u\n",
                    epochSeen,s.enableTxn,s.aux,stamp,ns,value.value[0],value.value[1],value.value[2],s.auxBad);
            return true;
        }
#endif
        if(!sample(i,id,stamp,s.last,{msg,len},value))return false;
        if(withAux && i==kAls && stamp==gSensors[kLightAux].auxLast)
            printf("[k70-als-pair] ticks=%llu equal_first=%d units=unconfirmed\n",stamp,value.value[0]==gSensors[kLightAux].vMilli[0]);
        if(i==kProx && (s.samples<3 || s.vMilli[0]!=value.value[0] || (s.samples+1)%1000==0))
            printf("[k70-prox] epoch=%u event=physical ticks=%llu state=%d adc=%u status=%u aux=%u rejected=%u\n",
                   epochSeen,stamp,value.value[0],value.adc,value.status,s.aux,s.auxBad);
        uint64_t ns;absolutetime_to_nanoseconds(mach_absolute_time(),&ns);
        s.last=stamp;s.nVals=value.count;memcpy(s.vMilli,value.value,sizeof(value.value));
        if (!s.samples) s.firstNs=ns;
        s.lastNs=ns;s.samples++;sampled|=1u<<i;
        if(i<kReg && s.configBytes && (s.samples==1 || s.samples==30 || s.samples%1000==0))
            printf("[k70-config-snapshot] epoch=%u slot=%u txn=%u hz_milli=%d bytes=%u at_count=%u ticks=%llu\n",
                   epochSeen,i,s.enableTxn,s.physical.rateMilli,s.configBytes,s.samples,stamp);
        if(s.samples<=120 || (s.samples>=850 && s.samples<=980) || s.samples%100==0)
            printf("[k70-ssc] epoch=%u event=sample slot=%u count=%u valid=1 dsp_ts=%llu host_ns=%llu dims=%u value=%d,%d,%d\n",
                   epochSeen,i,s.samples,stamp,ns,s.nVals,s.vMilli[0],s.vMilli[1],s.vMilli[2]);
        if(publishMotion && (i==kAcc || i==kGyro || i==kAls || (i==kProx && publishProximity) || i==kMag) &&
           k70_qrtr_epoch()==epochSeen) {
            if(i==kProx) {
                // Publish Proximity (slot 3) on-change only (initial state + 0<->1 transitions).
                if(lastProxPublished!=s.vMilli[0]) {
#if defined(K70_MOTION_INTERVAL)
                    int rc=k70_motion_report_configured(epochSeen,kProx,stamp,s.vMilli,s.nVals,0);
#else
                    int rc=k70_motion_report(epochSeen,kProx,stamp,s.vMilli,s.nVals);
#endif
                    if(!rc)lastProxPublished=s.vMilli[0];
                    printf("[k70-prox-hid] epoch=%u state=%d ticks=%llu rc=0x%x\n",
                           epochSeen,s.vMilli[0],(unsigned long long)stamp,(unsigned)rc);
                }
            } else {
                uint64_t begin=mach_absolute_time();
#if defined(K70_MOTION_INTERVAL)
                const int32_t rateMilli=s.confirmed && s.configBytes?s.physical.rateMilli:0;
                int rc=k70_motion_report_configured(epochSeen,i,stamp,s.vMilli,s.nVals,rateMilli);
#else
                int rc=k70_motion_report(epochSeen,i,stamp,s.vMilli,s.nVals);
#endif
                if(s.samples<=120 || (s.samples>=850 && s.samples<=980) || s.samples%100==0)
                    printf("[k70-motion] submit epoch=%u slot=%u ticks=%llu rc=0x%x before=%llu after=%llu consumer=unconfirmed\n",epochSeen,i,(unsigned long long)stamp,(unsigned)rc,(unsigned long long)begin,(unsigned long long)mach_absolute_time());
                // Report 5 is discrete UIDeviceOrientation derived exclusively from accepted
                // physical accelerometer samples, emitted ONLY on debounced state transitions.
                if(i==kAcc && publishTilt && !rc && k70_qrtr_epoch()==epochSeen) {
                    uint8_t state=0;
                    int32_t mask=0;
                    if(orientTracker.update(stamp,s.vMilli,s.nVals,state,mask)) {
#if defined(K70_MOTION_INTERVAL)
                        int orc=k70_motion_report_configured(epochSeen,5,stamp,&mask,1,0);
#else
                        int orc=k70_motion_report(epochSeen,5,stamp,&mask,1);
#endif
                        ++orientPubCount;
                        printf("[k70-orient] epoch=%u n=%u state=%u usage=0x%x mask=0x%02x ticks=%llu rc=0x%x\n",
                               epochSeen,orientPubCount,unsigned(state),0x64u+unsigned(state),
                               unsigned(mask),(unsigned long long)stamp,(unsigned)orc);
                    }
                }
            }
        }
        return true;
    }
#if K70_MAG_PROFILE==2
    if(++unmatchedHeaders<=12)printf("[k70-drain] stage=unmatched id=%u size=%u\n",id,len);
#endif
    return false;
}
static bool process(Packet &q) {
    if(!gSscPort || q.node!=gSscNode || q.port!=gSscPort || q.epoch!=epochSeen || q.epoch!=k70_qrtr_epoch())return false;
    QcomQmiMessage m;
    if(qcom_qmi_parse(q.data,q.len,&m) || m.length+QCOM_QMI_HEADER!=q.len)return false;
    if(m.type==QCOM_QMI_RESPONSE && m.message==kQmiMsgControl) {
        auto &a=pending[m.transaction%16];
        if(!m.transaction || a.txn!=m.transaction || a.slot>=kNumSensors)return false;
        QmiResult result={};
        bool ok=response(m.tlvs,m.length,result);
        SensorSlot &s=gSensors[a.slot];a.txn=0;
#if K70_MAG_PROFILE==2
        if(a.op==Request::Flush){
            bool matched=a.slot==kMag && s.enabled && s.confirmed && ok && result.client==s.client;
            bool done=magDispatch.response(epochSeen,s.enableTxn,m.transaction,matched);
            printf("[k70-drain] stage=ack slot=%u sub=%u txn=%u ok=%u result=%u code=%u paired=%u\n",
                   a.slot,s.enableTxn,m.transaction,done,result.result,result.code,magDispatch.complete());
            if(done)__atomic_fetch_add(&k70_sensor_stats[5],1,__ATOMIC_RELAXED);
            return done;
        }
#endif
        printf("[k70-ssc] epoch=%u event=%s slot=%u txn=%u ok=%d result=%u code=%u\n",
               epochSeen,a.op==Request::Rate?"enable":a.op==Request::Attributes?"attributes":"lookup",a.slot,m.transaction,ok,result.result,result.code);
        if(!ok || m.transaction==1)
            printf("[k70-qmi] txn=%u bytes=%u fields=0x%x layout=0x%x zero_client=%u\n",
                m.transaction,m.length,result.mask,result.layout,!result.client);
        if(!ok)return false;
        if(a.op==Request::Rate){
            s.enabled=true;s.client=result.client;s.enableTxn=m.transaction;
            s.confirmed=false;s.configBytes=0;s.physical={};
            if(a.slot<kReg)configured&=~(1u<<a.slot);
        }
        else if(a.op==Request::Attributes){s.attrReady=true;s.attrClient=result.client;}
        else {s.lookup=result.client;s.lookupReady=true;}
        __atomic_fetch_add(&k70_sensor_stats[5],1,__ATOMIC_RELAXED);return true;
    }
    if(m.type!=QCOM_QMI_INDICATION || (m.message!=kQmiIndSmall && m.message!=kQmiIndLarge))return false;
    const uint8_t *pb=nullptr;uint64_t client=0;unsigned sz=0;bool clientPresent=false;
    for(unsigned at=0;at<m.length;) {
        if(m.length-at<3)return false;
        const uint8_t *p=m.tlvs+at;unsigned n=get16(p+1);at+=3;
        if(n>m.length-at)return false;
        if(p[0]==1 && n==8 && !clientPresent){client=get64(p+3);clientPresent=true;}
        else if(p[0]==2 && !pb && n>2 && get16(p+3)+2u==n){pb=p+5;sz=n-2;}
        else return false;
        at+=n;
    }
    if(!clientPresent || !pb)return false;
    uint64_t lo=0,hi=0;unsigned accepted=0;
    // Validate the entire message before committing the first repeated response.
    for(unsigned pass=0;pass<2;pass++) {
        Reader r={pb,sz};uint64_t v;unsigned tag,n;const uint8_t *p;bool found=false;
        while(r.next(tag,v,p,n)) {
            if(tag==10 && !found) {
                if(!uid({p,n},lo,hi))return false;
                found=true;
            } else if(tag==18) {
                if(body({p,n},lo,hi,client,pass==1))++accepted;
                else if(!pass){
                    static unsigned dc=0;
                    if((lo==gSensors[kMag].suidLow||lo==gSensors[kMagCal].suidLow||lo==gSensors[kAls].suidLow)&&++dc<=12)
                        printf("[k70-mag-drop] lo=%llx client=%llu sz=%u\n",(unsigned long long)lo,(unsigned long long)client,n);
                    return false;
                }
            } else return false;
        }
        if(r.bad || !found)return false;
        if(!pass)accepted=0;
    }
    if(!accepted)return false;
    __atomic_fetch_add(&k70_sensor_stats[6],1,__ATOMIC_RELAXED);return true;
}
static void query(unsigned i) {
    if(!K70Ssc::selected(i,withAux,fieldOnly,compareProximity) && i!=kMagCal)return;
    if((i==kMagCal || i==kProxLogical) && gSensors[i].enabled)return;
    SensorSlot &s=gSensors[i];
    if(!s.count) {
        uint8_t req[64]={10};size_t n=strlen(kSensorNames[i]);if(n>48)return;
        req[1]=(uint8_t)n;memcpy(req+2,kSensorNames[i],n);
        // Explicitly request *all* proximity candidates. Select by chip,
        // physical flag and type, not by order or default routing.
        unsigned used=(unsigned)n+2;
        if(i==kProx){req[used++]=24;req[used++]=0;}
        sendSscRequest(kSuidLookupLow,kSuidLookupHigh,kMsgSuidReq,req,used,i,Request::Lookup);
        return;
    }
    if(i==kReg)return;
    if(i>=kMagCal && !gSensors[i==kMagCal?kMag:i==kProxLogical?kProx:kAls].ready)return;
    if(s.confirmed) {
#if K70_MAG_PROFILE==2
        if(i==kMag && s.enabled && s.ready && s.attrs.stream==0 && !s.samples && !magDispatch.requested &&
           ++s.offer==3 && epochSeen==k70_qrtr_epoch()){
            sendSscRequest(s.suidLow,s.suidHigh,FlushRequest,nullptr,0,i,Request::Flush);
        }
        if(i==kMag)return; // retain first subscription to avoid ambiguities in attribution
#endif
#if K70_MAG_PROFILE==3 || K70_MAG_PROFILE==4
        if(i==kMag && s.aux)return;
#endif
        // Bounded re-request for silent physical magnetometer: try 50 Hz then 100 Hz.
        if(i!=kMag || s.samples || !s.ready || s.attrs.stream!=0)return;
        unsigned step=s.offer++;
        if(step==6){s.attrs.rateBits=0x42480000u;s.attrs.rateMilli=50000;}
        else if(step==14){s.attrs.rateBits=0x42c80000u;s.attrs.rateMilli=100000;}
        else return;
        printf("[k70-mag] epoch=%u config_without_samples=1 retry=%u mhz=%d\n",epochSeen,step==6?1u:2u,s.attrs.rateMilli);
        s.enabled=false;s.confirmed=false;configured&=~(1u<<i);
    }
    if(s.candidate<s.count) {
        const auto *id=s.candidates[s.candidate];
        // The attribute update flag is disabled. Request a single response.
        uint8_t body[]={16,0};
        sendSscRequest(id[0],id[1],1,body,sizeof body,i,Request::Attributes);
    }else if(s.ready && s.match==1) {
        // As on stock, subscribe to the metadata before starting mag.
        // No mandatory dependency: continue after two query cycles.
        if(i==kMag && !gSensors[kMagCal].enabled && s.offer<2){++s.offer;return;}
        bool change=s.attrs.stream==1;
        uint8_t cfg[5]={13};put32(cfg+1,s.attrs.rateBits);
        sendSscRequest(s.suidLow,s.suidHigh,change?kMsgEnableOnChg:kMsgEnableCont,
                       change?nullptr:cfg,change?0:sizeof cfg,i,Request::Rate);
    }
}
static void resetSsc() {
    if(gSscPort)printf("[k70-ssc] epoch=%u event=down\n",epochSeen);
    gSscNode=gSscPort=boundInst=0;
    memset(pending,0,sizeof pending);memset(gSensors,0,sizeof gSensors);
    logicalProx={};
    orientTracker.reset();alsThrottle.reset();lastProxPublished=-1;alsPubCount=orientPubCount=0;
#if K70_MAG_PROFILE==2
    magDispatch={};invalidHeaders=unmatchedHeaders=0;
#endif
    for(auto &n:fieldCounts)__atomic_store_n(&n,0u,__ATOMIC_RELAXED);
    k70_sensor_stats[1]=0;k70_sensor_stats[2]=0;
    __atomic_store_n(&k70_sensor_stats[7],0,__ATOMIC_RELAXED);
    configured=sampled=0;
}
void sensorThread(void *, wait_result_t) {
    thread_set_thread_name(current_thread(),"k70-ssc");
    bool attempted=false,registered=false;unsigned delay=0,round=0;
    k70_sensor_stats[0]=2;k70_sensor_stats[3]=0x7fffffff;
    printf("[k70-ssc] start svc=0x190\n");
    for(;;) {
        IOSleep(gSscPort?20:250);
        unsigned epoch=k70_qrtr_epoch(),node=0,port=0,inst=0;
        if(epoch!=epochSeen){resetSsc();epochSeen=epoch;delay=round=0;k70_sensor_stats[0]=2;}
        if(native_qrtr_stats[0]<3)continue;
        bool online=!k70_qrtr_find_service(kSscService,&node,&port,&inst) && node && port && port!=0xfffffffeu;
        if(epoch!=k70_qrtr_epoch())continue;
        if (!online) {
            if(gSscPort) {resetSsc();k70_sensor_stats[0]=2;}
            if(!attempted && ++delay>=8) {
                attempted=true;int32_t ret=0;
                int rc=k70_adsp_attach_sensors(&ret);
                k70_sensor_stats[0]=rc || ret?-2:3;
                if(!rc)k70_sensor_stats[3]=ret;
                printf("[k70-ssc] attach_rc=%d remote_valid=%d waiting_for_announcement=1\n",rc,!rc);
            }
            continue;
        }
        if(!registered) {
            if(k70_qrtr_register_port(kClientPort,sensorQrtrRx,nullptr)){k70_sensor_stats[0]=-3;break;}
            registered=true;
        }
        if(node!=gSscNode || port!=gSscPort || inst!=boundInst) {
            resetSsc();gSscNode=node;gSscPort=port;boundInst=inst;round=delay=0;
            k70_sensor_stats[1]=(int)node;k70_sensor_stats[2]=(int)port;k70_sensor_stats[0]=4;
            printf("[k70-ssc] epoch=%u event=bind svc=0x190 node=%u port=%u inst=0x%x\n",epoch,node,port,inst);
        }
        for(unsigned n=0;n<24;n++) {
            unsigned pos=__atomic_load_n(&consumer,__ATOMIC_RELAXED);
            if(pos==__atomic_load_n(&producer,__ATOMIC_ACQUIRE))break;
            if(!process(rx[pos%24]))__atomic_fetch_add(&dropCount,1u,__ATOMIC_RELAXED);
            __atomic_store_n(&consumer,pos+1,__ATOMIC_RELEASE);
        }
        if(round<14 && delay++%(round<8?65:250)==0) {
            for(unsigned i=0;i<kNumSensors && epoch==k70_qrtr_epoch();i++)query(i);
            round++;
        }
        if(sampled)k70_sensor_stats[0]=6;
    }
    thread_terminate(current_thread());
}
}  // namespace

extern "C" void k70_sensor_probe_start(void) {
    unsigned enabled = 0;
    PE_parse_boot_argn("sensors", &enabled, sizeof(enabled));
    if (enabled == 0) {
        k70_sensor_stats[0] = 1;
        return;
    }
    unsigned alt=0;
#ifdef K70_SSC_ROUTE_TEST
    // The isolated test is paired with the existing read-only motion
    // client and has no persistent volume. Normal boots retain sscalt.
    static_assert(K70_SSC_ROUTE_TEST==7 || K70_SSC_ROUTE_TEST==8,"restricted to derived tilt, optionally proximity");
    unsigned scratch=99,client=0,timer=0,mic=99;
    if(enabled!=5 || !PE_parse_boot_argn("data-persist",&scratch,sizeof scratch) || scratch ||
       !PE_parse_boot_argn("cmread",&client,sizeof client) || client!=2 ||
       !PE_parse_boot_argn("k70_reset_s",&timer,sizeof timer) || timer!=360 ||
       !PE_parse_boot_argn("audio",&mic,sizeof mic) || mic ||
       PE_parse_boot_argn("sscalt",&alt,sizeof alt)){
        k70_sensor_stats[0]=-5;
        return;
    }
    alt=K70_SSC_ROUTE_TEST;
    printf("[k70-sensor-path] profile=%u origin=ssc physical_slots=5 client=2\n",alt);
#else
    PE_parse_boot_argn("sscalt",&alt,sizeof(alt));
#endif
    alsStream=enabled==5;
    withAux=enabled==5 && alt==4;
    fieldOnly=enabled==5 && alt==5;
    compareProximity=enabled==5 && alt==9;
    if(compareProximity)printf("[k70-near-compare] logical=on_change physical=stream independent=1 hid_source=physical\n");
    if(fieldOnly)printf("[k70-field-only] subscription=mag auxiliary=0 delivery=default\n");
    magNoWake=enabled==5;
    kSensorNames[kAls]=alsStream?"ambient_light_cal_strm":"ambient_light";
    if(withAux)printf("[k70-aux] lookup=1 light=parallel magnetic=metadata_only\n");
    printf("[k70-delivery] alternate_light=%d nonwake_mag=%d\n",alsStream,magNoWake);
    publishMotion=enabled==5;
    publishProximity=publishMotion;
    publishTilt=publishMotion;
    if(publishProximity)printf("[k70-prox] hid=1 source=769 mode=on_change near=1 far=0 adc_export=0\n");
    if(publishTilt)printf("[k70-orient] hid=1 source=accel mode=discrete usages=0xff0c:0x64-0x6a\n");
    thread_t th = nullptr;
    if (kernel_thread_start(sensorThread, nullptr, &th) == KERN_SUCCESS)
        thread_deallocate(th);
}

extern "C" void k70_sensors_dump_status(void) {
    k70_rpc_status();
    if(fieldOnly || epochSeen)printf(fieldOnly?
        "[k70-field-only] epoch=%u config=%u metadata=%u measurement_ids=%u other=%u\n":
        "[k70-field-stats] epoch=%u config=%u metadata=%u measurement_ids=%u other=%u\n",
        epochSeen,__atomic_load_n(fieldCounts,__ATOMIC_RELAXED),__atomic_load_n(fieldCounts+1,__ATOMIC_RELAXED),
        __atomic_load_n(fieldCounts+2,__ATOMIC_RELAXED),__atomic_load_n(fieldCounts+3,__ATOMIC_RELAXED));
    if(epochSeen)printf("[k70-flow] epoch=%u resumes=%d pending=%u\n",epochSeen,native_qrtr_stats[14],
        __atomic_load_n(&producer,__ATOMIC_ACQUIRE)-__atomic_load_n(&consumer,__ATOMIC_ACQUIRE));
    printf("[k70-ssc] epoch=%u discovered=0x%x config=0x%x sample=0x%x dropped=%u stimulus=unknown consumer=unknown\n",
           epochSeen,__atomic_load_n(&k70_sensor_stats[7],__ATOMIC_RELAXED)&31,configured,sampled,__atomic_load_n(&dropCount,__ATOMIC_RELAXED));
    printf("[k70-m6] sensors(st=%d ssc=%d:%d pd_ret=0x%x tx=%d rsp=%d ind=%d suid_mask=0x%x) "
           "acc(n=%u %d,%d,%d) gyro(n=%u %d,%d,%d) als(n=%u %d) prox(n=%u %d) mag(n=%u %d,%d,%d)\n",
           k70_sensor_stats[0], k70_sensor_stats[1], k70_sensor_stats[2],
           (unsigned)k70_sensor_stats[3], __atomic_load_n(&k70_sensor_stats[4],__ATOMIC_RELAXED),
           __atomic_load_n(&k70_sensor_stats[5],__ATOMIC_RELAXED),
           __atomic_load_n(&k70_sensor_stats[6],__ATOMIC_RELAXED), __atomic_load_n(&k70_sensor_stats[7],__ATOMIC_RELAXED),
           gSensors[kAcc].samples, gSensors[kAcc].vMilli[0], gSensors[kAcc].vMilli[1], gSensors[kAcc].vMilli[2],
           gSensors[kGyro].samples, gSensors[kGyro].vMilli[0], gSensors[kGyro].vMilli[1], gSensors[kGyro].vMilli[2],
           gSensors[kAls].samples, gSensors[kAls].vMilli[0],
           gSensors[kProx].samples, gSensors[kProx].vMilli[0],
           gSensors[kMag].samples, gSensors[kMag].vMilli[0], gSensors[kMag].vMilli[1], gSensors[kMag].vMilli[2]);
}
