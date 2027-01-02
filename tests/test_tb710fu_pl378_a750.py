#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Compile the real A750 sleep handoff with deterministic HFI and PM interleavings."""
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest

DRIVER = Path(__file__).resolve().parents[1]/"package/Tb710fuA750/Tb710fuA750Driver.cpp"
CXX = os.getenv("CXX", "c++")


def code():
    s = DRIVER.read_text(encoding="utf8")

    def between(a, b):
        start = s.index(a)
        return s[start:s.index(b, start)]

    return (IO + (DRIVER.parent/"Tb710fuA750Sleep.h").read_text().replace("#pragma once","")
            + "TbGpu::Published<TbGpu::Proxy> gGpuProxy{};\n" + between("bool hfiHealthy(uint32_t &cm3,", "const NativeAdrenoRingClock kRingClock")
            + between("static volatile uint32_t gGpuResetting", "IOReturn gpuRestartHandler(")
            + between("struct ResetGuard {", "} resetGuard;") + "};\n"
            + between("bool sendDcvsVote(", 'extern "C" bool sheng_sched_has_active_gpu_render')
            + s[s.index('extern "C" void tb710fu_a750_sleep_prepare(void)'):] + TEST)


IO = r"""
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#define QCOM_RPMH_MAX_LEVELS 16u
struct { struct { uint32_t pending_header, poisoned; } hfi; uint32_t poisoned; } gGmuDevice{};
volatile uint32_t gSmmuGlobalFault, gSmmuGmuFault, gSmmuGpuFault;
uint32_t gDcvsState=3, gDcvsPeakMHz;
volatile uint32_t native_gpu_dcvs[15]={0,1};
constexpr uint32_t kTbGpuMHz[]={0,100};
enum { REG_GMU_CM3_SYSRESET, REG_GMU_HFI_CTRL_STATUS, REG_GMU_AO_HOST_INTERRUPT_STATUS,
       REG_GMU_GMU2HOST_INTR_INFO, SHENG_GMU_AO_FATAL_MASK=4, SHENG_GMU_CM3_FATAL_MASK=8,
       AdrenoHfiSuccess=0 };
unsigned busyTicks, sub, ret, changes, locked, quiet, newJob;
// No PL390 work is queued in these legacy runs. Entering a slumber-only
// branch would be a regression, even if it subsequently reported success.
unsigned gSlPoisoned;
void slQuiesceTests() { assert(false); }
void slPmResume(uint64_t) { assert(false); }
bool slMaskedReady() { assert(false); return false; }
unsigned get_preemption_level() { assert(false); return 0; }
bool ml_get_interrupts_enabled() { assert(false); return false; }
struct FakeSubmit {
    uint32_t other=0, otherHw=0;
    bool failed=false;
    void (*readHook)() = nullptr;
    bool bothRingsFencesLockFree(uint32_t *a,uint32_t *b,uint32_t *c,uint32_t *d) {
        *a=sub; *b=ret; *c=other; *d=otherHw;
        if (readHook) readHook();
        return !failed;
    }
} gSubmit;
struct FakeRing { bool bad=false; bool poisoned() const {return bad;} } gCpRing;
unsigned regs[]={0,1,0,0}, polls, failedRead, sends, signals, waits, runAt, level;
uint64_t receipt;
int result;
uint32_t response;
void (*inFlight)();
unsigned ShengGmuPerfVote(unsigned l, unsigned *bw) { *bw=1; return l; }
int hfiCoreRead32(unsigned key, uint32_t &out) {
    if (key==0x1f844u) { out=busyTicks; return 0; }
    out=regs[key]; return ++polls==failedRead;
}
void absolutetime_to_nanoseconds(uint64_t t, uint64_t *ns){ *ns=t; }
bool native_adreno_fences(uint32_t *a, uint32_t *b) {
    *a=sub; *b=ret;
    return !locked;
}

int hfiExchange(unsigned id, const uint32_t *v, unsigned n, uint32_t &, uint32_t &err,
                uint32_t *out, unsigned timeoutMs) {
    assert(!out && timeoutMs==1000u);
    assert(id==30 && n==3 && v[0]==1 && v[1]==1 && v[2]);
    ++sends;
    if (inFlight) inFlight();
    err=response;
    return result;
}
uint64_t mach_absolute_time() {return 1;}
void tb710fu_interaction_started(uint64_t) {++signals;}
void IOSleep(unsigned);
"""

