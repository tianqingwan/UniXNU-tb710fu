# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host-only replay of PL389 C. Optional argument is a PL388 four-run archive.
Cables/session are from that archive. MMIO, IRQ latency and SPMI are synthetic.
"""
from pathlib import Path
import json
import os
import shlex
import subprocess
import sys
import tempfile

USB = Path(__file__).resolve().parents[1] / "package" / "Tb710fuUsbCdc"
src = (USB / "CdcXnu.c").read_text(encoding="utf8")


def part(begin, end):
    start = src.index(begin)
    return src[start:src.index(end, start)]


def replay(directory):
    if not directory:
        return ""
    rows = []
    for index, run in enumerate(("default", "one", "two", "three"), 1):
        path = Path(directory) / run / "after.json"
        raw = json.loads(path.read_text(encoding="utf8"))["data"]["item"]["raw"]
        fields = dict(term.split("=", 1) for term in raw["sleep_drain"].split())
        start = {k: int(v.split("->")[0]) for k, v in fields.items()}
        assert start["seq"] == index and start["batt_ok"] and start["cdc"] == 2
        assert bool(start["ext"]) == (index == 1) == (start["ma"] > 0)
        rows.append("record(%d,%d,%d,%d,%d);" % (index, start["session"], start["keep"],
                                                  start["park"], int(index > 1)))
    return "\n".join(rows)


def program(directory=None):
    return r"""
#include <stdint.h>
#include <string.h>
#include <stdio.h>
#include <stdarg.h>
#include <assert.h>
#include "CdcUsbPower.h"
#include "CdcBoardPower.h"
#define __printflike(a,b) __attribute__((format(printf,a,b)))
typedef void *event_t;
static void thread_wakeup(event_t e) { (void)e; }
typedef int IOLock;
static int fake_lock;
static IOLock *IOLockAlloc(void) { return &fake_lock; }
static void IOLockFree(IOLock *l) { (void)l; }
static void IOLockLock(IOLock *l) { assert(!*l); *l=1; }
static void IOLockUnlock(IOLock *l) { assert(*l); *l=0; }
enum { GCC=1, PHY, REF, RESET, DWC, QS, SMMU };
struct tb710fu_cdc_xnu {
    unsigned gcc,phy,reference,phy_reset,dwc,qscratch,smmu;
    struct { int yielded, running, failed; } controller;
};
static struct tb710fu_cdc_xnu gCdc = {GCC,PHY,REF,RESET,DWC,QS,SMMU,{1,0,0}};
static struct { unsigned id,spmi_apid; } gReport={0x3331aa55u,100};
static unsigned gRepeaterChannels=1,gRepeaterObservers=2,gPhyRestartPending,gPhyRestarted;
static uint32_t regs[8][0xe000/4];
static uint8_t pmic[256];
static unsigned access_count,writes,edge,drop,rep_error,host,otg_busy;
#define R(r,o) regs[(r)][(o)/4]
static void cdc_delay(void *p,unsigned us){(void)p;(void)us;}
static void cdc_refuse(const char *s){(void)s;}
static void cdc_checkpoint(const char *s){(void)s;}
static void cdc_mark(const char *s){(void)s;}
""" + part("#define CDC_GCC_BCR ", "static int cdc_branch_on(") + \
          part("enum { kCdcHost =", "static uint32_t gCdcDarkWaits;") + \
          part("void tb710fu_cdc_detached_hint(", "uint32_t tb710fu_cdc_poll_status(") + \
          part("static int cdc_park_status(", "static int cdc_request_park(") + \
          part("static int cdc_request_park(", "    // Wake a normal poll") + r"""
    (void)timeout_ms;
    if (owner==kCdcSleep) {gUsbSession=0; gCdcPark|=kCdcParked;}
    return cdc_park_status(owner)==1;
}
""" + part("static void cdc_release_park(", "static void cdc_wait_poll(") + \
          part("void tb710fu_cdc_sleep_suspend(", "int tb710fu_cdc_smmu_settled(") + r"""
