#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""PL390 production loader + worker transactions against injected I/O.

The host supplies synthetic firmware metadata, ACKs, time and MMIO. This
exercises control flow, never claims physical retention or a firmware boot.
"""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

GPU = Path(__file__).resolve().parents[1] / "package" / "Tb710fuA750"
HOST_H = r"""
#pragma once
#include <stdint.h>
#include <stddef.h>
#ifdef __cplusplus
extern "C" {
#endif
typedef struct { unsigned poisoned, pending_header, seq; } AdrenoHfi;
typedef enum { AdrenoHfiSuccess, AdrenoHfiWaitError, AdrenoHfiInvalid, AdrenoHfiEmpty,
               AdrenoHfiCorrupt, AdrenoHfiTimeout } AdrenoHfiStatus;
typedef struct { unsigned attempted, completed, poisoned; } AdrenoHfiStartup;
typedef struct { unsigned placeholder; } AdrenoHfiStartupResult;
typedef struct { uint64_t hz; uint32_t vote; } Level;
typedef struct { unsigned gpu_count, gmu_count, acd_enable_mask; Level gpu[16],gmu[4]; } AdrenoHfiStartupConfig;
typedef enum { AdrenoHfiStartupSuccess, Bad } AdrenoHfiStartupStatus;
typedef enum { AdrenoHfiStageBandwidth=2, AdrenoHfiStageAcdEnable, AdrenoHfiStageAcdTable,
               AdrenoHfiStageCoreStart, AdrenoHfiStageStart } AdrenoHfiStartupStage;
AdrenoHfiStatus AdrenoHfiInitializeStopped(AdrenoHfi *,volatile uint32_t *,size_t,uint64_t,void *,int (*)(void *));
typedef struct { unsigned base, length, id; } AdrenoFirmwareRegion;
typedef struct { unsigned address, bytes, payload_offset, region_identifier; } AdrenoFirmwareBlock;
enum { AdrenoFirmwareSuccess };
int AdrenoFirmwarePlanGmu(const uint8_t *,size_t,const AdrenoFirmwareRegion *,unsigned,
                          AdrenoFirmwareBlock *,size_t,size_t *);
#ifdef __cplusplus
}
#endif
"""

HOST_CPP = r"""
#include <cassert>
#include <cstring>
#include <vector>
#include "ShengGmu.h"
#include "ShengGmuSource.h"

