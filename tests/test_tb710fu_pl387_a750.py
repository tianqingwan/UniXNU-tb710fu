#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Replay real PL387 worker/PM entry points and trace the existing DRV2 writes."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
GPU = ROOT / "package/Tb710fuA750"
SRC = (GPU / "Tb710fuA750Driver.cpp").read_text(encoding="utf8")
CXX = os.getenv("CXX", "c++")


def section(start, end):
    i = SRC.index(start)
    return SRC[i:SRC.index(end, i)]


def harness():
    # Keep the earlier suite's fault injection and driver slicing shared.
    spec = importlib.util.spec_from_file_location("pl378_gpu", Path(__file__).with_name("test_tb710fu_pl378_a750.py"))
    old = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(old)
    text = old.code().split("int main()")[0]
    return text + r"""
struct Samples { struct {void record(bool) {}} submissions; } gDcvsSample;
uint32_t gDcvsIdleArmed;
bool tb710fu_backlight_is_off() {return true;}
""" + section('extern "C" void tb710fu_a750_job_submitted(void)',
              'extern "C" void native_adreno_display_fence_wait(void)')


WORKER = r"""
char line[1024];
const char *status() {
    const size_t n=tb710fu_a750_sleep_status(line,sizeof(line));
    assert(n && n==strlen(line));
    return line;
}
void expect(const char *needle) {
    if (!strstr(status(),needle)) {
        fprintf(stderr,"%s: %s\\n",needle,line);
        assert(false);
    }
}
void prep(unsigned seq=9) {
    tb710fu_a750_sleep_prepare();
    tb710fu_a750_sleep_bind(seq);
}
void resume() {
    tb710fu_a750_sleep_resume();
    tb710fu_a750_sleep_resume();
    uint32_t prev=0;
    assert(gpuWakeGovernor(level,prev));
    assert(!gpuWakeGovernor(level,prev));
}
int main() {
    expect("v=2 seq=0 epoch=0 phase=0 park=0 reason=0 late=0 restore=0 fatal=0");
    assert(!tb710fu_a750_sleep_status(nullptr,0) && !tb710fu_a750_sleep_status(line,10));
    gGpuProxy.store({1,2,7,7,1,65792,65792,1});
    reset(7); sub=ret=120; busyTicks=1701;
    tb710fu_a750_sleep_prepare();
    assert(!tb710fu_a750_sleep_status(line,sizeof(line))); // no old seq
    tb710fu_a750_sleep_bind(17);
    expect("seq=17 ");
    expect("phase=1 park=1 reason=0 late=0 restore=0 fatal=0 proxy=1 cx=7 mx=7");
    expect("vote=1 level=1 bw=1 from=7");
    expect("fence=120,120 busy=1701,1701 pre=0,1,0,0 post=0,1,0,0");
    unsigned accesses=polls;
    assert(tb710fu_a750_sleep_ready() && polls==accesses && quiet==1);
    tb710fu_a750_sleep_resume();
    expect("phase=2 park=1");
    sub++; busyTicks=1710;
    resume(); expect("phase=3 park=1 reason=0 late=0 restore=1 fatal=0");
    expect("resume=0,1,0,0 wake_fence=1,121,120 wake_busy=1710 wake_level=1");
    expect("slumber=0 rails=0");
    ret=sub; waits=0; prep(18); assert(sends==2);
    expect("seq=18 "); expect("phase=1 park=1 reason=0 late=0 restore=0");
    tb710fu_a750_job_submitted();
    ++sub;
    assert(!tb710fu_a750_sleep_ready());
    ret=sub;
    assert(tb710fu_a750_sleep_ready());
    resume(); expect("phase=3 park=1 reason=0 late=1 restore=1");
    reset(); locked=1; prep(); expect("reason=3 "); assert(!sends && quiet==5);
    reset(); sub=3;ret=2; prep(); expect("reason=4 "); assert(!sends && quiet==5);
    reset(); newJob=1; prep(); expect("reason=0 late=1 "); assert(sends==1 && quiet==1);
    reset(); changes=1; prep(); expect("reason=11 "); assert(!sends && quiet==5);
    reset(); busyTicks=~0u; prep(); expect("reason=11 "); assert(!sends);
    reset(); regs[1]=~0u; prep(); expect("reason=2 "); assert(!sends);
    reset(); response=7; prep(); expect("reason=6 "); expect("reply=7 "); assert(!tb710fu_a750_sleep_ready());
    reset(); runAt=0; prep(); expect("reason=7 "); expect("timeout=1 ");
    assert(!tb710fu_a750_sleep_ready() && !sends);
    reset(); inFlight=[](){tb710fu_a750_job_submitted();}; prep();
    expect("park=1 reason=0 late=1"); assert(tb710fu_a750_sleep_ready());
    reset(); inFlight=[](){tb710fu_a750_job_submitted();++sub;}; prep();
    expect("reason=4 "); assert(!tb710fu_a750_sleep_ready() && sends==1);
    reset(); inFlight=[](){regs[3]=8;}; prep(); expect("park=0 reason=2 ");
    reset(); inFlight=[](){ResetGuard restart;}; prep(); expect("reason=9 ");
    reset(); prep(); tb710fu_a750_sleep_resume(); waits=0; prep(10);
    expect("seq=10 "); expect("reason=10 "); assert(!tb710fu_a750_sleep_ready());
    reset(); prep(); regs[2]=4; resume();
    expect("phase=4 park=1 reason=0 late=0 restore=0 fatal=1");
    waits=0; regs[2]=0; prep(11); assert(!tb710fu_a750_sleep_ready() && sends==1);
    reset(); prep(); gSmmuGpuFault=1; resume(); expect("fatal=1 "); expect("faults=4 ");
    gSmmuGpuFault=0;
    reset(); gGmuDevice.hfi.pending_header=0x12345; prep();
    expect("park=0 reason=12 "); assert(!sends);
    resume(); expect("phase=4 "); expect("fatal=1 "); expect("faults=8 ");
    gGmuDevice={};
    reset(); inFlight=[](){gGmuDevice.hfi.poisoned=1;}; prep();
    expect("reason=12 "); assert(!tb710fu_a750_sleep_ready());
    resume(); expect("fatal=1 "); expect("faults=16 ");
    gGmuDevice={};
    reset(); prep(); gGmuDevice.poisoned=1; resume();
    expect("phase=4 "); expect("fatal=1 "); expect("faults=32 ");
    gGmuDevice={};
    reset(); result=1; inFlight=[](){gGmuDevice.hfi.pending_header=30;}; prep();
    expect("reason=6 "); resume();
    expect("phase=4 "); expect("restore=0 fatal=1"); expect("faults=8 ");
    gGmuDevice={};
    ++gGpuWake.seq;
    assert(!tb710fu_a750_sleep_status(line,sizeof(line))); // partial snapshot
}
"""

