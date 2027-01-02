// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include <stdint.h>

// One-shot extensions to DDR tier 1 only. Never use a higher legacy tier as
// an experiment. These addresses are a TB710FU allowlist, not discovery:
// the running typed CMD-DB must independently agree with every address.
namespace TbExp {
constexpr uint32_t Xo=0x300d0, Mm=0x50028, Cx=0x30000, Mx=0x30010;
constexpr uint32_t Mxc=0x300a0, Mm1=0x5002c;
constexpr uint32_t Commit=1u<<30, Valid=1u<<29;
constexpr uint32_t Bus[]={0x50000,0x50004,0x50068,Mm,Mm1,0x50008,0x50010,0x50018,0x50030,0x50040};
constexpr unsigned BusCount=sizeof(Bus)/sizeof(*Bus);
constexpr bool isBcm(uint32_t a) { return (a>>16)==5; }
constexpr bool samePayload(uint32_t a,uint32_t x,uint32_t y) {
    return !((x^y)&~(isBcm(a) ? Commit : 0u));
}
struct Votes {
    uint32_t xo, mm, cx, mx;
    // Freeze all source words, not just the resulting SLEEP/WAKE pair.
    // A tag of 6 is the MM1-only preview of 4. Never a further escalation.
    uint32_t mm1, mxc, sh1, sn0, sn2, cn0, qup1, mc0, sh0, acv;
    uint8_t vcd[BusCount];
    bool operator==(const Votes &v) const {
        for (unsigned i=0;i<BusCount;++i) if (vcd[i]!=v.vcd[i]) return false;
        return xo==v.xo && mm==v.mm && cx==v.cx && mx==v.mx &&
               mm1==v.mm1 && mxc==v.mxc && sh1==v.sh1 && sn0==v.sn0 &&
               sn2==v.sn2 && cn0==v.cn0 && qup1==v.qup1 &&
               mc0==v.mc0 && sh0==v.sh0 && acv==v.acv;
    }
};
struct Progress {
    unsigned passed, quiet, changed;
    bool allow(unsigned grade, unsigned seconds) const {
        if (grade<1 || grade>3 || (seconds!=60 && seconds!=1800)) return false;
        const unsigned prior=(1u<<grade)-1u;
        if ((passed&prior)!=prior) return false;
        if (seconds!=60 && !(passed&(1u<<grade))) return false;
        return grade!=3 || ((quiet&6u)==6u && !(changed&6u));
    }
    // A zero MUST be a valid, comparable measurement. Do not allow a
    // later repeat to erase evidence that a lower level already worked.
    void record(unsigned grade, bool success, bool validZero, bool positive) {
        if (grade>6) return;
        const unsigned bit=1u<<grade;
        if (grade>3) {
            if (success) passed|=bit;
            else passed&=~(grade==6 ? 0x70u : grade==4 ? 0x30u : 0x20u);
            return;
        }
        if (positive) changed|=bit;
        if (!success) { passed&=bit-1; quiet&=bit-1; return; }
        passed|=bit;
        if (validZero && !positive) quiet|=bit;
        else quiet&=~bit;
    }
};
// Sort complete BCM groups inside a single TCS. MM0/MM1 stay adjacent even
// if the catalog contains additional resources in their VCD. A BCM with
// VALID clear releases demand. The last command still needs COMMIT.
template<class Table> bool group(Table &out,const Votes &v,unsigned start,unsigned end,bool skipMm1=false) {
    constexpr unsigned capacity=16;
    const uint32_t data[]={v.mc0,v.sh0,v.acv,v.mm,v.mm1,v.sh1,v.sn0,v.sn2,v.cn0,v.qup1};
    unsigned order[BusCount],n=0,at=out.count;
    if (end>BusCount || start>=end) return false;
    for (unsigned i=start;i<end;++i) {
        if (skipMm1 && i==4u) continue;
        if (v.vcd[i]==255 || (data[i]&(0x80000000u|Valid))!=Valid ||
            (i!=2 && !(data[i]&(Valid-1u)))) return false;
        unsigned pos=n++;
        while (pos && v.vcd[order[pos-1]]>v.vcd[i]) {
            order[pos]=order[pos-1];
            --pos;
        }
        order[pos]=i;
    }
    if (!n || at+n>capacity) return false;
    for (unsigned i=0;i<n;++i) {
        const unsigned b=order[i];
        const uint32_t tail=(i+1==n || v.vcd[b]!=v.vcd[order[i+1]]) ? Commit : 0u;
        if (out.add(Bus[b],tail,(data[b]&~Commit)|tail)!=int(at+i)) return false;
    }
    return !out.invalid && out.count==at+n;
}

// Grade 5 explicitly reasserts the disabled boot remnants and USB's
// delay-only requests. Cover the GPU's required MX floor too: camera can
// write MX after GPU boot. This ACTIVE subset has its own VCD boundaries.
// Its consumer must obtain a fresh acknowledged transfer before arming.
template<class Table> bool confirmPlan(Table &out,unsigned level,const Votes &v) {
    out.clear();
    return level==5 && v.xo==3 && v.mx && v.mx<=15 &&
           out.add(Xo,0,v.xo)==0 && out.add(Mx,0,v.mx)==1 &&
           group(out,v,5,BusCount) && out.count==7;
}

template<class Table> bool extend(Table &out,const Table &base,unsigned grade,const Votes &v,bool skipMm1=false) {
    if (grade==4 || grade==5 || grade==6) {
        out.clear();
        const bool omitMm1 = skipMm1 && grade!=6;
        if (base.invalid || base.count!=3 || v.xo!=3 || !v.mx || v.mx>15 || !v.cx || v.cx>15 ||
            v.vcd[3]!=4 || (!omitMm1 && v.vcd[4]!=4) || (grade!=6 && (!v.mxc || v.mxc>15))) return false;
        for (unsigned i=0;i<3;++i)
            if (base.v[i].addr!=Bus[i] || base.v[i].sleepVal!=Commit) return false;
        // Match Linux rpmh.c / OnePlus piano_rpmh_plan_flush: pack VCD-grouped
        // BCMs first, followed by ARCs, in the same order for SLEEP and WAKE.
        if (!group(out,v,0,grade==5 ? BusCount : 5u,omitMm1)) return false;
        const unsigned bcmCount = out.count;
        if (out.add(Xo,0,v.xo)!=int(bcmCount) || out.add(Mx,0,v.mx)!=int(bcmCount+1u) ||
            out.add(Cx,0,v.cx)!=int(bcmCount+2u) ||
            (grade!=6 && out.add(Mxc,0,v.mxc)!=int(bcmCount+3u))) return false;
        const unsigned want = (grade==5 ? 14u : grade==4 ? 9u : 8u) - (omitMm1 ? 1u : 0u);
        return !out.invalid && out.count==want;
    }
    if (grade<1 || grade>3 || base.invalid || base.count!=3 || v.xo!=3) return false;
    // Preserve the proven three-command prefix, including the ACV commit.
    constexpr uint32_t ddr[]={0x50000,0x50004,0x50068};
    out.clear();
    for (unsigned i=0;i<3;++i) {
        const auto &p=base.v[i];
        if (p.addr!=ddr[i] || p.sleepVal!=0x40000000u ||
            out.add(p.addr,p.sleepVal,p.wakeVal)!=int(i)) return false;
    }
    if (out.add(Xo,0,v.xo)!=3) return false;
    if (grade>=2 && ((v.mm&0xe0000000u)!=0x60000000u || !(v.mm&0x1fffffffu) ||
                     out.add(Mm,0x40000000u,v.mm)!=4)) return false;
    if (grade==3 && (!v.cx || !v.mx || v.cx>15 || v.mx>15 ||
                     out.add(Cx,0,v.cx)!=5 || out.add(Mx,0,v.mx)!=6)) return false;
    return !out.invalid && out.count==(grade==3 ? 7u : 3u+grade);
}
}
