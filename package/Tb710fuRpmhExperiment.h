// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include "Tb710fuRpmhLedger.h"
#include "Tb710fuLpmExperiment.h"

namespace TbExp {
using namespace TbRpmh;
// Owned by the RPMh guard. Never walk unbounded command DB data in the
// masked path. Refuse incomplete history, changes since WillSleep, and
// any request not explicitly accounted for by the board policy.
inline bool valid(const Ledger &l,unsigned seq) {
    return l.seq==seq && l.prepared && !l.complete && !l.overflow && !l.overlap &&
           !l.orphan && !l.phaseMiss && l.rows<=MaxRows && l.preRows<=l.rows;
}
inline bool named(const Catalog &db,unsigned k,uint32_t addr) {
    const auto &t=db.target[k];
    return t.state==Unique && t.hits==1 && t.aliases==1 && t.index && t.index<=db.count &&
           db.resources[t.index-1].addr==addr;
}
inline bool baseSnapshot(const Catalog &db,const Ledger &main,const Ledger &extended,
                         unsigned seq,unsigned level,Votes &out) {
    if (!seq || !level || level>3 || !valid(main,seq) || !valid(extended,seq) ||
        main.preSerial!=extended.preSerial || main.serial!=extended.serial ||
        db.count>MaxCatalog || db.bounds || db.overflow || !named(db,4,Xo) ||
        !named(db,7,0x50000) || !named(db,8,0x50004) || !named(db,9,0x50068) ||
        (level>=2 && (!named(db,12,Mm) || db.resources[db.target[12].index-1].vcd!=4)) ||
        (level==3 && (!named(db,2,Cx) || !named(db,3,Mx)))) return false;
    out={};
    unsigned gpuTicket=0, otherMx=0;
    for (unsigned side=0;side<2;++side) {
        const auto &l=side ? extended : main;
        for (unsigned i=0;i<l.rows;++i) {
            const auto &r=l.live[i];
            const unsigned a=r.addr;
            if (a!=Xo && !(level>=2 && a==Mm) && !(level==3 && (a==Cx || a==Mx))) continue;
            if (i>=l.preRows || !r.ticket || r.suspect || r.ticket>l.preSerial ||
                r.ticket!=l.pre[i].ticket || r.addr!=l.pre[i].addr || r.value!=l.pre[i].value ||
                r.source!=l.pre[i].source || r.receipt!=l.pre[i].receipt) return false;
            if (a==Xo) {
                // The USB boot issuer uses delay, not an IRQ. This is only
                // a known restore request; it does not prove an active vote.
                if (out.xo || r.source!=TbRpmhUsb || r.value!=3 ||
                    (r.receipt!=TbRpmhDelay && r.receipt!=TbRpmhIrqIdle)) return false;
                out.xo=r.value;
                continue;
            }
            if (r.ticket!=r.checkedTicket || r.value!=r.checkedValue) return false;
            if (a==Mm) {
                if (out.mm || r.source!=TbRpmhCamera || r.receipt!=TbRpmhIrqIdle ||
                    (r.value&0xe0000000u)!=0x60000000u || !(r.value&0x1fffffffu)) return false;
                out.mm=r.value;
            } else if (r.source==TbRpmhGpu) {
                if (r.receipt!=TbRpmhIrqCmd || !r.value || r.value>15 ||
                    (gpuTicket && gpuTicket!=r.ticket)) return false;
                gpuTicket=r.ticket;
                (a==Cx ? out.cx : out.mx)=r.value;
            } else if (a==Mx && r.source==TbRpmhCamera && r.receipt==TbRpmhIrqIdle) {
                otherMx=r.value; // camera is held idle, restore at least its demand
            } else return false;
        }
    }
    return out.xo && (level<2 || out.mm) && (level<3 || (out.cx && out.mx && out.mx>=otherMx));
}

// The controller calls again just before entry. Never substitute a newer or
// incomplete cell even when the requested numeric value happened to match.
inline bool stable(const Ledger &l,unsigned i) {
    if (i>=l.preRows) return false;
    const Cell &a=l.pre[i], &b=l.live[i];
    return a.ticket && a.ticket<=l.preSerial && !a.suspect && !b.suspect &&
           a.ticket==b.ticket && a.addr==b.addr && a.value==b.value &&
           a.source==b.source && a.receipt==b.receipt && a.issued==b.issued &&
           a.checkedTicket==b.checkedTicket && a.checkedValue==b.checkedValue;
}
inline bool checked(const Cell &c,unsigned kind) {
    return c.receipt==kind && c.ticket==c.checkedTicket && c.value==c.checkedValue;
}
inline bool usbRequest(const Cell &c) {
    return c.source==TbRpmhUsb && (c.receipt==TbRpmhDelay || checked(c,TbRpmhIrqIdle));
}

// Disabled ACTIVE slots are hints, not proof. Use only an unambiguous word
// observed before any transfer. Grade 5 must reissue these candidates and
// the newer USB requests with a fresh ACTIVE response before installing TCS.
inline bool bootBuses(const First *f,Votes &v) {
    if (!f || f->drv!=0x30200 || f->unstable || f->bad || f->writesBefore ||
        f->writesAfter || !f->count || f->count>MaxSlots) return false;
    for (unsigned i=0;i<f->count;++i) {
        const auto &s=f->slots[i];
        auto *word=s.addr==Bus[5] ? &v.sh1 : s.addr==Bus[6] ? &v.sn0 :
                   s.addr==Bus[9] ? &v.qup1 : nullptr;
        if (!word) continue;
        if (*word || !s.value || s.set>=3 || s.index>=16 || f->status[s.set]!=1 ||
            ((f->enable[s.set]>>s.index)&1u)!=s.enabled) return false;
        *word=s.value;
    }
    return v.sh1 && v.sn0 && v.qup1;
}

inline bool snapshot(const Catalog &db,const Ledger &main,const Ledger &extended,
                     unsigned seq,unsigned level,Votes &v,const First *boot=nullptr) {
    if (level<=3) return baseSnapshot(db,main,extended,seq,level,v);
    if (level>6 || !baseSnapshot(db,main,extended,seq,3,v) ||
        (level!=6 && !named(db,5,Mxc)) || (level==5 && !bootBuses(boot,v))) return false;
    constexpr unsigned targets[]={7,8,9,12,13,16,17,11,10,18};
    static_assert(sizeof(targets)/sizeof(*targets)==BusCount,"BCM target map");
    const unsigned count=level==5 ? BusCount : 5u;
    for (unsigned i=0;i<count;++i) {
        const unsigned k=targets[i];
        if (!named(db,k,Bus[i])) return false;
        const auto &r=db.resources[db.target[k].index-1];
        if (r.vcd>=255 || !r.unit || (!r.width && !Watch[k].mask)) return false;
        v.vcd[i]=uint8_t(r.vcd);
    }
    if (v.vcd[4]!=4) return false;

    const Cell *last[3]={}, *park[3]={}, *media[2]={}, *corner[2]={};
    unsigned usbDdr=0;
    for (unsigned side=0;side<2;++side) {
        const Ledger &l=side ? extended : main;
        for (unsigned i=0;i<l.rows;++i) {
            const Cell &r=l.live[i];
            const auto a=r.addr;
            if (a==Mm1 || (level!=6 && a==Mxc)) {
                const bool iris=r.source==TbRpmhIris;
                auto &slot=(a==Mm1 ? media : corner)[iris ? 1 : 0];
                if (!side || !stable(l,i) || slot || (!iris && r.source!=TbRpmhCamera) ||
                    !checked(r,iris ? TbRpmhIrqIdleCmd : TbRpmhIrqIdle)) return false;
                if (a==Mm1 && ((r.value&0xe0000000u)!=(Commit|Valid) || !(r.value&(Valid-1u)))) return false;
                slot=&r;
                continue;
            }
            if (a==Xo || a==Mm || a==Cx || a==Mx) {
                if (!stable(l,i)) return false; // baseSnapshot checked owners
                continue;
            }
            unsigned k=0;
            while (k<count && a!=Bus[k]) ++k;
            if (k==count) continue;
            if (side || !stable(l,i)) return false;
            if (k>=5) {
                // A new SH1/SN0/QUP1 client invalidates our boot provenance.
                if ((k!=7 && k!=8) || !usbRequest(r)) return false;
                auto &word=k==7 ? v.sn2 : v.cn0;
                if (word || !r.value) return false;
                word=r.value;
                continue;
            }
            if (k>=3) return false;
            if (usbRequest(r)) {
                if (usbDdr<r.ticket) usbDdr=r.ticket;
            } else if (!checked(r,TbRpmhIrqIdle)) return false;
            else if (r.source==TbRpmhPark) {
                if (park[k] || !samePayload(a,r.value,0u)) return false;
                park[k]=&r;
            } else if (r.source==TbRpmhCpu || r.source==TbRpmhResume) {
                if (!last[k] || last[k]->ticket<r.ticket) last[k]=&r;
            } else return false;
        }
    }

    // Use the coherent pre-park CPU triple, never the parked clears or a
    // template. A stale USB DDR vote cannot supersede a later CPU request.
    for (unsigned i=0;i<3;++i) {
        if (!last[i] || !park[i] || last[i]->ticket<=usbDdr ||
            last[i]->ticket>=park[i]->ticket || park[i]->ticket!=park[0]->ticket ||
            last[i]->ticket!=last[0]->ticket || last[i]->source!=last[0]->source) return false;
    }
    v.mc0=last[0]->value; v.sh0=last[1]->value; v.acv=last[2]->value;
    // Camera and Iris are quiesced by the caller. MM1 is a mask, so
    // preserve the last completed writer, never max() or a bitwise union.
    if (!media[0] || (media[1] && media[1]->ticket==media[0]->ticket)) return false;
    const unsigned newest=media[1] && media[1]->ticket>media[0]->ticket ? 1 : 0;
    v.mm1=media[newest]->value;
    if (level!=6) {
        for (unsigned i=0;i<2;++i)
            if ((media[i]!=nullptr)!=(corner[i]!=nullptr) ||
                (corner[i] && corner[i]->ticket!=media[i]->ticket)) return false;
        v.mxc=corner[newest]->value;
        if (!v.mxc || v.mxc>15 || (corner[1] && corner[0]->value!=corner[1]->value)) return false;
    }
    return level!=5 || (v.sn2 && v.cn0);
}
}
