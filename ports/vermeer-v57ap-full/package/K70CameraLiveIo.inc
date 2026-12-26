// SPDX-License-Identifier: BSD-2-Clause-Patent
// Isolated IMX355 slot 2 continuous live streaming bridge to AppleCameraUserClient.
// Zero solid-color fallback: only DMA-written, cache-invalidated real RAW10 frames
// are staged into the triple-buffered kernel->userspace ring. Supports unlimited
// start/stop sessions without re-arming the one-shot deferred GIC SPI.
struct LiveFlightLog {
    unsigned phase, permit, writer, entries, staged, dropped, quiesced;
    unsigned after, guarded, cleared, finalOk, sessions, autoDone;
    int rc, edge, cleanup, retire, lastErr;
    uint64_t totalFrames, totalStaged, totalAcquired, totalBusyDrop;
};
static LiveFlightLog flight;
struct LiveKept {
    K70Imx::Mapped spans[Mem::Buffers];
    Mem::Window windows[Mem::Buffers];
    Mem::Ownership slots[Mem::Buffers];
};
static LiveKept captured;

namespace Live {
constexpr unsigned Ring = 8, RingMask = Ring - 1;
constexpr unsigned Buffers = Mem::Buffers;

struct Engine {
    enum Gate : unsigned { Closed = 0, Open = 1, Inside = 2, Closing = 3 };
    unsigned gate, activeMask, posted, irqs, late;
    unsigned sofCount, splitEof, rupOnly, busyHits, unexpectedSlot, rearmCount;
    unsigned slotWord[Buffers];
    unsigned lastPushed, expectSlot, lastDoneSlot, shortArmed, rearmPending, noRefill;
    unsigned curHdr, curFtr, curLong;
    unsigned errTop, errRx, errRdi, errDone, errBus, errFault, errEcc, errCrc;
    int cpuBusySlot, error;
    uint64_t done;
    Burst::FrameRec frames[Ring];

    void reset(const unsigned words[Buffers], unsigned push0, unsigned push1, unsigned initPosted) {
        __builtin_memset(this, 0, sizeof(*this));
        for (unsigned i = 0; i < Buffers; i++) slotWord[i] = words[i];
        lastPushed = push1;
        expectSlot = push0;
        lastDoneSlot = Buffers;
        posted = initPosted;
        activeMask = (1u << push0) | (1u << push1);
        cpuBusySlot = -1;
    }
    unsigned state() const { return __atomic_load_n(&gate, __ATOMIC_ACQUIRE); }
    uint64_t count() const { return __atomic_load_n(&done, __ATOMIC_ACQUIRE); }
    int failure() const { return __atomic_load_n(&error, __ATOMIC_ACQUIRE); }