TEST = r"""
void IOSleep(unsigned ms) {
    if (ms==1) {
        ++quiet;
        if (changes) ++busyTicks;
        if (newJob) ++gGpuJobs;
        return;
    }
    assert(ms==2);
    if (++waits==runAt) assert(gpuSleepGovernor(level,receipt));
}
void reset(unsigned from=1) {
    tb710fu_a750_sleep_resume();
    assert(!tb710fu_a750_sleep_ready());
    assert(!gpuSleepGovernor(level,receipt));
    gGpuRelease=gGpuWakeDone=gGpuTimedOut=0;
    gGpuWakeFault=gGpuJobs=0;
    gSubmit={}; gCpRing={}; sub=ret=1;
    busyTicks=changes=locked=quiet=newJob=0;
    level=from; receipt=UINT64_MAX; waits=polls=signals=sends=failedRead=0;
    result=response=0; inFlight=nullptr; runAt=1;
    regs[0]=regs[2]=regs[3]=0; regs[1]=1;
}
int main() {
    auto ready = tb710fu_a750_sleep_ready;
    auto prepare = tb710fu_a750_sleep_prepare;
    reset(); prepare();
    assert(ready() && sends==1);  // unverified initial one must vote
    unsigned n=polls;
    assert(ready() && polls==n);  // masked check never reads HFI
    tb710fu_a750_sleep_resume();
    uint32_t prev=0;
    assert(gpuWakeGovernor(level,prev));
    waits=0; prepare();
    assert(ready() && sends==2);  // a fresh receipt for each round
    { ResetGuard restart; assert(!ready()); }
    assert(!ready());
    waits=0; prepare();
    assert(ready() && sends==3);
    reset(7); prepare();
    assert(ready() && level==1 && sends==1);
    reset(); receipt=gGpuSleepEpoch; prepare();
    assert(ready() && sends==1);  // epoch alone cannot replace a receipt
    reset(); gDcvsState=4; prepare();
    assert(!ready() && !sends); gDcvsState=3;
    volatile uint32_t *faults[]={&gSmmuGlobalFault,&gSmmuGpuFault,&gSmmuGmuFault,&gGpuResetting};
    for(auto f:faults) {
        reset(); *f=1; prepare(); assert(!ready() && !sends); *f=0;
        reset(); prepare(); assert(ready()); *f=1; assert(!ready()); *f=0;
    }
    for(unsigned i=0;i<4;++i) {
        reset(); regs[i]=i==1?0:~0u; prepare();
        assert(!ready() && !sends);
    }
    for(unsigned i=1;i<=8;++i) {
        reset(6); failedRead=i; prepare(); assert(!ready());
        assert(sends==(i>4));
    }
    for(unsigned i=0;i<2;++i) {
        reset(8); result=i; response=1-i; prepare();
        assert(!ready() && sends==1 && level==8);
        result=response=0; assert(gpuSleepGovernor(level,receipt));
        assert(!ready() && sends==1);  // no retry concealing this round's failure
    }
    reset(4); inFlight=[](){ResetGuard restart;}; prepare(); assert(!ready());
    reset(4); inFlight=[](){gSmmuGpuFault=1;}; prepare(); assert(!ready()); gSmmuGpuFault=0;
    reset(4); inFlight=[](){tb710fu_a750_sleep_resume();}; prepare(); assert(!ready());
    reset(4); inFlight=[](){
        tb710fu_a750_sleep_resume();
        runAt=0; waits=0;
        tb710fu_a750_sleep_prepare();  // subsequent round has already timed out
    }; prepare(); assert(!ready() && receipt==UINT64_MAX);
    reset(); runAt=0; prepare();
    assert(!ready() && waits==20 && signals==2 && !sends);
    assert(gpuSleepGovernor(level,receipt) && !ready() && !sends);
    reset(); runAt=20; prepare(); assert(ready() && waits==20);
    reset(9); inFlight=[](){
        uint64_t t=gGpuSleepAck;
        assert(__atomic_compare_exchange_n(&gGpuSleepAck,&t,gGpuSleepEpoch+kSleepFailed,
                                            false,__ATOMIC_RELEASE,__ATOMIC_RELAXED));
    }; prepare(); assert(!ready() && receipt==UINT64_MAX);
}
"""


class SleepGate(unittest.TestCase):
    @unittest.skipUnless(shutil.which(CXX), "run under Linux with c++")
    def test_actual_worker_and_masked_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = str(Path(tmp)/"gpu-sleep")
            subprocess.run([CXX, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror",
                            "-x", "c++", "-", "-o", exe], input=code(), text=True, check=True, timeout=30)
            subprocess.run([exe], check=True, timeout=5)


if __name__ == "__main__":
    unittest.main()
