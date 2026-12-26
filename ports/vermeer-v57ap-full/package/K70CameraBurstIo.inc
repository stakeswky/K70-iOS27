// SPDX-License-Identifier: BSD-2-Clause-Patent
// Isolated IMX355 slot 2 continuous 30-frame x 2 stop/start diagnostic.
// Reuses the 3 pre-mapped SMMU buffers with ISR-side refill and Dekker-safe
// worker cache invalidation. Keeps the exact contract expected by WakeIo and
// DmaWindowIo (flight.{staged,retire,entries,writer}, streamBuffers, retireImages,
// reportCapture). No pixels or pointers ever leave phone RAM.
struct BurstLog {
    unsigned phase, permit, writer, entries, staged, dropped, quiesced;
    unsigned after, guarded, cleared, finalOk;
    int rc, edge, cleanup, retire;
    Burst::SessionLog sess[Burst::Sessions];
    Layout::Note lastLayout[Mem::Buffers];
    StreamStats::Frame lastStats[Mem::Buffers];
};
static BurstLog flight;
struct BurstKept {
    K70Imx::Mapped spans[Mem::Buffers];
    Mem::Window windows[Mem::Buffers];
    Mem::Ownership slots[Mem::Buffers];
};
static BurstKept captured;
static Burst::Engine burstIrq;
static uint16_t burstPrevSub[Burst::SubPixels];