    bool open() {
        unsigned exp = Closed;
        if (!slotWord[0] || !slotWord[1] || !slotWord[2]) return false;
        return __atomic_compare_exchange_n(&gate, &exp, unsigned(Open), false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);
    }
    bool close() {
        unsigned s = state();
        if (s == Open && __atomic_compare_exchange_n(&gate, &s, unsigned(Closed), false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
            return true;
        if (s == Inside)
            __atomic_compare_exchange_n(&gate, &s, unsigned(Closing), false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);
        return state() == Closed;
    }
    int fail(int rc) {
        int none = 0;
        __atomic_compare_exchange_n(&error, &none, rc, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);
        return failure();
    }
    bool acquireForCpu(uint64_t k, unsigned &outSlot, Burst::FrameRec &outRec) {
        const uint64_t d = count();
        if (k >= d || d - k >= Ring || failure()) return false;
        const Burst::FrameRec rec = frames[k & RingMask];
        if (rec.slot >= Buffers) return false;
        __atomic_store_n(&cpuBusySlot, int(rec.slot), __ATOMIC_SEQ_CST);
        const unsigned mask = __atomic_load_n(&activeMask, __ATOMIC_SEQ_CST);
        if ((mask & (1u << rec.slot)) || failure()) {
            __atomic_store_n(&cpuBusySlot, -1, __ATOMIC_SEQ_CST);
            return false;
        }
        outSlot = rec.slot;
        outRec = rec;
        return true;
    }
    void releaseFromCpu() {
        __atomic_store_n(&cpuBusySlot, -1, __ATOMIC_SEQ_CST);
    }
    template<class IO> int interrupt(IO &io) {
        unsigned before = Open;
        if (!__atomic_compare_exchange_n(&gate, &before, unsigned(Inside), false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            __atomic_add_fetch(&late, 1u, __ATOMIC_RELEASE);
            io.mask();
            return fail(-9);
        }
        int rc = failure();
        if (!rc && !io.valid()) rc = -10;
        if (!rc) {
            ++irqs;
            const uint64_t tick = io.ticks();
            const unsigned top = io.csid(K70Imx::Irq780::Top);
            const unsigned rx = io.csid(K70Imx::Irq780::Rx);
            const unsigned rdi = io.csid(K70Imx::Irq780::Rdi);
            const unsigned doneBits = io.csid(K70Imx::Irq780::Done);
            const unsigned bus = io.vfe(K70Imx::Irq780::Bus);
            const unsigned consumed = io.vfe(Writer::Consumed);
            const unsigned flt = io.faults();
            const unsigned pkt = io.csid(Packet::Total);
            const unsigned ecc = io.csid(Packet::Corrections);
            const unsigned crc = io.csid(Packet::CrcErrors);
            uint64_t qsof = 0, qeof = 0;
            const bool stampOk = RdiIrq::stamp(io, RdiIrq::Qsof, qsof) &&
                                 RdiIrq::stamp(io, RdiIrq::Qeof, qeof);
            const bool longSeen = (rx & Packet::Event) != 0;
            const unsigned hdr = longSeen ? io.csid(Packet::Header) : 0;
            const unsigned ftr = longSeen ? io.csid(Packet::Footer) : 0;
            const unsigned allowedRx = StreamIrq::RxInfo | FrameTag::Status |
                (rearmPending ? StreamIrq::ResetDone : 0u);
            if (!tick || !stampOk || (top & ~StreamIrq::Top) || (rx & ~allowedRx) ||
                (rdi & ~(StreamIrq::PathInfo | StreamIrq::Events)) ||
                (doneBits & ~K70Imx::Irq780::Group12) || bus || flt || ecc || crc) {
                errTop = top; errRx = rx; errRdi = rdi; errDone = doneBits;
                errBus = bus; errFault = flt; errEcc = ecc; errCrc = crc;
                rc = -12;
            } else {
                const unsigned bits[4] = {top, rx, doneBits, rdi};
                bool any = false;
                for (unsigned i = 0; i < 4; i++) {
                    if (bits[i]) {
                        if (!io.clear(i, bits[i])) { rc = -13; break; }
                        any = true;
                    }
                }
                if (!rc && any && !io.commit()) rc = -13;
                if (!rc && (rx & StreamIrq::ResetDone)) rearmPending = 0;
                const unsigned path = rdi & K70Imx::Irq780::PathBits;
                if (!rc) {
                    if (path == 0x10u && !doneBits) {
                        ++sofCount;
                        curHdr = hdr; curFtr = ftr; curLong = longSeen ? 1u : 0u;
                    } else if (doneBits == K70Imx::Irq780::Group12) {
                        const unsigned s = Burst::slotOf(slotWord, consumed);
                        if (s >= Buffers) {
                            errDone = consumed; rc = -14;
                        } else {
                            if (!curLong && longSeen) { curHdr = hdr; curFtr = ftr; curLong = 1u; }
                            if (done == 0 && s != expectSlot) ++unexpectedSlot;
                            lastDoneSlot = s;
                            const uint64_t n = done;
                            auto &f = frames[n & RingMask];
                            f.sof = qsof; f.eof = qeof; f.tick = tick;
                            f.pkt = pkt; f.hdr = curHdr; f.ftr = curFtr; f.rdi = rdi;
                            f.slot = uint8_t(s); f.longSeen = uint8_t(curLong);
                            f.joint = path == 8u ? 1 : 0;
                            curLong = 0;
                            __atomic_fetch_and(&activeMask, ~(1u << s), __ATOMIC_SEQ_CST);
                            if (!rearmPending) {
                                rearmPending = 1;
                                ++rearmCount;
                                io.strobe(1u);
                            }
                            bool publish = true;
                            if (!__atomic_load_n(&noRefill, __ATOMIC_ACQUIRE)) {
                                const unsigned next = Burst::pickNext(s, lastPushed);
                                __atomic_fetch_or(&activeMask, 1u << next, __ATOMIC_SEQ_CST);
                                if (__atomic_load_n(&cpuBusySlot, __ATOMIC_SEQ_CST) == int(next)) {
                                    // Worker is still copying next; recycle s without starving WM23.
                                    __atomic_fetch_and(&activeMask, ~(1u << next), __ATOMIC_SEQ_CST);
                                    __atomic_fetch_or(&activeMask, 1u << s, __ATOMIC_SEQ_CST);
                                    io.pushAddr(slotWord[s]);
                                    lastPushed = s;
                                    ++posted;
                                    ++busyHits;
                                    publish = false;
                                } else {
                                    io.pushAddr(slotWord[next]);
                                    lastPushed = next;
                                    ++posted;
                                }
                            }
                            if (publish) __atomic_store_n(&done, n + 1, __ATOMIC_RELEASE);
                        }
                    } else if (path == 8u) {
                        ++splitEof;
                    } else if (rdi & RdiArm::Update) {
                        ++rupOnly;
                    } else if (top) {
                        errTop = top; errRx = rx; errRdi = rdi; errDone = doneBits;
                        rc = -16;
                    }
                }
            }
        }
        if (rc || failure()) {
            io.mask();
            rc = fail(rc ? rc : -11);
        }
        unsigned cur = Inside;
        if (!__atomic_compare_exchange_n(&gate, &cur, unsigned(Open), false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            __atomic_store_n(&gate, unsigned(Closed), __ATOMIC_RELEASE);
        }
        return rc;
    }
};
} // namespace Live

struct LivePins {
    uintptr_t engine, front;
    unsigned faults() const { return signalFaults(); }
    uint64_t ticks() const { return mach_absolute_time(); }
    bool valid() const {
        return __atomic_load_n(&livePins.published, __ATOMIC_ACQUIRE) == 1 &&
            __atomic_load_n(&dmaEpoch, __ATOMIC_ACQUIRE) == 1 &&
            engine && front && !faults();
    }
    unsigned csid(unsigned off) const { return (off & 3) || off >= 0x600 || !valid() ? ~0u : rd32(engine, off); }
    unsigned vfe(unsigned off) const {
        return (off != K70Imx::Irq780::Bus && off != Writer::Consumed) || !valid() ? ~0u : rd32(front, off);
    }
    bool clear(unsigned i, unsigned bits) const {
        constexpr unsigned allowed[] = {
            StreamIrq::Top,
            StreamIrq::RxInfo | FrameTag::Status | StreamIrq::ResetDone,
            K70Imx::Irq780::Group12,
            StreamIrq::Events | StreamIrq::PathInfo
        };
        if (i >= 4 || !bits || (bits & ~allowed[i]) || !valid()) return false;
        wr32(engine, RdiIrq::status[i] + 8, bits);
        return true;
    }
    bool commit() const {
        if (!valid()) return false;
        __asm__ volatile("dsb sy" ::: "memory");
        wr32(engine, RdiIrq::Commit, 1u);
        __asm__ volatile("dsb sy" ::: "memory");
        return true;
    }
    void strobe(unsigned v) const {
        if (!valid()) return;
        wr32(engine, Packet::Strobe, v);
        __asm__ volatile("dsb sy" ::: "memory");
    }
    void pushAddr(unsigned word) const {
        if (!valid() || !word) return;
        wr32(front, Writer::Address, word);
        __asm__ volatile("dsb sy" ::: "memory");
        wr32(engine, 0x18u, 0x100010u);
        __asm__ volatile("dsb sy" ::: "memory");
    }
    int mask() const { return livePins.mask(); }
};
static LivePins livePinsB;
static Live::Engine liveIrq;
static uint16_t livePrevSub[Burst::SubPixels];

static void k70BurstIrq() {
    liveIrq.interrupt(livePinsB);
}

static IOLock *gLiveLock = nullptr;
static IOBufferMemoryDescriptor *gLiveHdrMem = nullptr;
static IOBufferMemoryDescriptor *gLiveShmMem = nullptr;
static IOBufferMemoryDescriptor *gLiveStageMem[2] = {nullptr, nullptr};
static K70CamShmHeader *gLiveHdr = nullptr;
static uint8_t *gLiveShm = nullptr;
static uint8_t *gLiveStage[2] = {nullptr, nullptr};
static unsigned gLiveReadyIdx = 0;
static uint64_t gLiveReadySeq = 0;
static K70CamShmHeader gLiveReadyMeta{};
static unsigned gLiveWant = 0;
static unsigned gLiveAuto = 0;
static unsigned gLiveShutdown = 0;
static unsigned gLiveState = K70_CAM_STATE_IDLE;
static int32_t gLiveClients = 0;
static int32_t gLiveLastErr = 0;
static unsigned gLivePublished = 0;

static void liveSetState(unsigned st, int32_t err = 0) {
    __atomic_store_n(&gLiveState, st, __ATOMIC_RELEASE);
    if (err) {
        __atomic_store_n(&gLiveLastErr, err, __ATOMIC_RELEASE);
        flight.lastErr = err;
    }
    if (gLiveLock && gLiveHdr) {
        IOLockLock(gLiveLock);
        gLiveHdr->state = st;
        gLiveHdr->activeSlot = (st == K70_CAM_STATE_STREAMING || st == K70_CAM_STATE_STARTING) ? 2u : 0u;
        if (err) gLiveHdr->lastErr = err;
        IOLockUnlock(gLiveLock);
    }
}

static bool liveInitMemory() {
    if (__atomic_load_n(&gLivePublished, __ATOMIC_ACQUIRE)) return true;
    gLiveLock = IOLockAlloc();
    if (!gLiveLock) return false;
    const IOOptionBits shared = static_cast<IOOptionBits>(kIODirectionInOut) |
                                static_cast<IOOptionBits>(kIOMemoryKernelUserShared);
    const IOOptionBits priv = static_cast<IOOptionBits>(kIODirectionInOut);
    gLiveHdrMem = IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task, shared, K70_CAM_HDR_BYTES, 4096);
    gLiveShmMem = IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task, shared, K70_CAM_BUF_BYTES, 4096);
    gLiveStageMem[0] = IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task, priv, K70_CAM_BUF_BYTES, 4096);
    gLiveStageMem[1] = IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task, priv, K70_CAM_BUF_BYTES, 4096);
    if (!gLiveHdrMem || !gLiveShmMem || !gLiveStageMem[0] || !gLiveStageMem[1]) {
        printf("[k70-cam-live] mem alloc failed\n");
        return false;
    }
    gLiveHdr = static_cast<K70CamShmHeader *>(gLiveHdrMem->getBytesNoCopy());
    gLiveShm = static_cast<uint8_t *>(gLiveShmMem->getBytesNoCopy());
    gLiveStage[0] = static_cast<uint8_t *>(gLiveStageMem[0]->getBytesNoCopy());
    gLiveStage[1] = static_cast<uint8_t *>(gLiveStageMem[1]->getBytesNoCopy());
    bzero(gLiveHdr, K70_CAM_HDR_BYTES);
    bzero(gLiveShm, K70_CAM_BUF_BYTES);
    bzero(gLiveStage[0], K70_CAM_BUF_BYTES);
    bzero(gLiveStage[1], K70_CAM_BUF_BYTES);
    gLiveHdr->magic = K70_CAM_SHM_MAGIC;
    gLiveHdr->version = K70_CAM_SHM_VERSION;
    gLiveHdr->state = K70_CAM_STATE_IDLE;
    gLiveHdr->sensorMask = 0x4u; // slot 2 IMX355 verified continuous 30 fps
    __atomic_store_n(&gLivePublished, 1u, __ATOMIC_RELEASE);
    return true;
}

