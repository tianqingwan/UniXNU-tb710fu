// SPDX-License-Identifier: BSD-2-Clause-Patent
// The request word is consumed by dcvsWorker. Neither a sysctl read nor
// the interrupt-masked admission path may attempt to sample powered-off IO.
extern "C" int tb710fu_a750_slumber_busy(void) {
    return SlControl::get(gSlTicket)!=0 || SlControl::get(gGpuGate)==kSlToken;
}
extern "C" void tb710fu_a750_dispatch_closed(void) {
    gSlGate.closed(SlControl::get(gGpuSleepEpoch),slGateTicks());
}
extern "C" void tb710fu_a750_dispatch_accepted(void) {
    if (SlControl::get(gGpuSleepAck)) gSlGate.accepted(SlControl::get(gGpuSleepEpoch),slGateTicks());
}
extern "C" void tb710fu_a750_dispatch_busy(bool server,bool mailbox,bool submit) {
    if (SlControl::seq(SlControl::get(gSlTicket))) gSlGate.busy(server,mailbox,submit,slGateTicks());
}
extern "C" int tb710fu_a750_slumber_poisoned(void) {
    return __atomic_load_n(&gSlPoisoned,__ATOMIC_ACQUIRE)!=0;
}
extern "C" int tb710fu_a750_slumber_test(unsigned test) {
    using namespace SlControl;
    const auto old=get(gSlTicket);
    if (!test) return !old || (!seq(old) && state(old)==Pending && move(gSlTicket,old,0));
    if (old || !qualified(__atomic_load_n(&gSlCredits,__ATOMIC_ACQUIRE),test) ||
        !slLive() || !gGraphicsLive || get(gGpuSleepAck) ||
        get(gGpuRelease)!=get(gGpuWakeDone) || get(gGpuGate)==kSlToken ||
        !move(gSlTicket,0,pack(0,test,Pending))) return 0;
    slSignal();
    return 1;
}
extern "C" int tb710fu_a750_slumber_qualified(unsigned mode) {
    return mode>=1 && mode<=2 && slLive() && !SlControl::get(gSlTicket) &&
        __atomic_load_n(&gSlCredits,__ATOMIC_ACQUIRE)==7u;
}
extern "C" int tb710fu_a750_slumber_ready(unsigned sequence,unsigned mode) {
    return sequence && mode>=1 && mode<=2 &&
        SlControl::get(gSlTicket)==SlControl::pack(sequence,mode,SlControl::Parked) && slMaskedReady();
}
extern "C" int tb710fu_a750_slumber_prepare(unsigned sequence,unsigned mode) {
    using namespace SlControl;
    TbGpu::Bind b{};
    if (!sequence || !tb710fu_a750_slumber_qualified(mode) ||
        !gGpuBind.read(b) || b.sequence!=sequence || !b.epoch ||
        !gpuSleepHealthy(b.epoch) || get(gGpuSleepAck)!=b.epoch+kSleepReady ||
        get(gGpuRelease)!=get(gGpuWakeDone) || gGpuOobOps.drop) return -1;
    const auto t=pack(sequence,mode,Pending);
    __atomic_store_n(&gSlLastRestored,0ull,__ATOMIC_RELEASE);
    __atomic_store_n(&gSlPassed,0ull,__ATOMIC_RELEASE);
    if (!move(gSlTicket,0,t)) return -1;
    slSignal();
    const auto start=mach_absolute_time();
    while (slTime(start)<350000u) {
        const auto current=get(gSlTicket);
        if (current==at(t,Parked)) return tb710fu_a750_slumber_ready(sequence,mode);
        if (current!=t && current!=at(t,Running)) return 0;
        IOSleep(1);
    }
    slPmResume(t);
    return 0;
}
extern "C" int tb710fu_a750_slumber_restored(unsigned sequence,unsigned mode) {
    const auto wake=SlControl::pack(sequence,mode,SlControl::Waking);
    if (!sequence || mode<1 || mode>2 || tb710fu_a750_slumber_poisoned() ||
        SlControl::get(gSlTicket) || SlControl::get(gSlTimeout)==wake ||
        SlControl::get(gSlLastRestored)!=wake) return 0;
    return SlControl::get(gSlPassed)==wake ? 1 : 2;
}
extern "C" int tb710fu_a750_slumber_status(char *dst,unsigned n) {
    SlResult r{};
    if (!dst || !n || !gSlResult.read(r)) return 0;
    const auto pending=SlControl::get(gSlTicket);
    const auto &g=r.g;
    const auto &x=r.x;
    const auto &d=r.dispatch;
    const int len=snprintf(dst,n,
        "v=1 runs=%u pass=%u fail=%u mode=%u test=%u seq=%u epoch=%llu state=%u requested=%u"
        " credits=%u last_step=%u last_rc=%d poison=%d restored=%u recover_rc=%d"
        " gx_off=%u sptprac=0x%08x gx_cfg=0x%08x rpmh_st=0x%08x rscc_st0=0x%08x"
        " cx_off=%u cx_hw=0x%08x cx_gdscr=0x%08x tcm_ret_after=%u warm=%u smmu_restored=%u"
        " cb1=0x%08x cb0=0x%08x scm_rc=%d fuse=0x%08x down_us=%u up_us=%u"
        " fence_ok=%u faults=%u/%u/%u fence=%u/%u/%u jobs=%u bcl=%u busy=%u route=0x%08x"
        " gmu_step=%u cx_step=%u hfi=%u hdr=0x%08x err=%u tcs=%u rscc_ack=0x%08x"
        " hfi_phase=%u hfi_ack=0x%08x hfi_before=%u start_hdr=0x%08x start_err=%u busy1=0x%08x busy2=0x%08x"
        " submit_at=%llu gate_at=%llu reopen_at=%llu busy_at=%llu ws_busy_at=%llu"
        " gate_busy=%u ws_busy=%u ws_mb=%u ws_submit=%u gate_tries=%u gate_lost=%u"
        " ack1=0x%08x ack2=0x%08x ack0=0x%08x clk_sub=%u clk_val=0x%08x",
        r.runs,r.pass,r.fail,r.mode,r.test,r.seq,(unsigned long long)r.epoch,SlControl::state(pending),
        SlControl::mode(pending),__atomic_load_n(&gSlCredits,__ATOMIC_ACQUIRE),r.step,r.rc,
        tb710fu_a750_slumber_poisoned(),r.restored,r.recover,r.gxOff,g.sptprac,g.gx_cfg,g.rpmh_st,g.rscc_st0,
        x.cx_off,x.cx_hw,x.cx_gdscr,x.tcm_ret_after,x.warm,x.smmu_restored,x.sctlr1,x.sctlr0,r.scm,r.fuse,
        r.downUs,r.upUs,r.fenceOk,r.faults[0],r.faults[1],r.faults[2],r.completed,r.issued,r.retired,
        r.jobs,r.bcl,r.busy,r.route,g.step,x.stage,g.hfi,g.hdr,g.err,g.tcs,g.wake_ack,g.phase,g.ackMask,
        g.hfi_before,g.start_hdr,g.start_err,g.busy,g.busy2,
        (unsigned long long)d.accepted,(unsigned long long)d.close,(unsigned long long)d.open,
        (unsigned long long)d.first,(unsigned long long)d.wsFirst,d.count,d.ws,d.mailbox,d.wsSubmit,
        d.attempts,d.lost,g.ack1,g.ack2,g.ack0,x.clk_sub,x.clk_val);
    return len>0 && unsigned(len)<n ? len : 0;
}