struct BurstPins {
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
static BurstPins burstPins;

static void k70BurstIrq() {
    burstIrq.interrupt(burstPins);
}

static void burstInvalidate(uint8_t *cpu, unsigned line) {
    __asm__ volatile("dsb sy" ::: "memory");
    for (uint64_t off = 0; off < Mem::MapBytes; off += line) {
        __asm__ volatile("dc ivac, %0" :: "r"(cpu + off) : "memory");
    }
    __asm__ volatile("dsb sy" ::: "memory");
}

template<class W> struct BurstPath {
    W &io;
    ReceiverPages<W> &pages;
    DmaWindow::Session<ReceiverPages<W>> &x;
    BurstLog &s;
    unsigned slotWord[Mem::Buffers]{};
    unsigned inspected = 0;
    unsigned maxScanUs = 0;
    unsigned lineBytes = 64;
    unsigned curSkipped = 0, curCrcPass = 0, curCrcFail = 0, curTailFail = 0, curPadFail = 0;
    bool hasPrev = false;
    bool allowInspect = false;
    bool sessionHalted = false;
    bool sessionArmed = false;
    FrontAck::Log curFront{};

    static void store(uintptr_t va, unsigned o, unsigned v) {
        wr32(va, o, v);
        __asm__ volatile("dsb sy" ::: "memory");
    }
    bool owned() {
        return io.csidBase() && io.linesHeld() && pages.owns(poolEpoch) && livePins.valid() &&
            io.csid(0) == Csid::decoderVersion && io.vfe(0) == 0x30010000 &&
            !parkedState(1);
    }
    unsigned packets() { return io.csid(Packet::Total); }
    unsigned csid(unsigned r) { return io.csid(r); }
    bool current() {
        return owned() && !burstIrq.failure() && !io.vfe(0xc28) && !io.vfe(0xc2c) &&
            io.vfe(Writer::Cfg) == WmGate::Run && io.csid(Csid::VcDt) == PathLatch::Running &&
            io.csid(Csid::Ctrl) == 1 && !io.csid(Packet::Corrections) && !io.csid(Packet::CrcErrors);
    }
    bool opticalReady() { return s.permit && sessionArmed && current(); }
    bool ready() { return opticalReady() && !burstIrq.count(); }

    // Called inside guard.gap() with SMMU lock released.
    void stepWorker() {
        if (!allowInspect) { IOSleep(1); return; }
        const unsigned avail = burstIrq.count();
        if (inspected >= avail) { IOSleep(1); return; }
        if (avail - inspected > 1) {
            // Skip stale frames only so we always chase the newest completed slot.
            while (inspected + 1 < avail) {
                ++curSkipped;
                ++inspected;
            }
        }
        const unsigned k = inspected;
        unsigned sl = Mem::Buffers;
        if (!burstIrq.acquireForCpu(k, sl)) {
            ++curSkipped;
            ++inspected;
            return;
        }
        const uint64_t t0 = timeUs();
        const auto &w = x.windows[sl];
        const auto &slot = x.slots[sl];
        burstInvalidate(w.cpu, lineBytes);
        const bool tailOk = slot.tail(w);
        auto &rec = burstIrq.frames[k];
        bool crcOk = false;
        if (rec.longSeen) {
            const unsigned expect = rec.ftr & 0xffffu;
            crcOk = Layout::crc16(w.cpu, K70Imx::Payload) == expect;
        }
        Burst::SampleOut out{};
        Burst::sampleRaw10(w.cpu, burstPrevSub, hasPrev, out);
        hasPrev = true;
        burstIrq.releaseFromCpu();
        const unsigned dt = unsigned(timeUs() - t0);
        if (dt > maxScanUs) maxScanUs = dt;
        rec.inspected = 1;
        rec.tailOk = tailOk ? 1 : 0;
        rec.crcOk = crcOk ? 1 : 0;
        rec.padBad = out.padBad;
        for (unsigned p = 0; p < 4; p++) rec.mean[p] = out.mean[p];
        rec.changed = out.changed;
        rec.diffSum = out.diffSum;
        if (tailOk) {
            if (crcOk) ++curCrcPass; else ++curCrcFail;
        } else {
            ++curTailFail;
        }
        if (out.padBad) ++curPadFail;
        ++inspected;
    }

    int clearResidual() {
        namespace I = K70Imx::Irq780;
        const unsigned top = io.csid(I::Top);
        const unsigned rx = io.csid(I::Rx);
        const unsigned doneBits = io.csid(I::Done);
        const unsigned rdi = io.csid(I::Rdi);
        const unsigned allowedRx = StreamIrq::RxInfo | FrameTag::Status | StreamIrq::ResetDone;
        if ((top & ~StreamIrq::Top) || (rx & ~allowedRx) ||
            (doneBits & ~I::Group12) || (rdi & ~(StreamIrq::PathInfo | StreamIrq::Events))) {
            return -20;
        }
        const unsigned bits[4] = {top, rx, doneBits, rdi};
        bool any = false;
        for (unsigned i = 0; i < 4; i++) {
            if (bits[i]) { store(io.csidBase(), RdiIrq::status[i] + 8, bits[i]); any = true; }
        }
        if (any) store(io.csidBase(), RdiIrq::Commit, 1u);
        for (auto r : RdiIrq::status) if (io.csid(r)) return -21;
        return 0;
    }

    // FrontAck::retire adapter.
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

    bool closeBurstGate() {
        for (unsigned i = 0; i < 400; i++) {
            if (burstIrq.close()) return true;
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

    int runSession(unsigned idx, unsigned push0, unsigned push1, unsigned queued) {
        auto &log = s.sess[idx];
        const unsigned pushCount = queued >= 2u ? 0u : (2u - queued);
        log.firstPush[0] = push0; log.firstPush[1] = push1;
        inspected = maxScanUs = curSkipped = curCrcPass = curCrcFail = curTailFail = curPadFail = 0;
        hasPrev = false; allowInspect = false; sessionHalted = false; sessionArmed = false;
        curFront = {};

        log.basePkt = packets();
        log.startAddr = io.vfe(Writer::Address);
        log.startCons = io.vfe(Writer::Consumed);

        burstIrq.reset(slotWord, push0, push1, true, pushCount);
        if (!burstIrq.open()) { log.rc = -30; return -30; }
        __atomic_store_n(&k70BurstArmed, 1u, __ATOMIC_RELEASE);

        store(io.csidBase(), Packet::Control, FrameTag::Select);
        if (idx > 0) {
            // Reset one-shot long-packet capture latch left over from session 0 drain.
            store(io.csidBase(), Packet::Strobe, 1u);
            IODelay(10);
            (void)clearResidual();
        }
        store(io.csidBase(), Csid::VcDt, PathLatch::Running);
        store(io.front.va, Writer::Cfg, WmGate::Run);
        s.writer = 1;
        if (queued == 0u) {
            store(io.front.va, Writer::Address, slotWord[push0]);
            store(io.csidBase(), 0x18u, 0x100010u);
        }
        if (queued <= 1u) {
            store(io.front.va, Writer::Address, slotWord[push1]);
            store(io.csidBase(), 0x18u, 0x100010u);
        }
        // Ensure CSID top mask is active for this session before resuming.
        store(io.csidBase(), K70Imx::Irq780::Top + 4, RdiArm::Sources | 1u);
        store(io.csidBase(), Csid::Ctrl, 1u);
        sessionArmed = true;

        Optical::PulseLog opt{};
        auto &dry = io.dry;
        OpticalPort<BurstPath<W>, W> wire{
            dry.sensor, dry.route.owner.guard, *this, io, opt, s.permit, timeUs() + 3500000
        };
        uint64_t tStart = 0;
        if (!wire.granted() || !ready()) { log.rc = -1; }
        else if (!wire.run(Optical::Access::VerifyStandby) || !wire.granted()) { log.rc = -2; }
        else {
            opt.step = 2; tStart = timeUs(); opt.attempt = 1;
            if (!wire.run(Optical::Access::Start)) { log.rc = -3; }
            else {
                opt.started = 1;
                if (!wire.run(Optical::Access::VerifyRunning)) { log.rc = -4; }
                else {
                    opt.confirmed = 1; opt.step = 3;
                    allowInspect = true;
                    while (true) {
                        const uint64_t age = timeUs() - tStart;
                        if (burstIrq.count() >= Burst::TargetFrames) break;
                        if (age >= Burst::SessionWaitUs) { log.timed = 1; log.rc = -5; break; }
                        if (!current()) { log.rc = -6; break; }
                        if (!wire.wait()) { log.rc = -7; break; }
                    }
                    allowInspect = false;
                    // Drain one last pending frame before issuing STOP if already ready.
                    if (inspected < burstIrq.count()) {
                        allowInspect = true;
                        dry.route.owner.guard.gap([&]() { stepWorker(); });
                        allowInspect = false;
                    }
                }
            }
        }

        // Always stop the sensor if START may have been issued.
        if (opt.attempt) {
            opt.stopAttempt = 1;
            const bool sent = wire.run(Optical::Access::Stop);
            log.elapsedUs = unsigned(timeUs() - tStart);
            if (!sent) { log.stopRc = -10; }
            else {
                opt.stopped = 1; log.stopOk = 1;
                bool offOk = wire.run(Optical::Access::VerifyOff);
                for (unsigned retry = 0; !offOk && retry < 6u; retry++) {
                    if (!dry.route.owner.guard.gap([]() { IOSleep(10); }) || !owned()) break;
                    offOk = wire.run(Optical::Access::VerifyOff);
                }
                if (offOk) opt.control = 0;
                if (!offOk) { log.stopRc = -11; }
                else {
                    opt.off = 1; log.offOk = 1;
                    const uint64_t tStop = timeUs();
                    unsigned prior = packets();
                    uint64_t same = tStop;
                    for (unsigned n = 0; n < 200; n++) {
                        if (!wire.wait() || !owned()) { log.stopRc = -12; break; }
                        const unsigned nowP = packets();
                        const uint64_t at = timeUs();
                        if (nowP != prior) { prior = nowP; same = at; }
                        else if (at - same >= 1000u * Burst::IdleMs) {
                            log.drainUs = unsigned(at - tStop);
                            break;
                        }
                        if (at - tStop >= Burst::DrainUs) { log.stopRc = -13; break; }
                    }
                }
            }
        }

        __atomic_store_n(&burstIrq.noRefill, 1u, __ATOMIC_RELEASE);
        // Mask CSID top mask (GIC deferred SPI stays unmasked until final edge.close()).
        store(io.csidBase(), K70Imx::Irq780::Top + 4, 0u);
        if (!closeBurstGate()) {
            livePins.mask();
            log.stopRc = -18;
        }
        const int hrc = haltHardware();
        if (hrc && !log.stopRc) log.stopRc = hrc;
        log.residRc = clearResidual();
        log.frontRc = FrontAck::retire(*this, curFront);
        log.frontBefore = uint8_t(curFront.before >> 8);
        log.frontAfter = uint8_t(curFront.after >> 8);
        log.endPkt = packets();
        log.endAddr = io.vfe(Writer::Address);
        log.endCons = io.vfe(Writer::Consumed);
        log.inspected = inspected; log.skipped = curSkipped; log.maxScanUs = maxScanUs;
        log.crcPass = curCrcPass; log.crcFail = curCrcFail;
        log.tailFail = curTailFail; log.padFail = curPadFail;
        burstIrq.summarize(log);
        return (log.stopRc || log.residRc || log.frontRc || burstIrq.failure()) ? -1 : 0;
    }

    int retire() {
        if (!owned() || !edgeLog.closed || !edgeLog.quiesced || !sessionHalted || io.csid(Csid::Ctrl)) return -19;
        // Restore TOP mask to RdiArm's expected armed value before unwinding RdiArm::Stage.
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
    s.permit = arg == 1;
    burstPins.engine = livePins.engine;
    burstPins.front = livePins.front;
    BurstPath<W> path{io, pages, x, s};
    s.phase = 1;
    s.rc = path.resolveSlots();
    if (!s.rc) {
        s.phase = 2;
        const int r0 = path.runSession(0, 0, 1, 0u);
        if (!r0) {
            io.dry.route.owner.guard.gap([]() { IOSleep(20); });
            if (path.owned()) {
                s.phase = 3;
                // WM23 retains 0, 1, or 2 unconsumed slots across Stop->Cold->Run depending on
                // whether a partial SOF arrived before halt (IMX355=1, OVX8000/OV16A1Q=2).
                const auto plan = Burst::planResume(
                    path.slotWord, s.sess[0].endAddr, s.sess[0].endCons,
                    s.sess[0].posted, s.sess[0].doneCount, s.sess[0].sofCount,
                    burstIrq.lastDoneSlot);
                path.runSession(1, plan.push0, plan.push1, plan.queued);
            }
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

struct BurstRetiredPages : Mem::Arm64Lines {
    bool current(const Mem::Window &w, const K70Imx::Mapped &m) {
        return flight.staged && flight.quiesced && !flight.cleanup && flight.dropped &&
            edgeLog.closed && !edgeLog.retained && !signalFaults() && w.epoch == poolEpoch &&
            w.matches(m) && w.cpu == pool.frame[w.index].cpu && Backing{}.wired(w.epoch) &&
            binding.revoked && !binding.valid && !pool.retain && boundReport.detached &&
            !boundReport.abandon && mapping.quiesced && mapping.faulting && mapping.restored &&
            mapping.tlb && !mapping.fsr && !mapping.irq && !mapping.close &&
            !lease.held && powerLog.off && powerLog.hubClean && !powerLog.release &&
            clocks.closed && !clocks.close && !__atomic_load_n(&dmaEpoch, __ATOMIC_ACQUIRE);
    }
};

static int retireImages(bool shutdown) {
    auto &s = flight;
    if (!s.staged) return -32;
    if (!shutdown || !s.quiesced || !s.dropped || s.after || !dmaLog.released) return -33;
    BurstRetiredPages retired;
    for (unsigned i = 0; i < Mem::Buffers; i++) {
        const auto &w = captured.windows[i];
        auto &m = captured.spans[i];
        auto &slot = captured.slots[i];
        if (!retired.current(w, m) || !slot.same(w, m) || slot.state != Mem::Control::Posted) return -34;
        slot.state = Mem::Control::Reading;
        if (slot.transition(retired, w, m, true) || !retired.current(w, m)) return -35;
        ++dmaLog.toCpu; ++dmaChanges;
        if (!slot.tail(w)) return -36;
        ++s.guarded; ++dmaLog.guarded;
        slot.state = Mem::Control::Ready;
    }
    s.after = 1;
    // Full 2464-row layout proof on the final completed slot of session 1 (or 0).
    const auto &ls = s.sess[1].doneCount ? s.sess[1] : s.sess[0];
    if (ls.doneCount > 0) {
        const unsigned fi = ls.doneCount - 1 < Burst::MaxFrames ? ls.doneCount - 1 : Burst::MaxFrames - 1;
        const auto &fr = ls.frames[fi];
        if (fr.slot < Mem::Buffers && fr.longSeen) {
            Layout::measure(captured.windows[fr.slot].cpu, K70Imx::Bytes,
                            fr.ftr & 0xffffu, true, s.lastLayout[fr.slot]);
        }
    }
    for (unsigned i = 0; i < Mem::Buffers; i++) {
        auto &w = captured.windows[i];
        auto &m = captured.spans[i];
        auto &slot = captured.slots[i];
        if (!retired.current(w, m) || !slot.tail(w)) return -38;
        bzero(w.cpu, K70Imx::Alloc);
        cacheToPoc(w.cpu, K70Imx::Alloc);
        ++s.cleared; ++dmaLog.retired;
        slot = {}; m = {}; w = {};
    }
    bzero(burstPrevSub, sizeof(burstPrevSub));
    dmaLog.completed = s.entries;
    dmaLog.step = 3;
    s.finalOk = (s.guarded == 3 && s.cleared == 3 && s.sess[0].passed && s.sess[1].passed) ? 1 : 0;
    return 0;
}

static void reportCapture() {
    const auto &s = flight;
    printf("[k70-imx-flight] phase=%u permit=%u rc=%d posts=0x%x edge=%d cleanup=%d retire=%d quiet=%u staged=%u drop=%u ok=%u\n",
        s.phase, s.permit, s.rc, s.entries, s.edge, s.cleanup, s.retire, s.quiesced, s.staged, s.dropped, s.finalOk);
    for (unsigned i = 0; i < Burst::Sessions; i++) {
        const auto &r = s.sess[i];
        printf("[k70-imx-bsess] s=%u pass=%u rc=%d irq=%d stop=%d front=%d res=%d done=%u posted=%u irqs=%u sof=%u split=%u late=%u busy=%u us=%u drain=%u push=%u,%u first=%u unexp=%u pkt=%u->%u\n",
            i, unsigned(r.passed), r.rc, r.irqErr, r.stopRc, r.frontRc, r.residRc,
            r.doneCount, r.posted, r.irqs, r.sofCount, r.splitEof, r.late, r.busyHits,
            r.elapsedUs, r.drainUs, r.firstPush[0], r.firstPush[1], r.firstSlot, r.unexpectedSlot,
            r.basePkt, r.endPkt);
        printf("[k70-imx-baddr] s=%u front=0x%x->0x%x addr=0x%x->0x%x cons=0x%x->0x%x\n",
            i, r.frontBefore, r.frontAfter, r.startAddr, r.endAddr, r.startCons, r.endCons);
        printf("[k70-imx-btime] s=%u per=%u..%u act=%u..%u bad=%u,%u,%u insp=%u skip=%u crc=%u/%u tail=%u scan_us=%u rearm=%u short=%u(0x%x) mean=%u..%u chg=%llu\n",
            i, r.minPeriod, r.maxPeriod, r.minActive, r.maxActive, r.badPktDelta, r.badHdr, r.badOrder,
            r.inspected, r.skipped, r.crcPass, r.crcPass + r.crcFail, r.tailFail,
            r.maxScanUs, r.rearmCount, r.shortSeen, r.shortHdr,
            r.minMean, r.maxMean, (unsigned long long)r.totalChanged);
        if (r.irqErr) {
            printf("[k70-imx-berr] s=%u top=0x%x rx=0x%x rdi=0x%x done=0x%x bus=0x%x flt=%u ecc=%u crc=%u\n",
                i, r.errTop, r.errRx, r.errRdi, r.errDone, r.errBus, r.errFault, r.errEcc, r.errCrc);
        }
        const unsigned n = r.doneCount < Burst::MaxFrames ? r.doneCount : Burst::MaxFrames;
        for (unsigned k = 0; k < n; k++) {
            const auto &f = r.frames[k];
            const unsigned dsof = k ? unsigned(f.sof - r.frames[k - 1].sof) : 0;
            const unsigned act = f.eof > f.sof ? unsigned(f.eof - f.sof) : 0;
            const unsigned dp = f.pkt - (k ? r.frames[k - 1].pkt : r.basePkt);
            printf("[k70-imx-bf] s=%u n=%u sl=%u d=%u a=%u p=%u j=%u in=%u c=%u t=%u m=%u,%u,%u,%u ch=%u\n",
                i, k, unsigned(f.slot), dsof, act, dp, unsigned(f.joint), unsigned(f.inspected),
                unsigned(f.crcOk), unsigned(f.tailOk), f.mean[0], f.mean[1], f.mean[2], f.mean[3], f.changed);
            if ((k & 3u) == 3u) IODelay(2000);
        }
    }
    for (unsigned i = 0; i < Mem::Buffers; i++) {
        const auto &a = s.lastLayout[i];
        if (a.used) {
            printf("[k70-imx-layout] n=%u used=%u pitch=%u aligned=%u match=%u hits=%u proof=%u\n",
                i, a.used, a.period, a.aligned, a.first, a.crcHits, a.evidence);
        }
    }
    printf("[k70-imx-done] after=%u guards=%u cleared=%u s0=%u s1=%u ok=%u delivered=0\n",
        s.after, s.guarded, s.cleared, s.sess[0].doneCount, s.sess[1].doneCount, s.finalOk);
}