static void livePublishService() {
    if (!liveInitMemory()) return;
    void *handle = OSMetaClass::preModLoad(g_kernel_kmod_info.name);
    if (!handle) {
        printf("[k70-cam-live] preModLoad failed\n");
        return;
    }
    fuxi_camera_service_static_init();
    if (OSMetaClass::postModLoad(handle)) {
        printf("[k70-cam-live] postModLoad failed\n");
        return;
    }
    fuxi_camera_service_start();
    k70_camera_service_record_hw((uint32_t)k70_cam_stats[1], 0x5650u, 0x5616u, 0x0355u, 0x02e0u, 0x4u);
    printf("[k70-cam-live] published AppleCamera shm=%u/%u stage=2x%u\n",
           K70_CAM_HDR_BYTES, K70_CAM_BUF_BYTES, K70_CAM_BUF_BYTES);
}

static void liveInvalidate(uint8_t *cpu, unsigned line) {
    __asm__ volatile("dsb sy" ::: "memory");
    for (uint64_t off = 0; off < Mem::MapBytes; off += line) {
        __asm__ volatile("dc ivac, %0" :: "r"(cpu + off) : "memory");
    }
    __asm__ volatile("dsb sy" ::: "memory");
}

template<class W> struct LivePath {
    W &io;
    ReceiverPages<W> &pages;
    DmaWindow::Session<ReceiverPages<W>> &x;
    LiveFlightLog &s;
    unsigned slotWord[Mem::Buffers]{};
    unsigned lineBytes = 64;
    uint64_t workerSeen = 0;
    uint64_t sessFrames = 0;
    uint64_t lastHealthUs = 0;
    bool hasPrev = false;
    bool allowInspect = false;
    bool sessionHalted = false;
    bool sessionArmed = false;
    unsigned prevEndAddr = 0, prevEndCons = 0, prevLastDoneSlot = Mem::Buffers;
    uint64_t prevTotalInFifo = 0, prevCompleted = 0, prevSofCount = 0;
    FrontAck::Log curFront{};

    static void store(uintptr_t va, unsigned o, unsigned v) {
        wr32(va, o, v);
        __asm__ volatile("dsb sy" ::: "memory");
    }
    bool owned() {
        return io.csidBase() && io.linesHeld() && pages.owns(poolEpoch) && livePins.valid() &&
            io.csid(0) == Csid::decoderVersion && io.vfe(0) == 0x30010000 && !parkedState(1);
    }
    unsigned packets() { return io.csid(Packet::Total); }
    unsigned csid(unsigned r) { return io.csid(r); }
    bool current() {
        return owned() && !liveIrq.failure() && !io.vfe(0xc28) && !io.vfe(0xc2c) &&
            io.vfe(Writer::Cfg) == WmGate::Run && io.csid(Csid::VcDt) == PathLatch::Running &&
            io.csid(Csid::Ctrl) == 1 && !io.csid(Packet::Corrections) && !io.csid(Packet::CrcErrors);
    }
    bool opticalReady() { return s.permit && sessionArmed && current(); }
    bool ready() { return opticalReady() && !liveIrq.count(); }

    void stepWorker() {
        if (!allowInspect) { IOSleep(2); return; }
        const uint64_t avail = liveIrq.count();
        if (avail <= workerSeen) { IOSleep(2); return; }
        const uint64_t k = avail - 1; // Always grab the newest completed frame.
        workerSeen = avail;
        unsigned sl = Mem::Buffers;
        Burst::FrameRec rec{};
        if (!liveIrq.acquireForCpu(k, sl, rec)) return;
        const auto &w = x.windows[sl];
        const unsigned writeIdx = 1u - __atomic_load_n(&gLiveReadyIdx, __ATOMIC_ACQUIRE);
        uint8_t *dst = gLiveStage[writeIdx];
        liveInvalidate(w.cpu, lineBytes);
        memcpy(dst, w.cpu, K70Imx::Bytes);
        const bool tailOk = x.slots[sl].tail(w);
        liveIrq.releaseFromCpu();
        bool crcOk = false;
        if (rec.longSeen) {
            crcOk = Layout::crc16(dst, K70Imx::Payload) == (rec.ftr & 0xffffu);
        }
        Burst::SampleOut out{};
        ++sessFrames;
        ++s.totalStaged;
        const bool doStats = (sessFrames <= 3) || ((sessFrames % 30u) == 0);
        if (doStats) {
            Burst::sampleRaw10(dst, livePrevSub, hasPrev, out);
            hasPrev = true;
        }
        if (gLiveLock) {
            IOLockLock(gLiveLock);
            gLiveReadyIdx = writeIdx;
            ++gLiveReadySeq;
            gLiveReadyMeta.magic = K70_CAM_SHM_MAGIC;
            gLiveReadyMeta.version = K70_CAM_SHM_VERSION;
            gLiveReadyMeta.state = K70_CAM_STATE_STREAMING;
            gLiveReadyMeta.activeSlot = 2u;
            gLiveReadyMeta.width = K70Imx::Width;
            gLiveReadyMeta.height = K70Imx::Height;
            gLiveReadyMeta.stride = K70Imx::Stride;
            gLiveReadyMeta.format = K70_CAM_FMT_RAW10_CSI;
            gLiveReadyMeta.bayerOrder = K70_CAM_BAYER_RGGB;
            gLiveReadyMeta.blackLevel = 64u;
            gLiveReadyMeta.frameBytes = K70Imx::Bytes;
            gLiveReadyMeta.crcOk = (crcOk && tailOk) ? 1u : 0u;
            gLiveReadyMeta.seq = gLiveReadySeq;
            gLiveReadyMeta.sofTicks = rec.sof;
            gLiveReadyMeta.hostNs = timeUs() * 1000ULL;
            gLiveReadyMeta.pktCount = rec.pkt;
            if (doStats) {
                for (unsigned p = 0; p < 4; p++) gLiveReadyMeta.mean[p] = out.mean[p];
            }
            gLiveReadyMeta.sensorMask = 0x4u;
            IOLockUnlock(gLiveLock);
        }
        if (doStats) {
            printf("[k70-cam-live] frame=%llu seq=%llu sl=%u crc=%u tail=%u busy=%u acq=%llu mean=%u,%u,%u,%u ch=%u\n",
                   (unsigned long long)sessFrames, (unsigned long long)gLiveReadySeq, sl,
                   unsigned(crcOk), unsigned(tailOk), liveIrq.busyHits,
                   (unsigned long long)s.totalAcquired,
                   out.mean[0], out.mean[1], out.mean[2], out.mean[3], out.changed);
        }
    }

    int clearResidual() {
        namespace I = K70Imx::Irq780;
        const unsigned top = io.csid(I::Top), rx = io.csid(I::Rx),
                       doneBits = io.csid(I::Done), rdi = io.csid(I::Rdi);
        const unsigned allowedRx = StreamIrq::RxInfo | FrameTag::Status | StreamIrq::ResetDone;
        if ((top & ~StreamIrq::Top) || (rx & ~allowedRx) ||
            (doneBits & ~I::Group12) || (rdi & ~(StreamIrq::PathInfo | StreamIrq::Events))) return -20;
        const unsigned bits[4] = {top, rx, doneBits, rdi};
        bool any = false;
        for (unsigned i = 0; i < 4; i++) {
            if (bits[i]) { store(io.csidBase(), RdiIrq::status[i] + 8, bits[i]); any = true; }
        }
        if (any) store(io.csidBase(), RdiIrq::Commit, 1u);
        for (auto r : RdiIrq::status) if (io.csid(r)) return -21;
        return 0;
    }

    bool halted() { return sessionHalted && owned() && io.vfe(Writer::Cfg) == WmGate::Cold && !io.csid(Csid::Ctrl); }
    bool ownsPosted() { return s.entries == 7 && dmaLog.posted == 7; }
    unsigned read(unsigned reg) { return reg == FrontAck::Status ? io.vfe(reg) : ~0u; }
    void pause() { IODelay(20); }
    bool clear(unsigned bits) {
        if (!bits || (bits & ~FrontAck::Both) || !halted()) return false;
        store(io.front.va, FrontAck::Clear, bits);
        return true;
    }
    bool commit() {
        if (!halted()) return false;
        store(io.front.va, FrontAck::Commit, 1u);
        return true;
    }
    int haltHardware() {
        if (!owned()) return -11;
        store(io.csidBase(), Csid::Ctrl, 0);
        IODelay(30);
        if (io.csid(Csid::Ctrl)) return -13;
        store(io.csidBase(), Csid::VcDt, PathLatch::Idle);
        if (io.csid(Csid::VcDt) != PathLatch::Idle) return -14;
        if (io.vfe(Writer::Cfg) == WmGate::Run) store(io.front.va, Writer::Cfg, WmGate::Stop);
        IODelay(30);
        if (io.vfe(Writer::Cfg) == WmGate::Stop) store(io.front.va, Writer::Cfg, WmGate::Cold);
        if (io.vfe(Writer::Cfg) != WmGate::Cold) return -16;
        store(io.csidBase(), Packet::Control, 0);
        if (io.csid(Packet::Control)) return -17;
        sessionArmed = false;
        sessionHalted = true;
        return 0;
    }
    bool closeGate() {
        for (unsigned i = 0; i < 400; i++) {
            if (liveIrq.close()) return true;
            IODelay(5);
        }
        return false;
    }
    int resolveSlots() {
        if (!s.permit || !owned() || !io.shut() || !gateLog.restored || gateLog.close || gateLog.rc) return -1;
        lineBytes = pages.lineSize();
        if (!lineBytes || (lineBytes & (lineBytes - 1)) || lineBytes > Mem::LevelPage) return -2;
        for (unsigned i = 0; i < Mem::Buffers; i++) {
            unsigned w = 0;
            if (!x.prepared(i, i + 1, w) || !w || (uint64_t(w) << 8) != Mem::base(i)) return -3;
            slotWord[i] = w;
        }
        dmaLog.posted = 7;
        s.entries = 7;
        return 0;
    }

    int runSession(unsigned idx) {
        const Burst::ResumePlan plan = idx > 0
            ? Burst::planResume(slotWord, prevEndAddr, prevEndCons,
                                prevTotalInFifo, prevCompleted, prevSofCount, prevLastDoneSlot)
            : Burst::ResumePlan{0u, 2u, 0u, 1u};
        const unsigned push0 = plan.push0;
        const unsigned push1 = plan.push1;
        workerSeen = 0; sessFrames = 0; hasPrev = false;
        allowInspect = false; sessionHalted = false; sessionArmed = false;
        curFront = {};
        liveSetState(K70_CAM_STATE_STARTING);

        liveIrq.reset(slotWord, push0, push1, plan.pushCount);
        if (!liveIrq.open()) { liveSetState(K70_CAM_STATE_ERROR, -30); return -30; }
        __atomic_store_n(&k70BurstArmed, 1u, __ATOMIC_RELEASE);

        store(io.csidBase(), Packet::Control, FrameTag::Select);
        if (idx > 0) {
            store(io.csidBase(), Packet::Strobe, 1u);
            IODelay(10);
            (void)clearResidual();
        }
        store(io.csidBase(), Csid::VcDt, PathLatch::Running);
        store(io.front.va, Writer::Cfg, WmGate::Run);
        s.writer = 1;
        if (plan.queued == 0u) {
            store(io.front.va, Writer::Address, slotWord[push0]);
            store(io.csidBase(), 0x18u, 0x100010u);
        }
        if (plan.queued <= 1u) {
            store(io.front.va, Writer::Address, slotWord[push1]);
            store(io.csidBase(), 0x18u, 0x100010u);
        }
        store(io.csidBase(), K70Imx::Irq780::Top + 4, RdiArm::Sources | 1u);
        store(io.csidBase(), Csid::Ctrl, 1u);
        sessionArmed = true;

        Optical::PulseLog opt{};
        auto &dry = io.dry;
        OpticalPort<LivePath<W>, W> wire{
            dry.sensor, dry.route.owner.guard, *this, io, opt, s.permit, timeUs() + 3500000
        };
        int rc = 0;
        if (!wire.granted() || !ready()) rc = -1;
        else if (!wire.run(Optical::Access::VerifyStandby) || !wire.granted()) rc = -2;
        else {
            opt.step = 2; opt.attempt = 1;
            if (!wire.run(Optical::Access::Start)) rc = -3;
            else {
                opt.started = 1;
                if (!wire.run(Optical::Access::VerifyRunning)) rc = -4;
                else {
                    opt.confirmed = 1; opt.step = 3;
                    allowInspect = true;
                    liveSetState(K70_CAM_STATE_STREAMING);
                    printf("[k70-cam-live] sess=%u streaming push=%u,%u queued=%u live16-wm23-resume\n", idx, push0, push1, plan.queued);
                    while (__atomic_load_n(&gLiveWant, __ATOMIC_ACQUIRE) &&
                           !__atomic_load_n(&gLiveShutdown, __ATOMIC_ACQUIRE)) {
                        if (__atomic_load_n(&gLiveAuto, __ATOMIC_ACQUIRE) && liveIrq.count() >= 30) {
                            __atomic_store_n(&gLiveAuto, 0u, __ATOMIC_RELEASE);
                            if (__atomic_load_n(&gLiveClients, __ATOMIC_ACQUIRE) <= 0) {
                                __atomic_store_n(&gLiveWant, 0u, __ATOMIC_RELEASE);
                            }
                            s.autoDone = 1;
                            break;
                        }
                        if (liveIrq.count() >= 600) {
                            printf("[k70-cam-live] session frame cap 600 reached, stopping cleanly\n");
                            __atomic_store_n(&gLiveWant, 0u, __ATOMIC_RELEASE);
                            break;
                        }
                        if (!current()) { rc = -6; break; }
                        // Spend ~99.9% of time outside WakeGuard so Adreno/SMMU stay unblocked.
                        bool ok = dry.route.owner.guard.gap([&]() {
                            for (unsigned j = 0; j < 25; j++) {
                                if (!__atomic_load_n(&gLiveWant, __ATOMIC_ACQUIRE) ||
                                    __atomic_load_n(&gLiveShutdown, __ATOMIC_ACQUIRE) ||
                                    (__atomic_load_n(&gLiveAuto, __ATOMIC_ACQUIRE) && liveIrq.count() >= 30) ||
                                    liveIrq.failure()) break;
                                stepWorker();
                            }
                        });
                        if (!ok) { rc = -7; break; }
                    }
                    allowInspect = false;
                }
            }
        }
        liveSetState(K70_CAM_STATE_STOPPING);
        if (opt.attempt) {
            opt.stopAttempt = 1;
            if (wire.run(Optical::Access::Stop)) {
                opt.stopped = 1;
                bool offOk = wire.run(Optical::Access::VerifyOff);
                for (unsigned retry = 0; !offOk && retry < 6u; retry++) {
                    if (!dry.route.owner.guard.gap([]() { IOSleep(10); }) || !owned()) break;
                    offOk = wire.run(Optical::Access::VerifyOff);
                }
                if (offOk) opt.control = 0;
                if (offOk) {
                    opt.off = 1;
                    const uint64_t tStop = timeUs();
                    unsigned prior = packets();
                    uint64_t same = tStop;
                    for (unsigned n = 0; n < 200; n++) {
                        if (!wire.wait() || !owned()) break;
                        const unsigned nowP = packets();
                        const uint64_t at = timeUs();
                        if (nowP != prior) { prior = nowP; same = at; }
                        else if (at - same >= 7000u || at - tStop >= 120000u) break;
                    }
                }
            }
        }
        __atomic_store_n(&liveIrq.noRefill, 1u, __ATOMIC_RELEASE);
        store(io.csidBase(), K70Imx::Irq780::Top + 4, 0u);
        if (!closeGate()) { livePins.mask(); if (!rc) rc = -18; }
        const int hrc = haltHardware();
        if (hrc && !rc) rc = hrc;
        const int rrc = clearResidual();
        if (rrc && !rc) rc = rrc;
        const int frc = FrontAck::retire(*this, curFront);
        if (frc && !rc) rc = frc;
        prevEndAddr = io.vfe(Writer::Address);
        prevEndCons = io.vfe(Writer::Consumed);
        prevLastDoneSlot = liveIrq.lastDoneSlot;
        prevTotalInFifo = uint64_t(plan.queued) + liveIrq.posted;
        prevCompleted = liveIrq.count() + liveIrq.busyHits;
        prevSofCount = liveIrq.sofCount;
        s.totalFrames += liveIrq.count();
        s.totalBusyDrop += liveIrq.busyHits;
        ++s.sessions;
        printf("[k70-cam-live] sess=%u stop rc=%d irq=%d frames=%llu staged=%llu busy=%u addr=0x%x cons=0x%x\n",
               idx, rc, liveIrq.failure(), (unsigned long long)liveIrq.count(),
               (unsigned long long)sessFrames, liveIrq.busyHits, prevEndAddr, prevEndCons);
        if (rc || liveIrq.failure()) {
            liveSetState(K70_CAM_STATE_ERROR, rc ? rc : liveIrq.failure());
            return -1;
        }
        liveSetState(K70_CAM_STATE_IDLE);
        return 0;
    }

    int retire() {
        if (!owned() || !edgeLog.closed || !edgeLog.quiesced || (s.sessions && !sessionHalted) || io.csid(Csid::Ctrl)) return -19;
        store(io.csidBase(), K70Imx::Irq780::Top + 4, RdiArm::Sources | 1u);
        if (clearResidual()) return -20;
        for (unsigned j = 0; j < 3; j++) {
            IODelay(50);
            if (!owned() || io.csid(Csid::VcDt) != PathLatch::Idle || io.csid(Csid::Ctrl) ||
                io.csid(Packet::Control) || io.vfe(Writer::Cfg) != WmGate::Cold ||
                io.vfe(0x2528)) return -21;
            for (auto r : RdiIrq::status) if (io.csid(r)) return -22;
            for (auto r : Link::FrontIrq) if (io.vfe(r)) return -23;
            if (!Retired::wmEnd.record(s.entries, io.vfe(Writer::Address), io.vfe(Writer::Consumed))) return -24;
        }
        if (!io.owned() || !io.shut()) return -25;
        s.quiesced = 1;
        for (unsigned i = 0; i < Mem::Buffers; i++) {
            captured.spans[i] = x.spans[i];
            captured.windows[i] = x.windows[i];
            captured.slots[i] = x.slots[i];
        }
        if (!pages.release(poolEpoch)) return -27;
        x.live = false;
        dmaLog.released = 1;
        s.staged = 1;
        return 0;
    }
};

