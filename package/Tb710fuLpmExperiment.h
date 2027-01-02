// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include <stdint.h>

// One-shot extensions to DDR tier 1 only. Never use a higher legacy tier as
// an experiment. These addresses are a TB710FU allowlist, not discovery:
// the running typed CMD-DB must independently agree with every address.
namespace TbExp {
constexpr uint32_t Xo=0x300d0, Mm=0x50028, Cx=0x30000, Mx=0x30010;
struct Votes {
    uint32_t xo, mm, cx, mx;
    bool operator==(const Votes &v) const {
        return xo==v.xo && mm==v.mm && cx==v.cx && mx==v.mx;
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
        if (grade>3) return;
        const unsigned bit=1u<<grade;
        if (positive) changed|=bit;
        if (!success) { passed&=bit-1; quiet&=bit-1; return; }
        passed|=bit;
        if (validZero && !positive) quiet|=bit;
        else quiet&=~bit;
    }
};
template<class Table> bool extend(Table &out,const Table &base,unsigned grade,const Votes &v) {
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
