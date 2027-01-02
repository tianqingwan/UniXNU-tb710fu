// SPDX-License-Identifier: BSD-2-Clause-Patent
// Sole writer: the DCVS kernel thread. The PM thread trades a ticket and
// observes a frozen response. Neither ioctl/sysctl nor ArmCpu runs the sequence.
#include "SlumberGate.h"
static SlGate::Recorder gSlGate{};
static uint64_t slGateTicks() {
#if defined(__aarch64__) || defined(__arm64__)
    uint64_t ticks;
    __asm__ volatile("isb\n\tmrs %0, cntvct_el0" : "=r"(ticks));
    return ticks;
#else
    return mach_absolute_time();
#endif
}
struct SlResult {
    SlGate::Trace dispatch{};
    SlGmu g{};
    SlCx x{};
    uint64_t epoch = 0;
    unsigned seq=0, mode=0, test=0, runs=0, pass=0, fail=0, step=0, restored=0;
    unsigned gxOff=0, fenceOk=0, completed=0, issued=0, retired=0, fuse=UINT32_MAX;
    unsigned jobs=0, downUs=0, upUs=0, faults[3]={}, bcl=0, busy=0, route=0;
    int rc=0, scm=-999, recover=0;
};
static TbGpu::Published<SlResult> gSlResult{};
static unsigned gSlCredits=0;
static uint64_t gSlLastRestored=0, gSlTimeout=0, gSlPassed=0;
static unsigned slTime(uint64_t start) {
    uint64_t ns=0;
    absolutetime_to_nanoseconds(mach_absolute_time()-start,&ns);
    return static_cast<unsigned>(ns/1000u);
}
static bool slFaults(SlResult &r) {
    r.faults[0]=__atomic_load_n(&gSmmuGlobalFault,__ATOMIC_ACQUIRE);
    r.faults[1]=__atomic_load_n(&gSmmuGmuFault,__ATOMIC_ACQUIRE);
    r.faults[2]=__atomic_load_n(&gSmmuGpuFault,__ATOMIC_ACQUIRE);
    return r.faults[0] || r.faults[1] || r.faults[2];
}
static void slPoison() {
    __atomic_store_n(&gSlPoisoned,1u,__ATOMIC_RELEASE);
    __atomic_store_n(&gGpuWakeFault,1u,__ATOMIC_RELEASE);
    __atomic_store_n(&gGpuOobBlock,unsigned(kGpuOobLost),__ATOMIC_RELEASE);
    __atomic_store_n(&gSlCredits,0u,__ATOMIC_RELEASE);
}
static bool slLive() {
    return !__atomic_load_n(&gSlPoisoned,__ATOMIC_ACQUIRE) &&
        !__atomic_load_n(&gGpuOobBlock,__ATOMIC_ACQUIRE) &&
        gpuSleepHealthy(__atomic_load_n(&gGpuSleepEpoch,__ATOMIC_ACQUIRE));
}
static void slSignal() {
    thread_wakeup(event_t(&gSlTicket));
    tb710fu_interaction_started(mach_absolute_time());
}
static bool slMaskedReady() {
    const auto t=SlControl::get(gSlTicket);
    if (!SlControl::seq(t) || SlControl::state(t)!=SlControl::Parked || !slLive() ||
        __atomic_load_n(&gGpuGate,__ATOMIC_ACQUIRE)!=kSlToken) return false;
    TbGpu::Bind bind{};
    SlResult r{};
    return gGpuBind.read(bind) && bind.sequence==SlControl::seq(t) &&
        gSlResult.read(r) && r.seq==bind.sequence && r.mode==SlControl::mode(t) &&
        bind.epoch==r.epoch && gpuSleepHealthy(r.epoch) && r.gxOff && !r.rc &&
        r.jobs==__atomic_load_n(&gGpuJobs,__ATOMIC_ACQUIRE) &&
        __atomic_load_n(&gGpuSleepAck,__ATOMIC_ACQUIRE)==r.epoch+kSleepReady &&
        SlControl::get(gSlTicket)==t;
}
static void slQuiesceTests() {
    using namespace SlControl;
    // If a genuine PM notification intersects an awake pulse, finish this
    // cycle first, then cancel any remaining iterations. No new hardware work.
    for (unsigned i=0;i<1500;++i) {
        const auto t=get(gSlTicket);
        if (!t || seq(t)) return;
        if (state(t)==Pending && move(gSlTicket,t,0)) return;
        if (state(t)==Running && move(gSlTicket,t,at(t,Waking))) slSignal();
        IOSleep(1);
    }
}
static void slPmResume(uint64_t t) {
    using namespace SlControl;
    if (!seq(t)) return;
    const auto wake=at(t,Waking);
    for (;;) {
        const auto now=get(gSlTicket);
        if (!now || at(now,Waking)!=wake) return;
        if (state(now)==Pending && move(gSlTicket,now,0)) {
            __atomic_store_n(&gSlLastRestored,wake,__ATOMIC_RELEASE);
            return;
        }
        if (now==wake || move(gSlTicket,now,wake)) break;
    }
    slSignal();
    const auto start=mach_absolute_time();
    while (get(gSlTicket)==wake && slTime(start)<200000u) IOSleep(1);
    // Only the hardware owner may release a reservation. Never let a timeout
    // run another recovery on the PM thread or unmask a half-rebuilt CP.
    if (get(gSlTicket)==wake) __atomic_store_n(&gSlTimeout,wake,__ATOMIC_RELEASE);
}