template<class W> static bool streamBuffers(W &io, ReceiverPages<W> &pages,
        DmaWindow::Session<ReceiverPages<W>> &x, StreamControl<W> &edge) {
    auto &s = flight;
    unsigned arg = 0;
    PE_parse_boot_argn("csil", &arg, sizeof arg);
    s.permit = (arg == 1 || isolated()) ? 1u : 0u;
    livePinsB.engine = livePins.engine;
    livePinsB.front = livePins.front;
    LivePath<W> path{io, pages, x, s};
    s.phase = 1;
    s.rc = path.resolveSlots();
    if (!s.rc) {
        s.phase = 2;
        unsigned idx = 0;
        unsigned idleTicks = 0;
        while (!__atomic_load_n(&gLiveShutdown, __ATOMIC_ACQUIRE)) {
            if (!__atomic_load_n(&gLiveWant, __ATOMIC_ACQUIRE)) {
                if (idx >= 1 && __atomic_load_n(&gLiveClients, __ATOMIC_ACQUIRE) <= 0 && ++idleTicks >= 500) {
                    printf("[k70-cam-live] idle timeout after sess=%u, retiring cleanly\n", idx);
                    break;
                }
                io.dry.route.owner.guard.gap([]() { IOSleep(20); });
                continue;
            }
            idleTicks = 0;
            if (!path.owned()) { s.rc = -40; break; }
            if (path.runSession(idx++)) { s.rc = -41; break; }
        }
    }
    __atomic_store_n(&k70BurstArmed, 0u, __ATOMIC_RELEASE);
    s.edge = edge.close();
    if (!s.rc && !s.edge) s.cleanup = path.retire();
    else if (s.writer || s.entries) s.cleanup = -30;
    s.dropped = livePins.drop();
    s.phase = 4;
    if (s.rc || s.cleanup || s.edge || !s.dropped || !s.staged) {
        dmaLog.close = -31;
        if (s.writer || s.entries || !edgeLog.closed || !io.dry.route.owner.guard.ready())
            io.dry.route.r.abandon = 1;
        return false;
    }
    return true;
}

