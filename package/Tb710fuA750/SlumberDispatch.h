// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
// Included in the board compile view of NativeAdrenoPublish. Take the
// reservation before g.lock, including mailbox ownership lookup. A submit
// sleeping behind the global VM lock could otherwise never see the timeout.
namespace SlDispatch {
constexpr uint32_t awake=1u<<31, systemHold=1u<<30;
static uint32_t state=0;
inline bool close(bool testing) {
    uint32_t free=0;
    return __atomic_compare_exchange_n(&state,&free,testing?awake:systemHold,false,
                                       __ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE);
}
inline void open() { __atomic_store_n(&state,0u,__ATOMIC_RELEASE); }
struct Guard {
    bool entered=false;
    Guard() {
        uint32_t seen=__atomic_load_n(&state,__ATOMIC_ACQUIRE);
        uint64_t began=0;
        for (unsigned waited=0;;) {
            if (seen&systemHold) return;
            if (seen&awake) {
                if (!waited) began=mach_absolute_time();
                uint64_t ns=0;
                absolutetime_to_nanoseconds(mach_absolute_time()-began,&ns);
                if (ns>=1500000000ull || waited++>=1500u) return;
                IOSleep(1);
                seen=__atomic_load_n(&state,__ATOMIC_ACQUIRE);
            } else if (__atomic_compare_exchange_n(&state,&seen,seen+1u,false,
                                                  __ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE)) {
                entered=true;
                return;
            }
        }
    }
    ~Guard() { if (entered) __atomic_fetch_sub(&state,1u,__ATOMIC_RELEASE); }
    Guard(const Guard &)=delete;
    Guard &operator=(const Guard &)=delete;
};
}