static bool slLock(uint64_t running,SlResult &r) {
    const auto start=mach_absolute_time();
    if (r.seq) gSlGate.begin();
    for (unsigned i=0;i<50 && slTime(start)<50000u;++i) {
        if (SlControl::get(gSlTicket)!=running || !gpuSleepHealthy(r.epoch)) return false;
        if (tb710fu_a750_publish_try_lock(r.test)) {
            uint64_t free=0;
            if (__atomic_compare_exchange_n(&gGpuGate,&free,kSlToken,false,__ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE)) {
                if (gpuDrained(r.completed) && !gSubmit.retireCompleted() && !gSubmit.outstanding() &&
                    !gSubmit.poisoned() && gSubmit.tableMode() && gpuDrained(r.completed)) {
                    r.jobs=__atomic_load_n(&gGpuJobs,__ATOMIC_ACQUIRE);
                    return true;
                }
                __atomic_store_n(&gGpuGate,0ull,__ATOMIC_RELEASE);
            }
            tb710fu_a750_publish_unlock();
        }
        IOSleep(1);
    }
    return false;
}

static int slIrqOpen() {
    auto &io=gGmuDevice.io;
    if (cpWrite32(&io,TB_CP_RBBM_INT_CLEAR_CMD,TB_CP_A750_GPU_IRQ_MASK) ||
        cpWrite32(&io,TB_CP_RBBM_INT_0_MASK,TB_CP_A750_GPU_IRQ_MASK) ||
        io.barrier(io.cookie)) return -1701;
    __atomic_fetch_and(&gSlIrqs,~kSlIrqClosed,__ATOMIC_RELEASE);
    return armcpu_spi_mask(kGpuIrqSpi,false) ? -1702 : 0;
}
static int slBegin(ClockWindows &cw,SlResult &r) {
    r.step=1;
    if (!gpuSleepHealthy(r.epoch) || gpuProtocolFaults() || !hfiHealthy() ||
        slFaults(r) || !gSavedHfiCfg.gpu_count) return -10;
    // PL389 boot/A1 may have left GPU_SET asserted. Obtain a fresh, paired
    // handshake for each command 33, including consecutive awake cycles.
    auto &io=gGmuDevice.io;
    unsigned status=0;
    int rc=slOobClear();
    if (!rc) rc=slOobSet(cw.cc);
    if (rc) { slPoison(); return rc; }
    if (cpRead32(&io,TB_CP_RBBM_STATUS,&status) || status==UINT32_MAX) {
        slPoison(); return -11;
    }
    if (status & (1u<<31)) return -12; // leave the original awake hold intact
    __atomic_fetch_or(&gSlIrqs,kSlIrqClosed,__ATOMIC_ACQ_REL);
    if (armcpu_spi_mask(kGpuIrqSpi,true)) rc=-13;
    for (unsigned i=0;i<100 && __atomic_load_n(&gSlIrqs,__ATOMIC_ACQUIRE)!=kSlIrqClosed;++i)
        IODelay(10);
    if (!rc && (__atomic_load_n(&gSlIrqs,__ATOMIC_ACQUIRE)!=kSlIrqClosed ||
        cpWrite32(&io,TB_CP_RBBM_INT_0_MASK,0) ||
        cpWrite32(&io,TB_CP_RBBM_INT_CLEAR_CMD,UINT32_MAX) || io.barrier(io.cookie))) rc=-14;
    if (rc) {
        if (slIrqOpen()) slPoison();
        return rc;
    }
    rc=slOobClear();
    if (rc) { slPoison(); return rc; }
    rc=slGmuDown(cw.cc,r.g);
    r.step=r.g.step;
    if (rc) {
        // No speculative writes to a GMU that might already have powered down.
        if (r.g.committed || r.g.poison || slOobSet(cw.cc) || slIrqOpen()) slPoison();
        return rc;
    }
    r.gxOff=SlControl::gxDown(r.g.gx_cfg,r.g.sptprac,r.g.rscc_st0,r.g.rpmh_st);
    return 0;
}

