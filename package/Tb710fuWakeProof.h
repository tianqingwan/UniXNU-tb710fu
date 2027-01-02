// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include <stdint.h>

// TB710FU APPS DRV2. Called only by the masked boot core after the CPU/DDR
// worker parked and all secondaries stopped. Never take a blocking TCS lock
// here. TCS2 is shared in normal operation. Refuse any live owner or IRQ.
namespace TbRscWake {
constexpr unsigned Done=1u<<16, Issued=1u<<8, WriteReply=0x10108u, WriteNoReply=0x10008u;
constexpr unsigned Active=1u<<16, Trigger=1u<<24, Bit=1u<<2;
struct Proof {
    unsigned mask, baseline, issued, completed, fresh, preflight, repair, restored;
    unsigned sample, irq, slot, raw, attempts, cleanup, returns, repairs, stalled;
    int rc;
};
inline unsigned mask(unsigned n) { return n && n<=16 ? (1u<<n)-1u : 0; }
// Linux bcm-voter.c: only COMMIT BCMs (and ARCs) request completion/wait.
// Waiting on a non-commit BCM before its COMMIT partner can stall the TCS.
inline bool waits(uint32_t addr,uint32_t data) {
    return (addr>>16)!=5u || (data&(1u<<30))!=0u;
}
template<class Table>
inline unsigned waitMask(const Table &t,unsigned first,unsigned n) {
    unsigned w=0;
    for (unsigned i=0;i<n && first+i<t.count;++i)
        if (waits(t.v[first+i].addr,t.v[first+i].wakeVal)) w|=1u<<i;
    return w;
}

// Table order is WAKE order: ARC first, then VCD groups. Down is BCM
// first, then reverse dependency order for the rails. Never reverse a VCD.
inline unsigned sleepIndex(unsigned i,unsigned n,unsigned arcs) {
    return i<arcs ? n-1u-i : i-arcs;
}
template<class Io,class Layout>
void sample(Io &io,const Layout &l,Proof &p,unsigned count,bool before) {
    const unsigned set=5*l.tcs_stride;
    p.mask=mask(count);
    if (before) { p.baseline=0; ++p.sample; }
    p.issued=p.completed=p.fresh=0;
    for (unsigned i=0;i<count && i<16;++i) {
        const unsigned st=io.get(set+i*l.cmd_stride+l.cmd_data+4);
        // Hardware latches Done across sleeps; record baseline for diagnostics.
        if (before) {
            if (st&Done) p.baseline|=1u<<i;
        } else if (st!=UINT32_MAX) {
            if (st&Issued) p.issued|=1u<<i;
            if (st&Done) p.completed|=1u<<i;
        }
    }
    if (!before) p.fresh=(p.issued&p.completed)&~p.baseline;
}
template<class Io,class Layout,class Table>
bool automatic(Io &io,const Layout &l,Proof &p,const Table &t,unsigned calls) {
    sample(io,l,p,t.count,false);
    const unsigned set=5*l.tcs_stride;
    // Linux rpmh-rsc.c & OnePlus v0.8.0: SLEEP/WAKE TCSes leave WAIT_FOR_CMPL=0
    // and set RESP_REQ on every WAKE command. CMD_STATUS.Done is not guaranteed
    // when WAIT_FOR_CMPL=0; require idle TCS, full enable, full ISSUED, and payload match.
    if (!calls || p.sample!=calls || !p.mask ||
        (p.issued&p.mask)!=p.mask ||
        io.get(set+l.status)!=1 || io.get(set+l.wait_for_cmpl)!=0u ||
        io.get(set+l.cmd_enable)!=p.mask) return false;
    for (unsigned i=0;i<t.count;++i) {
        const auto at=set+i*l.cmd_stride;
        if (io.get(at+l.cmd_msgid)!=WriteReply || io.get(at+l.cmd_addr)!=t.v[i].addr ||
            io.get(at+l.cmd_data)!=t.v[i].wakeVal) return false;
    }
    p.restored=1;
    return true;
}

// WAIT is a request, not a completion receipt. An in-flight sleep/wake
// set may still be changing the same resources as an ACTIVE repair.
template<class Io,class Layout>
bool idle(Io &io,const Layout &l,Proof &p) {
    for (unsigned k=0;k<2000;++k) {
        unsigned mask=0;
        for (unsigned t=3;t<=6;++t)
            if (io.get(l.tcs_stride*t+l.status)!=1) mask|=1u<<t;
        if (!mask) return true;
        p.stalled|=mask;
        io.delay();
    }
    return false;
}

// One complete group of ARC or BCM requests. All writes are read back
// before trigger. Observe a NEW aggregate IRQ, an idle TCS, and every
// command ISSUED+COMPLETED. Never clear an IRQ belonging to another set.
template<class Io,class Layout,class Table>
int issue(Io &io,const Layout &l,const Table &t,unsigned first,unsigned n,Proof &p) {
    const unsigned at=2*l.tcs_stride, bits=mask(n);
    if (!bits || t.invalid || first>=t.count || n>t.count-first || l.cmd_stride!=24) return -1;
    const unsigned irqEnable=io.get(0), wait=io.get(at+l.wait_for_cmpl);
    if ((irqEnable&Bit) || (wait>>16) || io.get(at+l.cmd_enable) || io.get(at+l.control) ||
        io.get(at+l.status)!=1 || (io.get(l.irq_status)&Bit)) return -2;
    ++p.attempts;
    io.put(0,irqEnable|Bit);
    io.put(at+l.control,0);
    int rc=0;
    if (io.get(0)!=(irqEnable|Bit) || io.get(at+l.control)!=0) rc=-3;
    for (unsigned i=0;!rc && i<n;++i) {
        const auto &v=t.v[first+i];
        const auto cmd=at+i*l.cmd_stride;
        io.put(cmd+l.cmd_msgid,WriteReply);
        io.put(cmd+l.cmd_addr,v.addr);
        io.put(cmd+l.cmd_data,v.wakeVal);
        if (io.get(cmd+l.cmd_msgid)!=WriteReply || io.get(cmd+l.cmd_addr)!=v.addr ||
            io.get(cmd+l.cmd_data)!=v.wakeVal) rc=-4;
    }
    if (!rc) {
        // Never set CMD_WAIT_FOR_CMPL on RSC v3 (Linux rpmh-rsc.c / OnePlus v0.8.0).
        io.put(at+l.wait_for_cmpl,0u);
        io.put(at+l.cmd_enable,bits);
        io.put(at+l.control,Active);
        if (io.get(at+l.wait_for_cmpl)!=0u || io.get(at+l.cmd_enable)!=bits ||
            (io.get(l.irq_status)&Bit) || io.get(at+l.status)!=1) rc=-5;
    }
    if (!rc) {
        io.put(at+l.control,Active|Trigger);
        rc=-6;
        for (unsigned i=0;i<2000;++i) {
            p.irq=io.get(l.irq_status);
            if (p.irq!=UINT32_MAX && (p.irq&Bit) && io.get(at+l.status)==1) {
                rc=0;
                for (unsigned j=0;j<n;++j) {
                    p.slot=first+j;
                    p.raw=io.get(at+j*l.cmd_stride+l.cmd_data+4);
                    if (p.raw==UINT32_MAX || (p.raw&Issued)!=Issued) {
                        rc=-7; break;
                    }
                }
                break;
            }
            io.delay();
        }
        io.put(at+l.control,Active);
    }
    io.put(at+l.control,0);
    io.put(at+l.cmd_enable,0);
    io.put(at+l.wait_for_cmpl,wait);
    io.put(l.irq_clear,Bit);
    io.put(0,irqEnable);
    if (io.get(0)!=irqEnable || io.get(at+l.cmd_enable) || io.get(at+l.control) ||
        io.get(at+l.wait_for_cmpl)!=wait || io.get(at+l.status)!=1 ||
        (io.get(l.irq_status)&Bit)) { p.cleanup=1; return -8; }
    return rc;
}

template<class Io,class Layout,class Table>
int replay(Io &io,const Layout &l,const Table &t,unsigned &verified,Proof &p) {
    if (!mask(t.count) || t.invalid) return -1;
    verified=0;
    if ((t.v[0].addr>>16)==3u) {
        // ARC-first layout (confirmPlan): ARCs [0..arc), BCMs [arc..count)
        unsigned arc=0;
        while (arc<t.count && (t.v[arc].addr>>16)==3u) ++arc;
        if (!arc || arc==t.count) return -1;
        for (unsigned j=arc;j<t.count;++j) if ((t.v[j].addr>>16)!=5u) return -1;
        int rc=issue(io,l,t,0,arc,p);
        if (!rc) {
            verified=mask(arc);
            rc=issue(io,l,t,arc,t.count-arc,p);
            if (!rc) verified=mask(t.count);
        }
        return rc;
    }
    // BCM-first layout (extend): BCMs [0..bcm), ARCs [bcm..count). Issue ARCs first, then BCMs.
    unsigned bcm=0;
    while (bcm<t.count && (t.v[bcm].addr>>16)==5u) ++bcm;
    if (!bcm || bcm==t.count) return -1;
    for (unsigned j=bcm;j<t.count;++j) if ((t.v[j].addr>>16)!=3u) return -1;
    int rc=issue(io,l,t,bcm,t.count-bcm,p);
    if (!rc) {
        verified=mask(t.count-bcm)<<bcm;
        rc=issue(io,l,t,0,bcm,p);
        if (!rc) verified=mask(t.count);
    }
    return rc;
}
}