PROXY = r"""
#include <cassert>
#include <cstdio>
#include "Tb710fuA750Sleep.h"
#include "QcomRpmh.h"
#include "Tb710fuRpmhTrace.h"
TbGpu::Published<TbGpu::Proxy> gGpuProxy{};
constexpr uintptr_t rscBase=0x1000,tcsBase=0x2000;
constexpr unsigned cxIdx=7,mxIdx=6,waitMask=0x550;
QcomRpmhResource cx{},mx{};
char gRepCx[192];
unsigned irq, st0, st1, writesSeen, rec, first, began, released;
auto layout=qcom_rsc_layout(0x30200);
struct Map { void release(){++released;} } device, *rsc=&device, *cc=&device;
void IODelay(unsigned) {}
void mmioWrite32(uintptr_t base,unsigned off,unsigned val) {
    assert(base==tcsBase);
    if (++writesSeen==17) assert(off==layout.wait_for_cmpl && val==waitMask);
}
unsigned mmioRead32(uintptr_t base,unsigned off) {
    assert(base==tcsBase);
    if (off==layout.irq_status) return irq;
    if (off==0x40u) return st0;
    assert(off==0x40u+layout.cmd_stride); return st1;
}
void traceFirst(unsigned source, uintptr_t base) {assert(source==TbRpmhGpu && base==rscBase && !writesSeen);++first;}
unsigned traceBegin(unsigned source,const uint32_t *a,const uint32_t *v,unsigned n) {
    assert(first==1 && !writesSeen && source==TbRpmhGpu && n==2);
    assert(a[0]==0x11 && a[1]==0x22 && v[0]==7 && v[1]==6);
    ++began;return 44;
}
void traceEnd(unsigned ticket,unsigned receipt) {
    assert(ticket==44 && released==1 && writesSeen==17 && began==1);
    rec=receipt;
}
auto onFirst=&traceFirst;
auto onBegin=&traceBegin;
auto onEnd=&traceEnd;
#define tb710fu_rpmh_first onFirst
#define tb710fu_rpmh_begin onBegin
#define tb710fu_rpmh_end onEnd
int call() {
""" + section("    const uint32_t addrs[2] = {cx.address", "    uint32_t cxVal =") + r"""
    return 0;
}
void check(unsigned irqValue,unsigned a,unsigned b,unsigned receipt) {
    first=began=released=writesSeen=rec=0;
    irq=irqValue; st0=a; st1=b;
    const bool ok=receipt==TbRpmhIrqCmd;
    assert(call()==(ok?0:-6));
    assert(writesSeen==17 && (!onBegin || rec==receipt));
    TbGpu::Proxy p{};
    assert(gGpuProxy.read(p) && p.cx==7 && p.mx==6 && p.irq==irq && p.st0==a && p.st1==b && p.ok==ok);
}
int main() {
    constexpr unsigned valid=0x10100;
    cx.address=0x11;mx.address=0x22;
    check(1,valid,valid,TbRpmhIrqCmd);
    check(0,valid,valid,TbRpmhTimeout);
    check(~0u,valid,valid,TbRpmhInvalidIrq);
    check(1,~0u,valid,TbRpmhInvalidIrq);
    check(1,valid,~0u,TbRpmhInvalidIrq);
    check(1,valid,0,TbRpmhCleanup);
    onFirst=nullptr;onBegin=nullptr;onEnd=nullptr;
    check(1,valid,valid,TbRpmhIrqCmd);
}
"""


@unittest.skipUnless(shutil.which(CXX), "needs a host C++ compiler")
class Gpu387(unittest.TestCase):
    def run_case(self, code, proxy=False):
        with tempfile.TemporaryDirectory() as d:
            exe=Path(d)/"gpu"
            args=[CXX,"-std=c++17","-O2","-Wall","-Wextra","-Werror","-I",str(GPU),"-I",str(GPU.parent)]
            if proxy:
                obj=Path(d)/"qcom.o"
                subprocess.run(["cc","-std=c11","-c",str(GPU/"QcomRpmh.c"),"-o",str(obj)],check=True)
                args.append(str(obj))
            subprocess.run(args+["-x","c++","-","-o",str(exe)], input=code,text=True,timeout=30,check=True)
            subprocess.run([str(exe)],check=True,timeout=5)

    def test_worker_and_status(self):
        self.run_case(harness()+WORKER)

    def test_proxy_receipts(self):
        self.run_case(PROXY,True)


if __name__=="__main__":
    unittest.main()