static int slRebuild(ClockWindows &cw,SlResult &r,bool cxStarted,unsigned &level,uint32_t &prev) {
    r.step=10;
    const bool drill=!r.seq && r.test==4 && cxStarted && !r.rc && r.x.cx_off &&
        SlControl::get(gSlTicket)==SlControl::pack(0,4,SlControl::Running);
    int rc=slumberCxUp(cw,r.x,cxStarted,drill);
    if (rc) return rc;
    if (!r.x.warm) {
        const auto init=tb710fuScmCall(0x42002801ull,1u,(1u<<0)|(1u<<3));
        r.scm=static_cast<int32_t>(init.transport);
        // A750 CX_MISC_SW_FUSE_VALUE is word 0x400 in the CX_MISC aperture.
        if ((r.scm && r.scm!=-4) || slWindowRead(ShengGmuCxMisc,0x400u,r.fuse) || !r.fuse)
            return -1001;
        if (gScmApertureSupported && !gScmAperture && gSubmit.tableMode()==2u) {
            const auto ap=tb710fuScmCall(0x42000c1bull,4u,0xffff0000ull,UINT32_MAX,UINT32_MAX,UINT32_MAX);
            if (ap.transport) return -1002;
        }
    }
    rc=slGmuUp(cw.cc,!r.x.warm,r.g);
    r.step=r.g.step;
    if (rc) return rc;
    level=1;
    r.step=15;
    // initializeCp owns the single route replay and CGC setup, in boot order.
    if (initializeCp(true,r.completed,nullptr,true) || slumberCxBindTable()) return -1502;
    if (gLlccGfx.stage==4u) r.route=gLlccGfx.route[0];
    uint32_t secure[2]={},nop[2]={};
    if (AdrenoPM4Type7(0x66u,1u,secure)!=AdrenoPM4Success ||
        AdrenoPM4Type7(0x10u,1u,nop)!=AdrenoPM4Success ||
        gCpRing.submitUnfenced(secure,2u) || gCpRing.submit(nop,2u,&r.issued) ||
        !r.issued || r.issued==r.completed ||
        gCpRing.wait(r.issued,&kRingClock,20000u,&r.retired)!=NativeAdrenoRingFenceComplete ||
        r.retired!=r.issued || slFaults(r)) return -1503;
    r.fenceOk=1;
    r.step=16;
    uint32_t sel=0,en=0,actual=0;
    if (hfiCoreRead32(0x1f841u,sel) || sel==UINT32_MAX ||
        hfiCoreRead32(0x1f840u,en) || en==UINT32_MAX ||
        hfiCoreWrite32(0x23b0eu,0xff000000u) ||
        hfiCoreWrite32(0x1f841u,(sel&~0xffu)|0x20u) || hfiCoreWrite32(0x1f840u,en|1u) ||
        hfiCoreRead32(0x23b0eu,actual) || actual!=0xff000000u ||
        hfiCoreRead32(0x1f841u,actual) || (actual&0xffu)!=0x20u ||
        hfiCoreRead32(0x1f840u,actual) || actual==UINT32_MAX || !(actual&1u)) return -1601;
    if (gDcvsBcl==1u) {
        const uint32_t command[3]={11u,1u,1u};
        uint32_t hdr=0,err=0;
        if (hfiExchange(11u,command,3u,hdr,err,nullptr,50u)!=AdrenoHfiSuccess || err) return -1602;
        r.bcl=1;
    }
    if (hfiCoreRead32(kGpuBusyLo,r.busy) || r.busy==UINT32_MAX || !hfiHealthy() ||
        gpuProtocolFaults() || slFaults(r) || !gpuSleepHealthy(r.epoch)) return -1603;
    prev=r.busy;
    r.step=17;
    // Keep the transaction's OOB until the last GX access (IRQ mask).
    if (slumberCxFinish(r.x) || slIrqOpen() || slFaults(r)) return -1703;
    if (slOobClear() || slFaults(r)) return -1706;
    return 0;
}

