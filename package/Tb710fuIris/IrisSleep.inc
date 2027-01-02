// SPDX-License-Identifier: BSD-2-Clause-Patent
// Camera reserved first, then this driver. Only WillSleep may acquire.
// The PM owner releases in reverse order after proven WAKE or repair.
namespace IrisSleep {
enum Evidence : unsigned {
    Held=1, Mxc=2, CdspSleeping=4, CdspUnreported=8,
    Unavailable=16, Media=32, Sessions=64, Dma=128, Pending=256,
    Core=512, Domain=1024, Fault=2048, Interrupt=4096, Cdsp=8192,
    Camera=16384, Timeout=32768
};
static bool quietIrq() {
    return !__atomic_load_n(&v.irqPending,__ATOMIC_ACQUIRE) &&
           __atomic_load_n(&tb710fu_video_stats[3],__ATOMIC_ACQUIRE)==
           __atomic_load_n(&tb710fu_video_stats[4],__ATOMIC_ACQUIRE);
}
// The TB710FU kernel does not start a CDSP. The sensors arena occupies
// the unused carveout. Distinguish a missing item on this board from a
// measured sleep, and reject a positive active, torn or unreadable row.
static unsigned cdsp() {
    if (!tb710fu_adsp_smem_peek) return Cdsp;
    uint32_t a[8]={},b[8]={};
    const int n=tb710fu_adsp_smem_peek(5,607,a,8);
    const int m=tb710fu_adsp_smem_peek(5,607,b,8);
    if (n==-3 && m==-3) return CdspUnreported;
    if (n!=8 || m!=8 || memcmp(a,b,sizeof(a)) || a[0]==UINT32_MAX || a[1]==UINT32_MAX)
        return Cdsp;
    const uint64_t in=(uint64_t(a[3])<<32)|a[2], out=(uint64_t(a[5])<<32)|a[4];
    if (!a[1] && !in && !out && !a[6] && !a[7]) return CdspUnreported;
    return in>out && in!=UINT64_MAX ? CdspSleeping : Cdsp;
}
static unsigned blockers(bool mxc) {
    unsigned mask=0;
    if (!tb710fu_iris_media_idle_locked()) mask|=Media;
    for (auto *session : v.core.sessions) if (session) mask|=Sessions;
    // The persistent UC queue region is mapped for the entire boot.
    if (!v.uc.bytes || tb710fu_video_stats[17] || v.mmu.iova.allocated!=v.uc.bytes) mask|=Dma;
    if (v.recoveryAt || v.suspendAt || v.core.usage) mask|=Pending;
    if (v.core.state!=QcomIrisCoreInit || v.core.powered || !v.core.suspended || !v.voted) mask|=Core;
    if (v.cc.hardware_on || v.cc.controller_on ||
        (mxc && (!v.cc.hardware_off_done || !v.cc.controller_off_done))) mask|=Domain;
    if (v.core.last_error || v.cc.failed_step || __atomic_load_n(&tb710fu_video_smmu_fault,__ATOMIC_ACQUIRE))
        mask|=Fault;
    if (!quietIrq()) mask|=Interrupt;
    return mask;
}
}

extern "C" unsigned tb710fu_lpm_iris_status(void) {
    return __atomic_load_n(&irisEvidence,__ATOMIC_ACQUIRE);
}

extern "C" int tb710fu_lpm_iris_hold(unsigned withMxc) {
    using namespace IrisSleep;
    if (irisHeld()) return 0;
    unsigned mask=Unavailable;
    if (__atomic_load_n(&startPhase,__ATOMIC_ACQUIRE)==2 &&
        __atomic_load_n(&v.ready,__ATOMIC_ACQUIRE) && v.lock) {
        // Let an in-progress runtime autosuspend finish. Never hold the
        // core lock while waiting for the IRQ or work thread to drain.
        mask=Timeout;
        for (unsigned waited=0; waited<=150; ++waited) {
            if (waited) IOSleep(1);
            if (!IOLockTryLock(v.lock)) continue;
            if (irisHeld()) { IOLockUnlock(v.lock); return 0; }
            mask=blockers(withMxc!=0);
            if (!mask) {
                unsigned flags=Held;
                if (withMxc) {
                    const unsigned state=cdsp();
                    if (state==Cdsp) mask=Cdsp;
                    else if (!tb710fu_lpm_mm_mxc_prepare || !tb710fu_lpm_mm_mxc_prepare()) mask=Camera;
                    else {
                        flags|=Mxc|state;
                        // Rebuild VIDEOCC from its existing cold recipe on next use.
                        // No speculative reads into an unpowered video island.
                        v.cc.configured=false;
                    }
                }
                if (!mask) {
                    __atomic_store_n(&irisEvidence,flags,__ATOMIC_RELEASE);
                    __atomic_store_n(&irisFrozen,flags,__ATOMIC_RELEASE);
                    IOLockUnlock(v.lock);
                    return 1;
                }
            }
            IOLockUnlock(v.lock);
            if (mask&(IrisSleep::Media|Sessions|Fault|Cdsp|Camera)) break;
        }
    }
    __atomic_store_n(&irisEvidence,mask,__ATOMIC_RELEASE);
    return 0;
}

extern "C" int tb710fu_lpm_iris_idle(void) {
    using namespace IrisSleep;
    const auto flags=__atomic_load_n(&irisFrozen,__ATOMIC_ACQUIRE);
    if (!(flags&Held)) return 0;
    unsigned mask=0;
    if (!quietIrq()) mask|=Interrupt;
    if (__atomic_load_n(&tb710fu_video_smmu_fault,__ATOMIC_ACQUIRE)) mask|=Fault;
    if ((flags&Mxc) && cdsp()!=(flags&(CdspSleeping|CdspUnreported))) mask|=Cdsp;
    if (mask) __atomic_fetch_or(&irisEvidence,mask,__ATOMIC_RELEASE);
    return !mask && __atomic_load_n(&irisFrozen,__ATOMIC_ACQUIRE)==flags;
}

extern "C" void tb710fu_lpm_iris_release(void) {
    if (!irisHeld()) return;
    IOLockLock(v.lock);
    __atomic_store_n(&irisFrozen,0u,__ATOMIC_RELEASE);
    IOLockWakeup(v.lock,&irisFrozen,false);
    IOLockUnlock(v.lock);
}