static int clocks(void){
    return (R(GCC,0x08)&(1u<<16)) && (R(GCC,0x18)&1) && (R(GCC,0x24)&1) && (R(GCC,0x28)&1);
}
static void check(unsigned r){
    ++access_count;
    if(r==DWC || r==QS || r==PHY) assert(clocks());
    if(r==PHY) assert((R(REF,0x118)&1) && (pmic[0x46]&0x80));
}
static uint32_t cdc_read(unsigned r,unsigned off){check(r);return R(r,off);}
static uint32_t cdc_smmu_read(void *p,unsigned off){(void)p;return cdc_read(SMMU,off);}
static int inject(void){
    ++writes;
    if(writes==edge) tb710fu_cdc_cable_event();
    if(writes==host) assert(!cdc_request_park(kCdcHost,1000));
    return writes==drop;
}
static void cdc_write(unsigned r,unsigned o,uint32_t v){
    check(r);
    if(inject()) return;
    if(r==GCC) {
        assert(o==0x18||o==0x24||o==0x28);
        v=(v&~(1u<<31))|((v&1)?0:(1u<<31));
    } else if(r==REF) assert(o==0x118);
    else if(r==QS) assert(o==0x10);
    else if(r==DWC) assert(o==0xc200);
    else assert(r==PHY || r==RESET);
    R(r,o)=v;
}
static int cdc_spmi_read(unsigned ch,unsigned apid,uint8_t off,uint8_t *v){
    assert(ch==2 && apid==100); ++access_count; *v=pmic[off];return 1;
}
static int cdc_spmi_write(unsigned ch,unsigned apid,uint8_t off,uint8_t v){
    assert(ch==1 && apid==100); ++access_count;
    if(inject()) return 0;
    pmic[off]=v;
    return writes!=rep_error;
}
""" + part("static void cdc_phy_write_mask(", "// Each controller descriptor") + \
          (USB / "CdcPhyPark.h").read_text(encoding="utf8").replace("weak_import", "weak") + r"""