static void slDwell(uint64_t running,SlResult &r) {
    using namespace SlControl;
    gSlResult.store(r);
    if (!r.seq) {
        if (get(gSlTicket)==running) IOSleep(dwell(r.test));
        return;
    }
    const auto parked=at(running,Parked);
    if (!move(gSlTicket,running,parked)) { r.rc=-18; return; }
    // Wake-up is edge-triggered. Check ownership after arming the wait.
    while (get(gSlTicket)==parked) {
        if (assert_wait_timeout(event_t(&gSlTicket),THREAD_UNINT,1000,NSEC_PER_MSEC)==THREAD_WAITING) {
            if (get(gSlTicket)!=parked) clear_wait(current_thread(),THREAD_AWAKENED);
            else (void)thread_block(THREAD_CONTINUE_NULL);
        }
    }
}

static void slCycle(uint64_t running, SlResult &r,unsigned &level,uint32_t &prev) {
    const auto start=mach_absolute_time();
    r.step=1;
    auto *cc=mapMmio(kGpuCcBase,kGpuCcBytes,true);
    auto *gcc=r.mode==2 ? mapMmio(kGccGpuBase,0x1000u,true) : nullptr;
    ClockWindows cw{cc ? cc->getVirtualAddress() : 0, gcc ? gcc->getVirtualAddress() : 0};
    if (!cw.cc || (r.mode==2 && !cw.gcc) || !slLock(running,r)) {
        r.rc=-1;
    } else {
        if (!r.seq) __atomic_store_n(&gSlPause,1u,__ATOMIC_RELEASE);
        if (SlControl::get(gSlTicket)!=running) r.rc=-18;
        else r.rc=slBegin(cw,r);
        if (!r.rc) {
            bool cxStarted=false;
            if (!r.gxOff) r.rc=-8010;
            else if (r.mode==2 && SlControl::get(gSlTicket)==running) {
                r.step=9;
                cxStarted=true;
                r.rc=slumberCxDown(cw,r.x);
            }
            r.downUs=slTime(start);
            if (!r.rc && r.seq && r.mode==2 && !r.x.cx_off) r.rc=-901;
            if (!r.rc) slDwell(running,r);
            const auto wake=mach_absolute_time();
            const unsigned stopped=r.step;
            r.recover=slRebuild(cw,r,cxStarted,level,prev);
            r.upUs=slTime(wake);
            if (r.recover || r.upUs>200000u) {
                r.rc=r.recover ? r.recover : -1704;
                slPoison();
            } else if (r.rc) r.step=stopped;
            else if (!SlControl::collapsed(r.mode,r.x.cx_off,r.x.tcm_ret_after,r.x.warm,
                                           r.x.smmu_restored,r.test==4,r.x.forced)) {
                r.step=9;
                r.rc=-902;
            } else r.step=0;
        }
        if (slFaults(r)) {
            if (!r.rc) r.rc=-1705;
            slPoison();
        }
        if (!__atomic_load_n(&gSlPoisoned,__ATOMIC_ACQUIRE))
            __atomic_store_n(&gGpuGate,0ull,__ATOMIC_RELEASE);
        __atomic_store_n(&gSlPause,0u,__ATOMIC_RELEASE);
        tb710fu_a750_publish_unlock();
        if (r.seq) r.dispatch=gSlGate.finish(r.restored || !__atomic_load_n(&gSlPoisoned,__ATOMIC_ACQUIRE) ?
                                             slGateTicks() : 0u);
    }
    OSSafeReleaseNULL(cc);
    OSSafeReleaseNULL(gcc);
    r.restored=!__atomic_load_n(&gSlPoisoned,__ATOMIC_ACQUIRE);
}

