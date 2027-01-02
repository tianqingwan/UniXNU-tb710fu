#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Compile the PL390 CX path with the same ArmSmmu4K C implementation as the device.
I/O is simulated here. TB710FU_ARMSMMU4K points at the staged kit directory.
"""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
GPU = ROOT / 'package/Tb710fuA750'
KIT = Path(os.getenv('TB710FU_ARMSMMU4K', ROOT / '.work/UniXNU/kits/ArmSmmu4K')).resolve()
DRIVER = (GPU / 'Tb710fuA750Driver.cpp').read_text(encoding='utf8')

MOCK = r'''
#include "GpuPowerBoard.h"
#include "ArmSmmu4KStreams.h"
#include <cassert>
#include <cstring>
#include <vector>
#include <algorithm>
#define REG_CX_MISC_TCM_RET_CNTL 0x39u
#define REG_GMU_CM3_SYSRESET 0x1f800u
using IOReturn=int;
constexpr unsigned kGpuCcBytes=0x9800, kCxGdscr=0x9108, kCxHwCtrl=0x9168;
constexpr unsigned kGmuBank=1,kGmuCbSctlr=0x21000,kGpuCbSctlr=0x20000,kStockActlr=0x32b;
constexpr unsigned kGlobalSmmuSpi=705,kGpuSmmuSpi=709,kGmuSmmuSpi=710;
constexpr uintptr_t cc=0x1000000, gcc=0x2000000, smmu=0x3000000;
uint32_t cm3, tcm, mm[0x40000/4], gp[kGpuCcBytes/4], gc[0x1000/4];
uint32_t irq, irq_fail, ignored, stale, cxHeld, lockFail, onFail;
bool ahbOn, ahbPending, needsDsb, hubZero, hubVote;
uint32_t ahbStatus, pllDrop;
volatile uint32_t gSmmuGlobalFault, gSmmuGmuFault, gSmmuGpuFault, native_adreno_global_fault[4];
std::vector<uintptr_t> writes;
void IODelay(unsigned us) {
    assert(!needsDsb);
    if (ahbPending) { assert(us==10); ahbPending=false; }
}
int armcpu_spi_mask(unsigned spi,bool masked) {
    if (spi==irq_fail) return 1;
    if (masked) irq|=1u<<(spi-705); else irq&=~(1u<<(spi-705));
    return 0;
}
uint32_t &reg(uintptr_t b, unsigned off){
    assert(!(off&3));
    if (b==cc) {assert(off<sizeof(gp));return gp[off/4];}
    if (b==gcc) {assert(off<sizeof(gc));return gc[off/4];}
    assert(b==smmu && off<sizeof(mm));return mm[off/4];
}
uint32_t mmioRead32(uintptr_t a,unsigned off) {
    uintptr_t b=a&0xff000000u;
    off+=a-b;
    assert(!ahbPending && !needsDsb);
    if (b==smmu) assert((gp[0x9168/4]&0x80000000u) && ahbOn && (gp[0x7000/4]&1u));
    return reg(b,off);
}
void mmioWrite32(uintptr_t a,unsigned off,uint32_t value) {
    uintptr_t b=a&0xff000000u;
    off+=a-b;
    writes.push_back(b+off);
    assert(!ahbPending && !needsDsb);
    assert(b+off!=gcc+0x18 && b+off!=cc+0x905c);
    if (b+off==ignored) return;
    if (b==cc && off==0x93e8 && hubZero) {
        // PL390 A3 clk_sub=5: the vote is written, but bit 0 reads as zero.
        needsDsb=true; hubVote=value&1u; value&=~1u;
    }
    if (b==cc && off==0x911c) {
        // SM8650 boot receipt: ahb=00000000 hlos=00000001.
        assert((value&~1u)==(reg(b,off)&~1u));
        needsDsb=ahbPending=true; ahbOn=value&1u;
        value=ahbOn ? ahbStatus : 0;
    }
    if (b==cc && off==0x1018) {
        needsDsb=true;
        assert(value==0xa0 || value==0xa7);
        if (value==0xa7) assert(gp[0x1000/4]&GPB_PLL_LOCK_DET);
        value&=~2u; // One output bit reads as zero even when enabled.
    }
    if (b==cc && off==0x1000 && (value&1u)) value&=~pllDrop;
    if (b==smmu && (off==0x48 || off==0x20058 || off==0x21058)) value=reg(b,off)&~value;
    if (b==cc && (off==0x9318 || off==0x93ec) && b+off!=stale) value&=~1u;
    if (b==cc && off==0x1004) {
        if (value && !lockFail) gp[0x1000/4]|=0x80000000u;
        else gp[0x1000/4]&=~0x80000000u;
    }
    if (b==cc && off==kCxGdscr) {
        if ((value&1u) && !cxHeld) value=1;
        if (!(value&1u) && !onFail) value=0x80000000u;
        gp[0x9168/4]=onFail ? 0x2800010a : value&0x80000000u;
    }
    reg(b,off)=value;
}
ArmSmmu4KIo gSmmuIo{nullptr,sizeof(mm),
    [](void*,size_t o,uint32_t*v){*v=mmioRead32(smmu,o);return 0;},
    [](void*,size_t o,uint64_t*v){*v=mmioRead32(smmu,o)|(uint64_t(mmioRead32(smmu,o+4))<<32);return 0;},
    [](void*,size_t o,uint32_t v){mmioWrite32(smmu,o,v);return 0;},
    [](void*,size_t o,uint64_t v){mmioWrite32(smmu,o,v);mmioWrite32(smmu,o+4,v>>32);return 0;},
    [](void*){return 0;}};
struct SmmuMap {uintptr_t getVirtualAddress(){return smmu;}} mapObject,*gSmmuMap=&mapObject;
enum {ShengGmuCxMisc=4};
struct GmuIo {
    void *cookie;
    int read32(void*,unsigned domain,unsigned offset,uint32_t *v){
        assert(domain==4 && offset==0xe4 && (gp[0x913c/4]&1));*v=tcm;return 0;
    }
};
struct Gmu {GmuIo io;} gGmuDevice;
int hfiCoreRead32(unsigned r,uint32_t &v){assert(r==REG_GMU_CM3_SYSRESET);v=cm3;return 0;}
int hfiCoreWrite32(unsigned r,uint32_t v){assert(r==REG_GMU_CM3_SYSRESET && v==1);cm3=v;return 0;}
ArmSmmu4KConfig gc0{39,36,0x100000,64},gc1{32,36,0x200000,64};
ArmSmmu4KResult gr0{gc0.table_physical,0xff44,2,1,1,0},gr1{gc1.table_physical,0xff44,3,1,1,0};
ArmSmmu4KContextConfig gGmuSmmuCfg{&gc1,nullptr,&gr1,nullptr,0,0,1,1,0,1,0};
ArmSmmu4KStreamState gGmuSmmuRoute;
struct NativeAdrenoSmmuContext {
    ArmSmmu4KContextConfig cfg{&gc0,nullptr,&gr0,nullptr,0,0,2,1,0,1,1};
    ArmSmmu4KStreamState lease{};
    bool poisoned(){return lease.poisoned;}
    bool attached(){return lease.attached;}
    auto *streamsHandle(){return &lease;}
    auto *configHandle(){return &cfg;}
} cb0;
extern "C" NativeAdrenoSmmuContext *tb710fu_a750_cb0(){return &cb0;}
struct NativeAdrenoGpuContext {
    unsigned switches=0;
    NativeAdrenoGpuContext *vm(){return this;}
    uint64_t ttbr0(){return (2ull<<48)|gc0.table_physical;}
    int enableSwitching(){++switches;cb0.cfg.ttbr0_switched=1;return 0;}
    int writeTtbr0(uint64_t v){
        ArmSmmu4KProgramResult result{};
        return ArmSmmu4KWriteContextTtbr0(&gSmmuIo,kGpuCbSctlr,v,&result);
    }
    int readTtbr0(uint64_t *v){return gSmmuIo.read64(nullptr,0x20020,v);}
} ctx;
NativeAdrenoGpuContext *NativeAdrenoGpuContextObject(){return &ctx;}
struct Submit {
    unsigned tableMode(){return 2;}
    auto *defaultVm(){return &ctx;}
    int setTableSwitching(unsigned m,int (*f)(void*,uint64_t),void *c){return !f || m!=2 || c!=&ctx;}
} gSubmit;
'''

REPLAY = r'''
ClockWindows cw{cc,gcc};
void forgetBanks() {
    memset(mm,0,sizeof(mm));
    mm[0x20/4]=0x4c017e18; mm[0x24/4]=0x40000016; mm[0x28/4]=0x5511;
    mm[0]=1;
    cm3=tcm=0;
}
void reset() {
    irq=irq_fail=ignored=stale=cxHeld=lockFail=onFail=0;
    ahbOn=true; needsDsb=ahbPending=false; ahbStatus=pllDrop=0;
    hubZero=hubVote=false;
    gSmmuGlobalFault=0; gSmmuGmuFault=0; gSmmuGpuFault=0;
    memset(gc,0,sizeof(gc));memset(gp,0,sizeof(gp));
    for (unsigned reg:{0x7000,0x93e8,0x913c,0x9144}) gp[reg/4]=1;
    for (unsigned reg:{0x004,0x010,0x018,0x154}) gc[reg/4]=1;
    gp[0x1000/4]=0x80000005; gp[0x1004/4]=1; gp[0x1018/4]=0xa5;
    gp[0x931c/4]=0x303; gp[0x93f0/4]=0x505;
    gp[0x9108/4]=gp[0x9168/4]=0x80000000;
    forgetBanks();
    mm[0]=0x002f0406; tcm=cm3=1;
    cb0.lease={1,1,0,2,0,mm[8],mm[0],{{0,0},{1,1}}};
    gGmuSmmuRoute={1,1,0,1,1,mm[8],mm[0],{{5,5}}};
    assert(SlCxHw::restoreBank(smmu,gGmuSmmuRoute,gGmuSmmuCfg));
    assert(SlCxHw::restoreBank(smmu,cb0.lease,cb0.cfg));
    assert(!ctx.writeTtbr0((17ull<<48)|0xa00000));
    writes.clear();
}
size_t at(uintptr_t a) {
    auto it=std::find(writes.begin(),writes.end(),a);
    assert(it!=writes.end());
    return it-writes.begin();
}
void restored(SlCx &s) {
    assert(cm3==1 && !s.touched && !s.clk_sub && !s.clk_val);
    assert(ahbOn && !gp[0x911c/4] && gp[0x1018/4]==0xa5);
    assert((gp[0x1000/4]&0x80000005)==0x80000005);
    assert(gp[0x931c/4]==0x303 && gp[0x93f0/4]==0x505);
    assert(hubZero ? (hubVote && gp[0x93e8/4]==0) : gp[0x93e8/4]==1);
    for (unsigned reg:{0x7000,0x913c,0x9144}) assert(gp[reg/4]==1);
    for (unsigned reg:{0x004,0x010,0x018,0x154}) assert(gc[reg/4]==1);
    assert(mm[0x20004/4]==0x32b && mm[0x21004/4]==0x32b);
    assert(mm[0xc00/4]==0 && mm[0xc04/4]==0 && mm[0xc14/4]==1);
    assert(mm[0x800/4]==0x80000000 && mm[0x804/4]==0x80000001 && mm[0x814/4]==0x80000005);
    uint64_t ttbr=0;
    assert(!ctx.readTtbr0(&ttbr) && ttbr==ctx.ttbr0() && cb0.cfg.ttbr0_switched);
    assert(!slumberCxBindTable());
    assert(!slumberCxFinish(s) && !s.masked && !irq);
}
void awake() {
    reset(); SlCx s{};
    assert(!slumberCxUp(cw,s,false) && s.warm && !s.smmu_restored);
    restored(s);
    reset(); s={}; cxHeld=1;
    assert(!slumberCxDown(cw,s) && !s.cx_off);
    assert(!slumberCxUp(cw,s,true) && s.warm && !s.smmu_restored && !s.cx_off);
    restored(s);
    for (int n=0;n<10;++n) {
        s={};
        cxHeld=0;
        writes.clear();
        assert(!slumberCxDown(cw,s) && s.masked==7 && s.cx_off);
        assert(!ahbOn && gp[0x1018/4]==0xa0);
        assert(at(cc+0x931c)<at(cc+0x93f0) && at(cc+0x93f0)<at(cc+0x913c));
        assert(at(cc+0x913c)<at(cc+0x1000) && at(cc+0x1004)<at(cc+0x9108));
        assert(gp[0x931c/4]==1 && gp[0x93f0/4]==1 && gp[0x1004/4]==0);
        forgetBanks(); writes.clear();
        assert(!slumberCxUp(cw,s,true) && !s.warm && s.smmu_restored && s.cx_off);
        assert(at(cc+0x9108)<at(cc+0x93f0) && at(cc+0x93f0)<at(cc+0x931c));
        assert(at(cc+0x913c)<at(smmu+0x21004));
        assert(at(smmu+0x21004)<at(smmu+0x21618) && at(smmu+0x21618)<at(smmu+0x20004));
        assert(at(smmu+0x20004)<at(smmu+0x20618));
        restored(s); tcm=1;
    }
    reset(); s={}; tcm=0;
    assert(!slumberCxUp(cw,s,false) && !s.warm && s.smmu_restored);
    restored(s);
    reset(); s={}; mm[0x21000/4]=0;
    assert(!slumberCxUp(cw,s,false) && !s.warm && s.smmu_restored);
    restored(s);
}
void retainedCx() {
    for (bool force:{false,true}) {
        reset(); SlCx s{};
        // Match the retained A3 receipt: TCM=1, both SCTLRs read 0x167.
        mm[0x21000/4]&=~0x1000u; mm[0x20000/4]&=~0x1000u;
        assert(!slumberCxDown(cw,s) && s.cx_off);
        writes.clear(); ctx.switches=0;
        assert(!slumberCxUp(cw,s,true,force) && s.tcm_ret_after==1 && ctx.switches==1);
        assert(s.sctlr1==0x167 && s.sctlr0==0x167 && s.forced==force);
        assert(s.warm==!force && s.smmu_restored==force);
        assert(!std::count(writes.begin(),writes.end(),smmu)); // SCR0 stays live.
        for (unsigned cb:{0x21000,0x20000}) {
            if (!force) { assert(!std::count(writes.begin(),writes.end(),smmu+cb)); continue; }
            // Fault owned streams, disable and sync, program TTBR, ACTLR, then TLBIALL.
            assert(at(smmu+(cb==0x21000 ? 0xc14 : 0xc00))<at(smmu+cb));
            assert(at(smmu+cb)<at(smmu+cb+0x610) && at(smmu+cb+0x610)<at(smmu+cb+0x20));
            assert(at(smmu+cb+0x20)<at(smmu+cb+4) && at(smmu+cb+4)<at(smmu+cb+0x618));
        }
        if (force) assert(at(smmu+0x21618)<at(smmu+0x20000));
        restored(s);
    }
    reset(); SlCx held{}; cxHeld=1;
    assert(!slumberCxDown(cw,held) && !held.cx_off);
    assert(!slumberCxUp(cw,held,true,true) && !held.forced && held.warm && !held.smmu_restored);
    restored(held);
    reset(); SlCx lost{};
    assert(!slumberCxDown(cw,lost) && lost.cx_off); forgetBanks();
    assert(!slumberCxUp(cw,lost,true,true) && !lost.forced && !lost.tcm_ret_after && lost.smmu_restored);
    restored(lost);
    for (unsigned cb:{0u,0x21000u,0x20000u}) {
        reset(); SlCx s{}; assert(!slumberCxDown(cw,s));
        if (cb) ignored=smmu+cb; else mm[0]=1; // Disable fails or global policy changed.
        assert(slumberCxUp(cw,s,true,true)==(cb==0x20000 ? -9 : -8));
        assert(!s.smmu_restored && s.masked==7 && (mm[cb/4]&1u));
    }
}
void rollback() {
    SlCx s{};
    reset();
    gc[0x10/4]=0x80000003; gc[0x154/4]=0x80000001;
    gp[0x911c/4]=0x80000001; gp[0x7000/4]=0xa0000001;
    assert(!slumberCxDown(cw,s));
    forgetBanks();
    assert(!slumberCxUp(cw,s,true) && !slumberCxFinish(s));
    assert(gc[0x10/4]==0x80000003 && gc[0x154/4]==0x80000001);
    reset(); s={};
    assert(!slumberCxDown(cw,s));
    gc[0x10/4]=0x80000000; // no HWCG and no NOC_ON indication
    assert(slumberCxUp(cw,s,true)==-6 && s.masked==7);
    for (unsigned r:{0x9318,0x93ec}) {
        reset(); s={}; stale=cc+r;
        assert(slumberCxDown(cw,s)==-2 && !s.cx_off && gp[0x1004/4]==1);
        stale=0; assert(!slumberCxUp(cw,s,true));restored(s);
    }
    for (unsigned r:{0x7000,0x93e8,0x913c,0x9144}) {
        reset(); s={}; gp[r/4]=UINT32_MAX;
        assert(slumberCxDown(cw,s)==-3 && !s.cx_off);
        gp[r/4]=1; assert(!slumberCxUp(cw,s,true)); restored(s);
    }
    for (unsigned r:{0x1000,0x1004,0x9108}) {
        reset(); s={}; ignored=cc+r;
        assert(slumberCxDown(cw,s)<0 && !s.cx_off);
        ignored=0; assert(!slumberCxUp(cw,s,true)); restored(s);
    }
    for (unsigned r:{705,709,710}) {
        reset(); s={}; irq_fail=r;
        assert(slumberCxDown(cw,s)==-1 && writes.empty());
        irq_fail=0; assert(!slumberCxUp(cw,s,true)); restored(s);
    }
}
void hubReadback() {
    reset(); SlCx s{};
    hubZero=hubVote=true; gp[0x93e8/4]=0;
    assert(!slumberCxDown(cw,s) && !hubVote && s.cx_off);
    forgetBanks(); writes.clear();
    assert(!slumberCxUp(cw,s,true) && s.smmu_restored && !s.warm);
    assert(at(cc+0x93e8)<at(cc+0x911c));
    restored(s);
    uint32_t raw=0;
    gp[0x93e8/4]=0xa0000000; // NoC FSM ON, CLK_OFF still set.
    assert(SlCxHw::branch(cc,0x93e8,true,raw) && raw==0xa0000000);
    gp[0x93e8/4]=0x80000002; // HWCG exemption is MEMNOC only.
    assert(!SlCxHw::branch(cc,0x93e8,true,raw) && raw==0x80000002);
}
void clockFailures() {
    // Drop one write or inject the indicated hardware state after collapse.
    const struct { unsigned sub, drop, raw; } cases[]={
        {1,gcc+0x004,UINT32_MAX}, {2,cc+0x9108,1}, {3,0,0x2800010a},
        {4,0,3}, {4,cc+0x93f0,1}, {5,cc+0x93e8,0x80000001},
        {6,0,0x80000000}, {6,0,UINT32_MAX}, {7,cc+0x7000,0x80000000},
        {8,0,4}, {9,0,5}, {9,0,0x80000004},
        {10,0,3}, {11,cc+0x9144,0x80000000}, {12,gcc+0x154,UINT32_MAX},
        {13,gcc+0x010,0x80000000}, {14,cc+0x913c,0x80000000}
    };
    for (auto c:cases) {
        reset(); SlCx s{};
        assert(!slumberCxDown(cw,s) && s.cx_off);
        forgetBanks(); ignored=c.drop;
        if (ignored) reg(ignored&0xff000000u,ignored&0xffffffu)=c.raw;
        if (c.sub==3) onFail=1;
        if (c.sub==4 && !ignored) stale=cc+0x93ec;
        if (c.sub==6) ahbStatus=c.raw;
        if (c.sub==8) lockFail=1;
        if (c.sub==9) pllDrop=0x80000005u^c.raw;
        if (c.sub==10) stale=cc+0x9318;
        assert(slumberCxUp(cw,s,true)==-6 && s.stage==6 && s.masked==7);
        assert(s.clk_sub==c.sub && s.clk_val==c.raw && s.tcm_ret_after==UINT32_MAX);
    }
}
void bad() {
    for (unsigned badCase=0;badCase!=12;++badCase) {
        reset();SlCx s{};assert(!slumberCxDown(cw,s));forgetBanks();
        switch (badCase) {
        case 0:lockFail=1;break;
        case 1:onFail=1;break;
        case 2:mm[0x20/4]=0;break;
        case 3:mm[0x21058/4]=2;break;
        case 4:mm[0x48/4]=1;break;
        case 5:mm[0x20058/4]=2;break;
        case 6:mm[0]=0x002f0406;mm[0x814/4]=0x80000006;break;
        case 7:mm[0]=0x002f0406;mm[0x820/4]=0x80000005;break;
        case 8:ignored=smmu+0x21004;break;
        case 9:ignored=smmu+0x20004;break;
        case 10:mm[0x217f4/4]=1;break;
        case 11:cm3=0;tcm=1;break;
        }
        assert(slumberCxUp(cw,s,true)!=0 && s.masked==7 && !s.smmu_restored);
        if (badCase==3) assert(gSmmuGmuFault);
        if (badCase==4) assert(gSmmuGlobalFault);
        if (badCase==5) assert(gSmmuGpuFault);
        if (badCase==6) assert(mm[0x814/4]==0x80000006);
    }
    reset();SlCx s{};assert(!slumberCxDown(cw,s));forgetBanks();
    assert(!slumberCxUp(cw,s,true));
    mm[0x21058/4]=2;
    assert(slumberCxFinish(s)==-12 && gSmmuGmuFault && s.masked==7);
}
int main(int argc,char **argv) {
    assert(argc==2);
    switch (argv[1][0]) {
    case 'a':awake();break;
    case 't':retainedCx();break;
    case 'r':rollback();break;
    case 'b':bad();break;
    case 'c':clockFailures();break;
    case 'h':hubReadback();break;
    default:assert(false);
    }
}
'''


class CxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        p = Path(cls.tmp.name)
        kit_sources = ['ArmSmmu4K' + unit + '.c' for unit in ('Context', 'Program', 'Streams')]
        for source in kit_sources:
            subprocess.run([os.getenv('CC', 'cc'), '-std=c11', '-c', KIT / source], cwd=p, check=True)
        clocks = DRIVER[DRIVER.index('struct ClockWindows'):DRIVER.index('// ---- Driver global lifetime state')]
        faults = DRIVER[DRIVER.index('void recordSmmuFault'):DRIVER.index('void handleSmmuFault')]
        src = MOCK + clocks + faults + (GPU / 'SlumberCx.inc').read_text(encoding='utf8') + REPLAY
        src = src.replace('__asm__ volatile("dsb sy" ::: "memory")', 'needsDsb=false')
        (p / 'cx.cpp').write_text(src, encoding='utf8')
        cls.exe = p / 'cx'
        subprocess.run([os.getenv('CXX', 'c++'), '-std=c++17', '-Wall', '-Wextra', '-Werror',
                        '-I', GPU, '-I', KIT, 'cx.cpp', *sorted(p.glob('*.o')), '-o', cls.exe],
                       cwd=p, check=True)

    def test_cold_warm_and_ten_real_kit_replays(self):
        subprocess.run([self.exe, 'awake'], check=True)

    def test_retained_a3_and_forced_cold_rebuild(self):
        subprocess.run([self.exe, 'test4'], check=True)

    def test_park_pll_irq_and_vote_unwind(self):
        subprocess.run([self.exe, 'rollback'], check=True)

    def test_invalid_clock_or_smmu_never_succeeds(self):
        subprocess.run([self.exe, 'bad'], check=True)

    def test_clock_failure_substep_and_readback(self):
        subprocess.run([self.exe, 'clock'], check=True)

    def test_hub_aon_zero_readback_cold_restore(self):
        subprocess.run([self.exe, 'hub'], check=True)


if __name__ == '__main__':
    unittest.main()
