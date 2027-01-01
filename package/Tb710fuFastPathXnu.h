// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
// Included from Tb710fuSleepLpm.cpp in the LPM owner's namespace.
#include "Tb710fuFastPath.h"

extern "C" void tb710fu_a750_sleep_bind(unsigned seq);
extern "C" size_t tb710fu_a750_sleep_status(char *out, size_t cap);

namespace FastPath {
struct Snapshot {
    unsigned seq;
    uint32_t mc,sh;
    TbFast::Frame frames[4];
};
Snapshot last{};

void begin(unsigned seq) {
    last={};
    last.seq=seq;
}

// PM owner is exclusive throughout. The sysctl copies only saved words,
// never accessing a powered-down controller. Capture at most once per step.
void sampleAt(unsigned which) {
    if (which>=4 || !last.seq || last.seq!=gCycle.seq ||
        !gCycle.tier || gCycle.depth!=3 || last.frames[which].result) return;
    if (which && !last.frames[0].result) return;
    auto &f=last.frames[which];
    if (!gRpmhReady || !gRscVa) {
        f.result=TbFast::NoMap;
        return;
    }
    if (!which) {
        last.mc=tb710fu_rpmh_fast_addr(0u);
        last.sh=tb710fu_rpmh_fast_addr(1u);
    }
    f=TbFast::capture([](unsigned off) { return rd32(gRscVa,off); },last.mc,last.sh);
}

static int readFast(struct sysctl_oid *, void *, int, struct sysctl_req *req) {
    if (req->newptr) return EPERM;
    Snapshot snap;
    {
        ControlLock guard;
        if (!guard.lock) return ENODEV;
        LpmExclusive view;
        if (!view.owns) return EBUSY;
        snap=last;
    }
    char buf[1280];
    const int head=snprintf(buf,sizeof(buf),"v=1 seq=%u epoch=%llu mc4=%x sh5=%x",
        snap.seq,(unsigned long long)Journal::bootEpoch(),snap.mc,snap.sh);
    if (head<=0 || size_t(head)>=sizeof(buf)) return EOVERFLOW;
    size_t used=size_t(head);
    for (unsigned i=0;i<4;++i) {
        const auto &f=snap.frames[i];
        const auto &w=f.w;
        const int n=snprintf(buf+used,sizeof(buf)-used,
            " f%u=%u,%u,%x,%x,%x,%x,%x,%x,%x,%x,%x,%x,%x,%x,%x,%x",
            i,f.result,f.hit,w.driver,w.cfg,w.hi,w.lo,w.status,w.mask,w.wait,w.control,
            w.msg[0],w.addr[0],w.data[0],w.msg[1],w.addr[1],w.data[1]);
        if (n<=0 || size_t(n)>=sizeof(buf)-used) return EOVERFLOW;
        used+=size_t(n);
    }
    return SYSCTL_OUT(req,buf,used+1u);
}

static int readGpu(struct sysctl_oid *, void *, int, struct sysctl_req *req) {
    if (req->newptr) return EPERM;
    char buf[1024]{};
    const size_t n=tb710fu_a750_sleep_status(buf,sizeof(buf));
    if (!n) return EBUSY;
    if (n>=sizeof(buf)) return EOVERFLOW;
    buf[n]=0;
    return SYSCTL_OUT(req,buf,n+1);
}
}
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_rpmh_fast,
    CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED,
    nullptr, 0, FastPath::readFast, "A", "DRV2 fast path observations, no execution or ownership inference");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_gpu_sleep_status,
    CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED,
    nullptr, 0, FastPath::readGpu, "A", "A750 sleep epoch and quiescence observations");