static int retireImages(bool shutdown) {
    auto &s = flight;
    if (!s.staged || !shutdown || !s.quiesced || !s.dropped || s.after || !dmaLog.released) return -32;
    s.after = 1;
    for (unsigned i = 0; i < Mem::Buffers; i++) {
        auto &w = captured.windows[i];
        if (w.cpu) { bzero(w.cpu, K70Imx::Alloc); cacheToPoc(w.cpu, K70Imx::Alloc); ++s.cleared; }
    }
    dmaLog.completed = s.entries;
    dmaLog.step = 3;
    s.finalOk = 1;
    return 0;
}

static void reportCapture() {
    const auto &s = flight;
    printf("[k70-cam-live] summary phase=%u rc=%d err=%d sess=%u auto=%u frames=%llu staged=%llu acq=%llu busy=%llu state=%u clients=%d\n",
           s.phase, s.rc, s.lastErr, s.sessions, s.autoDone,
           (unsigned long long)s.totalFrames, (unsigned long long)s.totalStaged,
           (unsigned long long)s.totalAcquired, (unsigned long long)s.totalBusyDrop,
           __atomic_load_n(&gLiveState, __ATOMIC_ACQUIRE),
           __atomic_load_n(&gLiveClients, __ATOMIC_ACQUIRE));
}