int tb710fu_otg_usb2_idle(void){return !otg_busy;}
static void fixture(void){
    memset(regs,0,sizeof regs); memset(pmic,0,sizeof pmic);
    gCdcCableEpoch=0; gCdcCableGeneration=77; gCdcPark=0; gUsbSession=0;
    gCdcNeedsPark=1; gCdcWorkerStopped=0; gCdcSleepResult=0; gCdcParkCable=0;
    gPhyTx=(struct cdc_phy_tx){0}; gPhyCommitted=gPhyFault=0;
    gPhyRestartPending=gPhyRestarted=0;
    access_count=writes=edge=drop=rep_error=host=otg_busy=0;
    pmic[0x46]=0x81; pmic[0x08]=0x80;
    pmic[0x51]=8; pmic[0x54]=3; pmic[0x57]=5;
    R(GCC,4)=0x800; R(GCC,8)=1u<<16;
    R(GCC,0x18)=R(GCC,0x24)=R(GCC,0x28)=0x201;
    R(GCC,0x88)=R(GCC,0x8c)=0x80000003u;
    R(REF,0x108)=R(REF,0x118)=0x11;
    R(DWC,0xc110)=2u<<12; R(DWC,0xc120)=gReport.id; R(DWC,0xc70c)=1u<<22;
    R(QS,0x10)=0x10100004;
    R(SMMU,0x20)=(1u<<30)|(1u<<27)|128; R(SMMU,0x24)=(6u<<28)|128;
    R(SMMU,0x28)=0x555; R(SMMU,0x800)=0x80000040; R(SMMU,0xc00)=1u<<16;
}
static void intact(void){
    assert(R(GCC,4)==0x800 && R(GCC,0x88)==0x80000003u && R(GCC,0x8c)==0x80000003u);
    assert(R(GCC,0x18)==0x201 && R(GCC,0x24)==0x201 && R(GCC,0x28)==0x201);
    assert(R(REF,0x108)==0x11 && R(REF,0x118)==0x11 && R(QS,0x10)==0x10100004);
    assert(pmic[0x46]==0x81 && pmic[0x51]==8 && pmic[0x54]==3 && pmic[0x57]==5);
    assert(!tb710fu_cdc_phy_busy() && !tb710fu_cdc_phy_ready(1));
}
static void record(unsigned seq,unsigned session,unsigned keep,unsigned park,int pass){
    fixture();
    gUsbSession=session;
    if (!keep) tb710fu_cdc_sleep_suspend();
    assert(!!(gCdcPark&kCdcParked)==!!park);
    assert(tb710fu_cdc_phy_park(seq)==pass);
    if(pass) assert(gPhyTx.down==C_ALL && tb710fu_cdc_phy_ready(seq));
    else assert(!access_count);
    tb710fu_cdc_sleep_resume(); intact();
}
static void permanent_fault(unsigned reason){
    assert(tb710fu_cdc_phy_restore(1)==-1 && gPhyTx.undo==reason);
    unsigned before=access_count;
    tb710fu_cdc_sleep_resume();
    assert(tb710fu_cdc_phy_busy()==-1 && !tb710fu_cdc_phy_ready(1));
    assert(!cdc_request_park(kCdcHost,1000) && !cdc_park_status(kCdcHost));
    assert(tb710fu_cdc_phy_park(2)==-1 && (gCdcPark&kCdcSleep));
    assert(before==access_count && tb710fu_cdc_phy_restarted(1)==-1);
}
int main(void){
    char report[512];
    record(1,1,1,0,0); record(2,0,0,1,1);
""" + replay(directory) + r"""
    fixture(); tb710fu_cdc_sleep_suspend(); tb710fu_cdc_sleep_resume();
    assert(!access_count && !writes); // unchanged PL388 default path
    fixture(); tb710fu_cdc_sleep_suspend();
    assert(!tb710fu_cdc_phy_park(0));
    tb710fu_cdc_detached_hint(1); tb710fu_cdc_detached_hint(0);
    assert(tb710fu_cdc_phy_park(1)==1 && !clocks() && gPhyTx.down==63 && writes==6);
    assert(pmic[0x46]==1 && R(REF,0x118)==0x10 && R(REF,0x108)==0x11);
    unsigned count=access_count;
    assert(tb710fu_cdc_phy_ready(1) && !tb710fu_cdc_phy_ready(2));
    assert(tb710fu_cdc_phy_park(1)==1 && !tb710fu_cdc_phy_park(2));
    assert(tb710fu_cdc_phy_restore(2)==0 && access_count==count);
    assert(tb710fu_cdc_phy_restore(1)==1 && gPhyTx.up==63 && gPhyTx.restored);
    assert(gPhyRestartPending==1 && !tb710fu_cdc_phy_restarted(1));
""" + part("                const uint32_t phy_restart =", "                previous = rounds = beats = 0;") + r"""
    assert(tb710fu_cdc_phy_restarted(1) && !tb710fu_cdc_phy_restarted(2));
    int n=tb710fu_cdc_phy_status(report,sizeof report);
    assert(n>0 && n<512 && strstr(report,"c_down=3f c_up=3f") && strstr(report,"c_worker=1"));
    count=access_count;
    assert(tb710fu_cdc_phy_restore(1)==1 && !tb710fu_cdc_phy_park(1));
    assert(access_count==count);
    tb710fu_cdc_sleep_resume(); intact();

    fixture(); tb710fu_cdc_sleep_suspend(); otg_busy=1;
    assert(!tb710fu_cdc_phy_park(1) && !access_count);
    fixture(); tb710fu_cdc_sleep_suspend(); assert(cdc_request_park(kCdcHost,1000));
    assert(!tb710fu_cdc_phy_park(1) && !access_count);
    fixture(); tb710fu_cdc_sleep_suspend(); tb710fu_cdc_cable_event();
    assert(!tb710fu_cdc_phy_park(1) && !access_count);
    fixture(); tb710fu_cdc_sleep_suspend(); R(DWC,0xc70c)=0;
    assert(!tb710fu_cdc_phy_park(1) && !writes && gPhyTx.failed==C_DWC);
    fixture(); tb710fu_cdc_sleep_suspend(); R(SMMU,0x800)=0;
    assert(!tb710fu_cdc_phy_park(1) && !writes && gPhyTx.failed==C_ROUTE);
    fixture(); tb710fu_cdc_sleep_suspend(); R(GCC,8)=0;
    assert(!tb710fu_cdc_phy_park(1) && !writes && gPhyTx.failed==C_DOMAIN);
    fixture(); tb710fu_cdc_sleep_suspend(); R(REF,0x118)=0;
    assert(!tb710fu_cdc_phy_park(1) && !writes && gPhyTx.failed==C_PHY);

    for(unsigned i=1;i<=6;i++) {
        fixture(); tb710fu_cdc_sleep_suspend(); drop=i;
        assert(tb710fu_cdc_phy_park(1)==0 && gPhyTx.failed==(1u<<(i-1)));
        assert(gPhyTx.touched==gPhyTx.up); intact();
        fixture(); tb710fu_cdc_sleep_suspend(); edge=i;
        assert(tb710fu_cdc_phy_park(1)==0 && gPhyTx.failed==C_EDGE);
        assert(gPhyTx.touched==gPhyTx.up); intact();
        fixture(); tb710fu_cdc_sleep_suspend(); host=i;
        assert(tb710fu_cdc_phy_park(1)==0 && gPhyTx.failed==C_EDGE);
        assert(cdc_park_status(kCdcHost)==1 && gPhyTx.touched==gPhyTx.up); intact();
    }
    fixture(); tb710fu_cdc_sleep_suspend(); rep_error=3;
    assert(tb710fu_cdc_phy_park(1)==0 && gPhyTx.failed==C_REP); intact();
    fixture(); tb710fu_cdc_sleep_suspend(); assert(tb710fu_cdc_phy_park(1));
    tb710fu_cdc_cable_event(); assert(!tb710fu_cdc_phy_ready(1));
    tb710fu_cdc_sleep_resume(); intact(); assert(!(gCdcPark&kCdcSleep));
    fixture(); tb710fu_cdc_sleep_suspend(); assert(tb710fu_cdc_phy_park(1));
    assert(!cdc_request_park(kCdcHost,1000)); assert(!tb710fu_cdc_phy_ready(1));
    tb710fu_cdc_sleep_resume(); intact(); assert(cdc_park_status(kCdcHost)==1);

    for(unsigned i=0;i<4;i++) {
        fixture(); tb710fu_cdc_sleep_suspend(); assert(tb710fu_cdc_phy_park(1));
        drop=7+i; permanent_fault(C_MASTER>>i);
    }
    fixture(); tb710fu_cdc_sleep_suspend(); assert(tb710fu_cdc_phy_park(1));
    R(GCC,8)=0; permanent_fault(C_DOMAIN);
    fixture(); tb710fu_cdc_sleep_suspend(); assert(tb710fu_cdc_phy_park(1));
    pmic[8]=0; permanent_fault(C_REP);
    fixture(); tb710fu_cdc_sleep_suspend(); assert(tb710fu_cdc_phy_park(1));
    drop=16; permanent_fault(C_REF);
    fixture(); tb710fu_cdc_sleep_suspend(); assert(tb710fu_cdc_phy_park(1));
    R(RESET,0)=UINT32_MAX; permanent_fault(C_PHY);
    fixture(); tb710fu_cdc_sleep_suspend(); assert(tb710fu_cdc_phy_park(1));
    R(SMMU,0xc00)=2u<<16; permanent_fault(C_ROUTE);
    fixture(); tb710fu_cdc_sleep_suspend(); assert(tb710fu_cdc_phy_park(1));
    R(DWC,0xc704)=0x80000000u; permanent_fault(C_DWC);
    fixture(); tb710fu_cdc_sleep_suspend(); assert(tb710fu_cdc_phy_park(1));
    R(DWC,0xc200)=0x140;
    assert(tb710fu_cdc_phy_restore(1)==1 && !R(DWC,0xc200));
    intact(); puts(report);
    puts("PL389 C: owner, cancellation, power sequencing, rollback and fault isolation passed");
    return 0;
}
"""


def run(archive=None):
    with tempfile.TemporaryDirectory(prefix="pl389_usb_") as td:
        exe = Path(td) / "usb"
        compiler = shlex.split(os.environ.get("CC", "cc")) + shlex.split(os.environ.get("CFLAGS", ""))
        subprocess.run([*compiler, "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(USB),
                        "-x", "c", "-", "-o", str(exe)], input=program(archive), text=True, check=True)
        subprocess.run([str(exe)], check=True, timeout=10)
    if archive:
        print("PL388 archive: plugged excluded, unplugged 1/2/3 eligible (synthetic register model)")


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else None)