static ShengGmuConfig gSavedGmuCfg;
static ShengGmuDevice gGmuDevice;
static AdrenoHfiStartupConfig gSavedHfiCfg;
static uint32_t reg[5][0x10000], gx, tcsReads, loads, maskDrops;
static uint64_t us;
static std::vector<unsigned> cmds, halts;
static bool haltPending;
static unsigned released, ack0Reads;
static unsigned fault;
static unsigned reply, lastDeadline;
constexpr uint32_t kGxCfgGdsc = 0x9060u;
constexpr unsigned NSEC_PER_MSEC=1000000u;
void clock_interval_to_deadline(unsigned a,unsigned b,uint64_t *end){ lastDeadline=a; *end=us+a*b/1000; }
uint64_t mach_absolute_time(){ return us; }
void IODelay(unsigned d){ us+=d; }
void IOSleep(unsigned t){us+=t*1000;}
uint32_t mmioRead32(uintptr_t cc,uint32_t at){assert(cc && at==0x9060u);return gx;}
static uint32_t &core(unsigned w){return reg[ShengGmuCore][w-SHENG_GMU_CORE_GPU_DELTA/4];}
int readReg(void *,unsigned win,size_t off,uint32_t *v) {
    assert(win<5 && off<sheng_gmu_window_bytes[win] && !(off&3));
    if(win==ShengGmuRscc && off>=0x0d28) {
        assert((off-0x0d28)%0x2a0==0 && (off-0x0d28)/0x2a0<10);
        tcsReads |= 1u<<((off-0x0d28)/0x2a0);
    }
    *v=reg[win][off/4];
    if(win==ShengGmuGpu && !halts.empty()) {
        if(off==4u*REG_GBIF_HALT && !halts.back()) {
            assert(!haltPending);
            ++released;
        }
        if(off==4u*REG_GBIF_HALT_ACK) {
            assert(!haltPending);
            if(halts.back()) assert(lastDeadline==10);
            else assert(released && ++ack0Reads==1);
        }
    }
    return 0;
}
int writeReg(void *,unsigned win,size_t off,uint32_t v) {
    assert(win<5 && off<sheng_gmu_window_bytes[win] && !(off&3));
    reg[win][off/4]=v;
    if(win==ShengGmuRscc || win==ShengGmuPdc) {
        // Check actual boot and cold-replay writes in bytes, not word indexes.
        static_assert(REG_RSCC_SEQ_MEM_0_DRV0*4u==0x0550u);
        constexpr uint32_t seq[]={0xeaaae5a0,0xe1a1ebab,0xa2e0a581,0xecac82e2,0x0020edad};
        if(loads==6)assert(win==ShengGmuRscc && off==0x0048 && v==0x80000021);
        if(loads>=12 && loads<=16)
            assert(win==ShengGmuRscc && off==0x0550+4*(loads-12) && v==seq[loads-12]);
        ++loads;
    }
    if(win==ShengGmuGpu && off==4u*REG_GBIF_HALT) {
        assert(!haltPending && v<=2);
        haltPending=true;
        halts.push_back(v);
        // ACK bits can overlap, and can stay asserted after HALT clears.
        auto &ack=reg[ShengGmuGpu][REG_GBIF_HALT_ACK];
        if(v==1)ack=fault==19?2:0x103;
        if(v==2)ack=fault==2?1:0x202;
        if(!v) {
            ack=gSavedHfiCfg.acd_enable_mask?0x303:UINT32_MAX;
            if(fault==3)reg[win][off/4]=2; // failed release readback
        }
    }
    if(win!=ShengGmuCore) return 0;
    switch(off/4+SHENG_GMU_CORE_GPU_DELTA/4) {
    case REG_GMU_HOST2GMU_INTR_SET:
        if (v==(1u<<30) && fault!=1) core(REG_GMU_GMU2HOST_INTR_INFO)|=1u<<31;
        break;
    case REG_GMU_GMU2HOST_INTR_CLR: core(REG_GMU_GMU2HOST_INTR_INFO)&=~v;break;
    case 0x23b07:
        if(v==1) {
            assert(core(REG_GMU_CM3_SYSRESET)==1 && gGmuDevice.restart_armed);
            reg[ShengGmuRscc][4]=fault==7?0x01000006u:fault==21?1u<<30:1u<<16;
            core(0x1f8d0)=3;core(0x1f8ec)=15;gx=0x8000;
        }
        if(!v && (fault==20 || fault==21)){core(0x23b07)=1;return 1;}
        if(v==2 && fault!=8) core(0x23b08)=2;
        if(!v)core(0x23b08)=0;
        break;
    case REG_GMU_CM3_SYSRESET:
        if(!v) {
            assert(!gGmuDevice.hfi.seq && !gGmuDevice.hfi.pending_header);
            assert(!core(REG_GMU_CM3_FW_INIT_RESULT));
            if(fault!=17) core(REG_GMU_CM3_FW_INIT_RESULT)=0x100;
            // Sticky ready and stale doorbell from the last firmware.
            if(!core(REG_GMU_HFI_CTRL_STATUS))assert(!gGmuDevice.hfi.seq);
            else core(REG_GMU_GMU2HOST_INTR_INFO)|=1;
        }
        break;
    case REG_GMU_HFI_CTRL_INIT:
        if(v)core(REG_GMU_HFI_CTRL_STATUS)=1;
        break;
    case 0x1f993:
        if(v==UINT32_MAX)++maskDrops;
        break;
    }
    return 0;
}
int hfiCoreRead32(unsigned w,uint32_t &v){v=core(w);return 0;}
int hfiCoreWrite32(unsigned w,uint32_t v){return writeReg(nullptr,0,w*4-SHENG_GMU_CORE_GPU_DELTA,v);}
bool hfiHealthy(uint32_t &intr) {
    intr=core(REG_GMU_GMU2HOST_INTR_INFO);
    return !core(REG_GMU_CM3_SYSRESET) && core(REG_GMU_HFI_CTRL_STATUS)==1 &&
           !(intr&SHENG_GMU_CM3_FATAL_MASK);
}
bool hfiHealthy(){uint32_t v;return hfiHealthy(v);}
AdrenoHfiStatus AdrenoHfiSend(AdrenoHfi *h,unsigned id,const uint32_t *data,size_t n,uint32_t *hdr) {
    assert(hfiHealthy() && !h->pending_header && !(core(REG_GMU_GMU2HOST_INTR_INFO)&1));
    cmds.push_back(id);
    *hdr=h->pending_header=(++h->seq<<20)|id;
    reply=fault==16 && id==15 ? *hdr^(1u<<20) : *hdr;
    if(id==33) {
        assert(released==1 && ack0Reads==1);
        assert(n==2 && !data[0] && !data[1] && lastDeadline==100 && !core(0x1f840));
        assert(core(REG_GMU_HOST2GMU_INTR_SET)==(1u<<31));
        core(REG_GMU_AO_AHB_FENCE_CTRL)=7;
        core(REG_GPU_GMU_CX_GMU_CX_FALNEXT_INTF)=0;
        if(fault==4)return AdrenoHfiSuccess; // no ACK
        if(fault==5)core(0x23b0c)=1u<<30;
        if(fault==6)core(REG_GMU_AO_HOST_INTERRUPT_STATUS)=1;
    } else {
        assert(lastDeadline==50);
        if(id==15) assert(n==14 && data[2]==2 && data[9]==231000u && h->seq==1);
        if((fault==9 && id==15) || fault==20+id)return AdrenoHfiSuccess;
    }
    core(REG_GMU_GMU2HOST_INTR_INFO)|=1;
    return AdrenoHfiSuccess;
}
AdrenoHfiStatus AdrenoHfiPoll(AdrenoHfi *h,uint32_t *out,unsigned,size_t *count,uint32_t *error) {
    assert(h->pending_header && !(core(REG_GMU_GMU2HOST_INTR_INFO)&1));
    if(reply!=h->pending_header){h->poisoned=1;return AdrenoHfiCorrupt;}
    *count=0;out[0]=0;
    *error=(fault==10 && (reply&255u)==6) || (fault==18 && (reply&255u)==33);
    h->pending_header=0;
    return AdrenoHfiSuccess;
}
DRIVER_EXCHANGE
AdrenoHfiStartupStatus AdrenoHfiStartupEncode(const AdrenoHfiStartupConfig *,AdrenoHfiStartupStage stage,
                                              uint32_t *id,uint32_t *,unsigned,size_t *n){
    *id=stage;*n=1;return AdrenoHfiStartupSuccess;
}
bool sendDcvsVote(unsigned level,void *,unsigned timeout) {
    assert(level==1 && timeout==50);
    cmds.push_back(30);gx=0x04070000;core(0x1f8d0)=0;
    return fault!=11;
}
#include "SlumberGmu.inc"