extern "C" {
void k70_cam_live_client_opened(void) {
    int32_t c = __atomic_add_fetch(&gLiveClients, 1, __ATOMIC_ACQ_REL);
    printf("[k70-cam-live] client open count=%d\n", c);
}
void k70_cam_live_client_closed(void) {
    int32_t c = __atomic_sub_fetch(&gLiveClients, 1, __ATOMIC_ACQ_REL);
    if (c <= 0 && !__atomic_load_n(&gLiveAuto, __ATOMIC_ACQUIRE)) {
        __atomic_store_n(&gLiveWant, 0u, __ATOMIC_RELEASE);
    }
    printf("[k70-cam-live] client close count=%d want=%u\n", c, __atomic_load_n(&gLiveWant, __ATOMIC_ACQUIRE));
}
int k70_cam_live_request_start(uint32_t slot) {
    if (!__atomic_load_n(&gLivePublished, __ATOMIC_ACQUIRE) ||
        __atomic_load_n(&gLiveShutdown, __ATOMIC_ACQUIRE)) return -1;
    if (slot != 2u) {
        printf("[k70-cam-live] start slot=%u unsupported (only slot=2 IMX355)\n", slot);
        return -2;
    }
    __atomic_store_n(&gLiveAuto, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&gLiveWant, 1u, __ATOMIC_RELEASE);
    printf("[k70-cam-live] start req slot=%u\n", slot);
    return 0;
}
void k70_cam_live_request_stop(void) {
    __atomic_store_n(&gLiveAuto, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&gLiveWant, 0u, __ATOMIC_RELEASE);
    printf("[k70-cam-live] stop req\n");
}
int k70_cam_live_acquire(uint64_t lastSeq, uint64_t out[9]) {
    if (!gLiveLock || !gLiveShm || !gLiveHdr) return -2;
    IOLockLock(gLiveLock);
    const uint64_t seq = gLiveReadySeq;
    if (seq == 0) {
        IOLockUnlock(gLiveLock);
        return -1; // kIOReturnNoMedia
    }
    if (seq == lastSeq) {
        IOLockUnlock(gLiveLock);
        return 1; // kIOReturnStillOpen (reuse staged frame)
    }
    const unsigned idx = gLiveReadyIdx;
    const K70CamShmHeader meta = gLiveReadyMeta;
    memcpy(gLiveShm, gLiveStage[idx], meta.frameBytes);
    *gLiveHdr = meta;
    IOLockUnlock(gLiveLock);
    out[0] = meta.seq;
    out[1] = meta.activeSlot;
    out[2] = meta.width;
    out[3] = meta.height;
    out[4] = meta.stride;
    out[5] = meta.bayerOrder;
    out[6] = meta.blackLevel;
    out[7] = meta.crcOk;
    out[8] = meta.sofTicks;
    uint64_t acq = __atomic_add_fetch(&flight.totalAcquired, 1ULL, __ATOMIC_RELAXED);
    if (acq == 1 || (acq % 60ULL) == 0) {
        printf("[k70-cam-live] acquire #%llu seq=%llu crc=%u\n",
               (unsigned long long)acq, (unsigned long long)meta.seq, meta.crcOk);
    }
    return 0;
}
void k70_cam_live_status(uint64_t out[5]) {
    out[0] = __atomic_load_n(&gLiveState, __ATOMIC_ACQUIRE);
    out[1] = 2u;
    out[2] = gLiveLock ? __atomic_load_n(&gLiveReadySeq, __ATOMIC_ACQUIRE) : 0ULL;
    out[3] = (uint64_t)(int64_t)__atomic_load_n(&gLiveLastErr, __ATOMIC_ACQUIRE);
    out[4] = 0x4u;
}
IOBufferMemoryDescriptor *k70_cam_live_memory(uint32_t type) {
    IOBufferMemoryDescriptor *m = nullptr;
    if (type == K70_CAM_MEM_HEADER) m = gLiveHdrMem;
    else if (type == K70_CAM_MEM_FRAME) m = gLiveShmMem;
    if (m) m->retain();
    return m;
}
void k70_cam_live_shutdown(void) {
    __atomic_store_n(&gLiveAuto, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&gLiveWant, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&gLiveShutdown, 1u, __ATOMIC_RELEASE);
}
} // extern "C"
