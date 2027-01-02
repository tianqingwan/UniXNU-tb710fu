// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once

// TB710FU APPS DRV2, channel 0. Six matching Pineapple FDTs describe
// ACTIVE(3), SLEEP(2), WAKE(2), CONTROL(0), FAST_PATH(1). This is not an
// extra ACTIVE set. No writes, completions, PM policy or spinning here.
namespace TbFast {
enum Result : unsigned { Nothing, NoMap, Layout, BadRead, Changing, Busy,
                         Disabled, OtherSlots, BadCommand, UnknownName, Matched };

struct Words {
    uint32_t driver, cfg, hi, lo, status, mask, wait, control;
    uint32_t msg[2], addr[2], data[2];
};
struct Frame {
    Words w;
    unsigned result, hit;
};

constexpr unsigned Id = 0x00030200u;
constexpr unsigned TcsStride=672u, CmdStride=24u, Base=0xd00u+7u*TcsStride;
// The two DATA words are at DRV2 offsets 0x1f9c and 0x1fb4. Offsets
// 0x38/0x40 in the driver header instead describe the wake deadline.
static_assert(Base==0x1f60u && Base+CmdStride+0x3cu==0x1fb4u &&
              Base+CmdStride+0x3cu+sizeof(uint32_t)<=0x2000u,"bounded DRV2 reads");

// The first two command slots cover the two described resources. Refuse
// other masks. Never follow an address read from the hardware.
template<class Read> inline unsigned once(Read &read, Words &w) {
    w.driver=read(0u);
    if (w.driver!=Id) return Layout;
    w.cfg=read(0x0cu);
    const unsigned sets=(w.cfg >> 12) & 63u, ncpt=w.cfg >> 27;
    if (sets!=8u || ncpt!=16u || w.cfg!=0x800c8104u) return Layout;
    w.hi=read(0x38u);
    w.lo=read(0x40u); // all ones is legal for the low deadline word
    w.status=read(Base+0x28u);
    w.mask=read(Base+0x2cu);
    w.wait=read(Base+0x20u);
    w.control=read(Base+0x24u);
    if (w.hi==UINT32_MAX || w.status>1u || w.mask>>16 || w.wait>>16 ||
        w.control==UINT32_MAX) return BadRead;
    if (!w.status) return Busy;
    if (!w.mask) return Disabled;
    if (w.mask & ~3u) return OtherSlots;
    for (unsigned i=0; i<2; ++i) {
        if (!(w.mask & (1u<<i))) continue;
        const unsigned at=Base+CmdStride*i;
        w.msg[i]=read(at+0x34u);
        w.addr[i]=read(at+0x38u);
        w.data[i]=read(at+0x3cu);
        if ((w.msg[i]&~0x100u)!=0x10008u || (w.addr[i]>>16)!=5u ||
            (w.addr[i]&3u) || w.data[i]==UINT32_MAX) return BadCommand;
    }
    return UnknownName;
}

template<class Read> inline Frame capture(Read read, uint32_t mc, uint32_t sh) {
    Frame f{};
    f.result=once(read,f.w);
    if (f.result==Layout || f.result==BadRead) return f;
    Words check{};
    if (once(read,check)!=f.result || memcmp(&check,&f.w,sizeof(check))!=0) {
        f.result=Changing;
        return f;
    }
    if (f.result!=UnknownName || !mc || !sh || mc==sh) return f;
    unsigned seen=0;
    for (unsigned i=0; i<2; ++i) {
        if (!(f.w.mask & (1u<<i))) continue;
        const unsigned bit=f.w.addr[i]==mc ? 1u : f.w.addr[i]==sh ? 2u : 0u;
        if (!bit || (seen&bit)) return f;
        seen|=bit;
    }
    f.result=Matched;
    f.hit=seen;
    return f;
}
} // namespace TbFast