// Synthetic planner and transport events. No real vendor data is used.
int AdrenoFirmwarePlanGmu(const uint8_t *,size_t n,const AdrenoFirmwareRegion *,unsigned c,
                          AdrenoFirmwareBlock *b,size_t cap,size_t *count) {
    assert(n==SHENG_GMU_FIRMWARE_BYTES && cap==32 && c==3);
    *count=15;
    std::memset(b,0,cap*sizeof(*b));
    b[0]={0,4,0,1}; b[1]={0x4000,4,4,2}; b[2]={0x10004000,4,8,3};
    return AdrenoFirmwareSuccess;
}
AdrenoHfiStatus AdrenoHfiInitializeStopped(AdrenoHfi *h,volatile uint32_t *p,size_t n,uint64_t,
                                         void *,int (*)(void *)) {
    assert(core(REG_GMU_CM3_SYSRESET)==1 && !h->pending_header && !h->seq && n==0x4000);
    p[0]=p[1]=0;
    return AdrenoHfiSuccess;
}
alignas(4096) static uint32_t icache[0xffc000/4],dummy[0x4000/4],debug[0x7000/4],logbuf[0x4000/4],hfi[0x4000/4];
static const uint8_t image[SHENG_GMU_FIRMWARE_BYTES]={17,0,0,0,18,0,0,0,19};
static void setup(unsigned f)
{
    std::memset(reg,0,sizeof(reg));tcsReads=loads=maskDrops=0;
    cmds.clear();halts.clear();us=0;fault=f;gx=0x04070000;
    gSlOobHeld=gSlOobReleased=false;
    gGmuDevice={};gSavedHfiCfg={};
    gSavedHfiCfg.gpu_count=2;gSavedHfiCfg.gpu[1].hz=231000000;
    gSavedHfiCfg.gmu_count=1;gSavedHfiCfg.acd_enable_mask=1;
    gSavedGmuCfg={SHENG_GMU_CHIP_ID,image,sizeof(image),
        {icache,sizeof(icache),0x4000},{dummy,sizeof(dummy),0x60000000},
        {debug,sizeof(debug),0x60400000},{logbuf,sizeof(logbuf),0x60500000},
        {hfi,sizeof(hfi),0x60600000},150};
    auto &d=gGmuDevice;
    d.io.read32=readReg;d.io.write32=writeReg;d.io.barrier=[](void*){haltPending=false;return 0;};
    for(unsigned i=0;i<5;++i)d.io.bytes[i]=sheng_gmu_window_bytes[i];
    d.services.now_us=[](void*,uint64_t *t){*t=us;return 0;};
    d.services.wait_us=[](void*,unsigned t){us+=t;return 0;};
    d.services.sha256=[](void*,const void* p,size_t n,uint8_t *measurement) {
        assert(p==image && n==sizeof(image));
        std::memcpy(measurement,sheng_gmu_firmware_sha256,32);
        if(fault==13)measurement[0]^=1;
        return 0;
    };
    core(REG_GMU_CM3_SYSRESET)=1;
    core(REG_GMU_CM3_DTCM_START+0xff8)=0x20060001;
    core(REG_GMU_CM3_DTCM_START+0xffc)=0x20060001;
    core(0x1f993)=0x81234567;core(0x23b06)=0x87654321;
    for(unsigned i=0;i<10;++i)reg[ShengGmuRscc][0x034a+i*0xa8]=1;
    ShengGmuResult result{};
    assert(ShengGmuLoadAndStartHfi(&d,&gSavedGmuCfg,&result)==ShengGmuSuccess);
    assert(loads==19 && core(REG_GMU_CM3_ITCM_START)==17 && icache[0]==18 && core(REG_GMU_CM3_DTCM_START)==19);
    assert(ShengGmuLoadAndStartHfi(&d,&gSavedGmuCfg,&result)==ShengGmuBusy);
    assert(ShengGmuRestartHfi(&d,&gSavedGmuCfg,1,&result)==ShengGmuBusy);
    assert(ShengGmuPrepareWarmResume(&d,&gSavedGmuCfg)==ShengGmuBusy);
    loads=0;
}
static void success(bool cold,bool retained,bool acd)
{
    setup(0);
    gSavedHfiCfg.acd_enable_mask=acd;
    for(unsigned round=0;round<10;++round) {
        SlGmu r{};
        cmds.clear();halts.clear();loads=released=ack0Reads=0;
        assert(!slOobClear());
        core(REG_GMU_GMU2HOST_INTR_INFO)=1u<<31;
        assert(!slOobSet(1) && !core(REG_GMU_GMU2HOST_INTR_INFO));
        assert(slGmuDown(1,r) && !r.committed);
        assert(!slOobClear() && !slGmuDown(1,r));
        assert(tcsReads==0x3ff && halts==std::vector<unsigned>({1,2,0}));
        assert(r.ack1==0x103 && r.ack2==0x202 && r.ack0==(acd?0x303u:UINT32_MAX));
        assert(r.step==8 && r.committed && !r.poison && (r.hdr&255u)==33 && !r.err);
        assert(r.gx_cfg==0x8000 && r.rpmh_st==15 && r.sptprac==3 && r.rscc_st0==0x10000);
        assert(gGmuDevice.restart_armed && core(REG_GMU_CM3_SYSRESET)==1);
        assert(!gGmuDevice.hfi.seq && !core(0x23b07));
        if(cold){core(REG_GMU_CM3_ITCM_START)=0;icache[0]=0;}
        reg[ShengGmuCxMisc][0x39]=retained;
        assert(!slGmuUp(1,cold,r));
        assert(core(REG_GMU_CM3_ITCM_START)==17 && icache[0]==18);
        assert(r.phase==7 && r.hfi_before==1 && !gGmuDevice.restart_armed && gSlOobHeld && loads==(cold?19u:0u));
        assert(core(0x1f993)==0x81234567 && core(0x23b06)==0x87654321);
        assert(cmds==(acd?std::vector<unsigned>{33,15,2,3,4,5,6,30}:std::vector<unsigned>{33,15,2,5,6,30}));
        assert(!slOobClear() && !slOobSet(1) && !slOobClear());
        assert(slGmuUp(1,cold,r)); // cannot reuse a consumed resume
    }
}
static void fail(unsigned f)
{
    setup(0);fault=f;
    SlGmu r{};
    if(f==1){core(REG_GMU_GMU2HOST_INTR_INFO)=1u<<31; assert(slOobSet(1) && !gSlOobHeld);return;}
    assert(!slOobSet(1) && !slOobClear());
    if(f==12)reg[ShengGmuRscc][0x034a+9*0xa8]=UINT32_MAX;
    released=ack0Reads=0;
    const auto begin=us;
    int down=slGmuDown(1,r);
    if(f==12){assert(down && r.step==2 && !r.committed && cmds.empty());return;}
    if(f==2 || f==3 || f==19) {
        assert(down==(f==3?-302:-303) && !r.committed && r.poison==(f==3));
        assert(halts==(f==19?std::vector<unsigned>{1,0}:std::vector<unsigned>{1,2,0}));
        assert(cmds.empty() && released==1);
        if(f!=3)assert(us-begin==10000 && (f==19?r.ack1==2:r.ack2==1));
        return;
    }
    assert(core(0x23b10)==0 && core(0x1f8f1)==1);
    if(f==7 || f==20 || f==21) {
        // Field timeout, failed clear, and both failures together.
        assert(down==(f==7?-702:-703) && r.step==7 && r.committed);
        assert(core(0x23b07)==(f!=7) && us-begin==(f==20?0u:10000u));
        assert(r.rscc_st0==(f==7?0x01000006u:f==21?1u<<30:1u<<16));
        assert(r.gx_cfg==0x8000 && r.sptprac==3 && r.rpmh_st==15);
        return;
    }
    assert(!core(0x23b07));
    if(f==18){assert(down && r.step==4 && r.err);return;}
    if(f<=6){assert(down && r.step==f && r.committed);return;}
    assert(!down);
    if(f==14)reg[ShengGmuRscc][0x101]=1;
    if(f==15)reg[ShengGmuCxMisc][0x39]=0;
    assert(slGmuUp(1,false,r) && !core(0x23b07));
    if(f==8 || f==14)assert(r.step==12 && cmds.size()==1);
    if(f==9)assert(r.step==13 && r.hfi_before==1 && r.ackMask==0 && cmds.back()==15);
    if(f==13 || f==17)assert(r.step==13 && gGmuDevice.poisoned && cmds.size()==1);
    if(f==16)assert(r.step==13 && gGmuDevice.hfi.poisoned && cmds.back()==15);
    if(f>=22)assert(r.step==13 && cmds.back()==f-20 && !gSlOobHeld);
    if(f==10)assert(r.step==13 && cmds.back()==6 && r.start_err);
    if(f==11)assert(r.step==14 && !gSlOobHeld);
    if(f==15)assert(r.step==11 && cmds.size()==1);
}
int main() {
    success(false,true,true); success(true,false,true); success(true,true,false);
    for(unsigned f=1;f<=26;++f)fail(f);
}
"""


class SlumberGmu(unittest.TestCase):
    def test_loader_and_worker(self):
        # Compile production C state transitions, excluding the AArch64-only
        # raw load/store backend. The worker uses the same injected I/O.
        c = (GPU / "ShengGmu.c").read_text(encoding="utf8")
        first = c.index("static int extent(")
        last = c.index("typedef struct {", c.index("ShengGmuStatus ShengGmuRestartHfi("))
        src = '#include "ShengGmu.h"\n#include "ShengGmuSource.h"\n' + c[first:last]
        driver = (GPU / "Tb710fuA750Driver.cpp").read_text(encoding="utf8")
        first = driver.index("AdrenoHfiStatus hfiExchange(")
        last = driver.index("int stageGmuFirmwareAndHfi()", first)
        cpp = HOST_CPP.replace("DRIVER_EXCHANGE", driver[first:last])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "AdrenoHfiStartup.h").write_text(HOST_H, encoding="utf8")
            common = ["-I", tmp, "-I", str(GPU), "-Wall", "-Wextra", "-Werror", "-O2"]
            obj = path / "loader.o"
            exe = path / "slumber"
            subprocess.run([os.getenv("CC", "cc"), "-std=c11", *common, "-x", "c", "-c", "-",
                            "-o", str(obj)], check=True, text=True, input=src, timeout=30)
            subprocess.run([os.getenv("CXX", "c++"), "-std=c++17", *common, str(obj),
                            "-x", "c++", "-", "-o", str(exe)], check=True, text=True,
                           input=cpp, timeout=40)
            subprocess.run([str(exe)], cwd=tmp, check=True, timeout=10)


if __name__ == "__main__":
    unittest.main()