static bool slWorker(unsigned &level,uint32_t &prev) {
    using namespace SlControl;
    const auto t=get(gSlTicket);
    const auto running=at(t,Running);
    if (state(t)!=Pending || !move(gSlTicket,t,running)) return false;
    const unsigned test=seq(t)?0:mode(t);
    const auto wake=at(t,Waking);
    const auto epoch=__atomic_load_n(&gGpuSleepEpoch,__ATOMIC_ACQUIRE);
    unsigned good=0;
    for (unsigned i=0;i<passes(test);++i) {
        SlResult r{};
        r.test=test;
        r.seq=seq(t);
        r.epoch=epoch;
        r.mode=(test==3 || test==4) ? 2u : mode(t);
        r.runs=i+1;
        const auto hold=__atomic_load_n(&gGpuSleepAck,__ATOMIC_ACQUIRE);
        if (get(gSlTicket)!=running || !slLive() ||
            (r.seq ? hold!=epoch+kSleepReady : hold!=0) ||
            get(gGpuRelease)!=get(gGpuWakeDone)) {
            r.rc=-18;
            r.restored=slLive();
        } else {
            slCycle(running,r,level,prev);
        }
        if (!r.rc && ((!r.seq && get(gSlTicket)!=running) || (r.seq && get(gSlTimeout)==wake))) r.rc=-19;
        if (!r.rc && r.restored && r.fenceOk && !r.step) ++good;
        r.pass=good;
        r.fail=r.runs-good;
        gSlResult.store(r);
        if (r.seq) {
            gSlDomains.store({r.epoch,r.seq,r.gxOff,r.x.cx_off,0});
            if (!r.fail) __atomic_store_n(&gSlPassed,wake,__ATOMIC_RELEASE);
        }
        if (r.seq && r.restored && get(gSlTimeout)!=wake)
            __atomic_store_n(&gSlLastRestored,wake,__ATOMIC_RELEASE);
        if (r.fail) break;
        if (i+1<passes(test)) IOSleep(200);
    }
    if (test) {
        // Retesting A2 invalidates old A3/stress evidence. A failed stress
        // run cannot leave a previous 10/10 qualification armed.
        // The optional drill never awards a new PM credit.
        const unsigned credit=test==4 ? (good==1 ? required(test) : 0u) :
            required(test) | (good==passes(test) ? (1u<<(test-1)) : 0u);
        __atomic_store_n(&gSlCredits,slLive()?credit:0u,__ATOMIC_RELEASE);
    }
    __atomic_store_n(&gSlTicket,0ull,__ATOMIC_RELEASE);
    return true;
}
