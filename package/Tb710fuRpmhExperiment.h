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
inline bool snapshot(const Catalog &db,const Ledger &main,const Ledger &extended,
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
}
