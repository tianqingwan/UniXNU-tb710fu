# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Run the production PM drain writer, reader and cached battery accessor on the host."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

PKG = Path(__file__).resolve().parents[1] / "package"


def part(text, start, end):
    first = text.index(start)
    return text[first:text.index(end, first)]


PROLOGUE = r"""
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
using std::string;
enum { BmCapacity, BmUsbOnline, BmPresent };
struct Sample {
    bool present, external_known, battery_power_valid;
    int percent, voltage_mv, current_ma, external;
};
struct PowerSample { Sample readings; uint32_t valid, cycle; uint64_t continuous; };
PowerSample gPowerSample{{true,true,true,73,3970,-121,0},7,88,19000};
int native_battery_stats[16]={4};
struct IOSimpleLock { bool held; } gate;
IOSimpleLock *gPowerSampleLock=&gate;
unsigned tries, unlocks;
bool IOSimpleLockTryLock(IOSimpleLock *lock) {
    assert(lock==&gate);
    ++tries;
    if(lock->held)return false;
    lock->held=true;return true;
}
void IOSimpleLockUnlock(IOSimpleLock *lock) {
    assert(lock==&gate && lock->held); ++unlocks; lock->held=false;
}
bool hasSampleFields(unsigned valid,unsigned fields){return (valid&fields)==fields;}
uint32_t mockCable() { return 1; }
auto tb710fu_cdc_cable_generation=&mockCable;
uint32_t gStandbyWill, session;
uint64_t frequency=19200000;
struct {uint64_t asleep_ticks;} armcpu_sleep_stats{38400000};
unsigned calls, logs;
int park, released;
uint32_t (*tb710fu_cdc_usb_session)()=[](){return session;};
void (*tb710fu_cdc_sleep_suspend)()=[](){++calls;};
int (*tb710fu_cdc_sleep_observation)(int)=[](int mode){return mode?released:park;};
#define TB710FU_LOG(...) (++logs)
"""

CASES = r"""
string readout() {
    char text[384];
    size_t n=tb710fu_sleep_drain_status(text,sizeof(text));
    assert(n && n==strlen(text) && n<sizeof(text)); return text;
}
void start(int mode,unsigned host,int actual=1) {
    ++gStandbyWill;
    gCdcKeepInSleep=mode; session=host; park=actual; released=1;
    sleepDrainBegin();
    assert(!gSleepDrain.pending);
    sleepDrainCdc();
    assert(gSleepDrain.pending==1);
}
int main() {
    char small[8]={};
    assert(readout()=="none");
    assert(!tb710fu_sleep_drain_status(nullptr,1) && !tb710fu_sleep_drain_status(small,0));
    sleepDrainEnd();assert(!logs && !tries);
    // Auto keeps an active host. A later sysctl edit and a changing cache
    // must not overwrite the already selected branch or first sample.
    start(2,0xffffffffu);
    assert(!calls && readout()=="none" && tries==1 && unlocks==1);
    gCdcKeepInSleep=0;
    gPowerSample.cycle=89;
    gPowerSample.readings={true,true,true,72,3965,-82,0};
    sleepDrainEnd();
    assert(readout()=="ms=2000 cdc=2 soc=73->72 mv=3970->3965 ma=-121->-82 ext=0->0 "
      "usb_v=1 seq=1 session=4294967295->4294967295 keep=1 park=0 resumed=1 batt_seq=88->89 batt_ok=1->1");
    assert(tries==2 && unlocks==2 && !gate.held);
    assert(!tb710fu_sleep_drain_status(small,sizeof(small)));
    const string first=readout();
    sleepDrainEnd();assert(readout()==first && logs==1 && tries==2);
    // Real cancellation statement from WillNotSleep. A delayed duplicate
    // restore cannot publish a cancelled or previous drain.
    start(2,0);
    assert(calls==1);
    cancelPending();
    sleepDrainEnd(); assert(readout()==first && logs==1);
    start(0,77,3);
    assert(calls==2); park=1; released=0; session=0;
    sleepDrainEnd();
    assert(readout().find("seq=3 session=77->0 keep=0 park=3 resumed=0 batt_seq=89->89")!=string::npos);
    start(1,0);sleepDrainEnd();
    assert(calls==2 && readout().find("session=0->0 keep=1 park=0 resumed=1")!=string::npos);
    start(2,0);sleepDrainEnd();
    assert(calls==3 && readout().find("session=0->0 keep=0 park=1 resumed=1")!=string::npos);
    start(0,22,2);sleepDrainEnd();
    assert(readout().find("session=22->22 keep=0 park=2 resumed=1")!=string::npos);

    // A superseded sequence and concurrent publication must leave the last
    // complete text intact. Readers refuse to expose a partial generation.
    const string saved=readout();
    unsigned count=logs;
    start(1,5); ++gStandbyWill; sleepDrainEnd();
    assert(readout()==saved && logs==count);
    start(1,5); gSleepDrain.busy=1; sleepDrainEnd(); gSleepDrain.busy=0;
    assert(readout()==saved && logs==count && gSleepDrain.pending);
    const uint32_t frozen=gSleepDrain.start.seq;
    ++gStandbyWill;
    gSleepDrain.busy=1;
    sleepDrainBegin(); sleepDrainCdc();
    assert(!gSleepDrain.pending && gSleepDrain.start.seq==frozen && gSleepDrain.busy);
    gSleepDrain.busy=0; sleepDrainEnd();
    assert(readout()==saved && logs==count);
    // Take ownership between consuming the record and publishing its text.
    auto observe=tb710fu_cdc_sleep_observation;
    start(1,5);
    tb710fu_cdc_sleep_observation=[](int after){
        assert(after==1 && !gSleepDrain.pending && !gSleepDrain.busy);
        gSleepDrain.busy=1; return 1;
    };
    sleepDrainEnd();
    assert(!gSleepDrain.pending && gSleepDrain.busy && readout()==saved && logs==count);
    gSleepDrain.busy=0; tb710fu_cdc_sleep_observation=observe;
    sleepDrainEnd(); assert(logs==count);
    char full[384];
    ++gSleepDrain.generation;
    assert(!tb710fu_sleep_drain_status(full,sizeof(full)));
    ++gSleepDrain.generation;
    assert(readout()==saved);
    // Never wait for the battery publisher or reuse stale external power.
    gate.held=true;
    const auto oldTries=tries, oldUnlocks=unlocks;
    start(1,0);sleepDrainEnd();
    assert(tries==oldTries+2 && unlocks==oldUnlocks && gate.held);
    assert(readout().find("ext=-1->-1")!=string::npos);
    assert(readout().find("batt_seq=0->0 batt_ok=0->0")!=string::npos);
    gate.held=false;
    const PowerSample good=gPowerSample;
    for(unsigned i=0;i<8;++i) {
        gPowerSample=good; native_battery_stats[0]=4;
        if(i==0)gPowerSample.continuous=0;
        if(i>=1 && i<=3)gPowerSample.valid&=~(1u<<(i-1));
        if(i==4)gPowerSample.readings.present=false;
        if(i==5)gPowerSample.readings.external_known=false;
        if(i==6)gPowerSample.readings.battery_power_valid=false;
        if(i==7)native_battery_stats[0]=3;
        start(1,0);
        gPowerSample=good; native_battery_stats[0]=4;
        sleepDrainEnd();
        assert(!gate.held && readout().find("ext=-1->0")!=string::npos);
        assert(readout().find("batt_seq=0->89 batt_ok=0->1")!=string::npos);
    }
    // Missing weak imports cannot be confused with unplugged or suspended.
    tb710fu_cdc_usb_session=nullptr;
    tb710fu_cdc_sleep_suspend=nullptr;
    tb710fu_cdc_sleep_observation=nullptr;
    tb710fu_battery_sleep_sample=nullptr;
    start(2,0);sleepDrainEnd();
    assert(readout().find("session=-1->-1 keep=0 park=-1 resumed=-1 batt_seq=0->0 batt_ok=0->0")
           !=string::npos);
}
"""


class Drain(unittest.TestCase):
    def test_real_drain_and_cached_power(self):
        probe = (PKG / "Tb710fuInput/Tb710fuInputProbe.cpp").read_text(encoding="utf8")
        power = (PKG / "Tb710fuPower/Tb710fuBattery.cpp").read_text(encoding="utf8")
        battery = part(power, 'extern "C" int tb710fu_battery_sleep_sample(',
                       'extern "C" void tb710fu_battery_report(')
        battery = battery.replace("tb710fu_battery_sleep_sample(", "cachedPower(")
        drain = part(probe, "volatile int32_t gCdcKeepInSleep =", "static void reportStandbyResume")
        drain = drain.replace('__asm__ volatile("mrs %0, cntfrq_el0" : "=r"(hz));', "hz=frequency;")
        reader = part(probe, 'extern "C" size_t tb710fu_sleep_drain_status(',
                      'extern "C" uint32_t tb710fu_pen_activity(')
        notice = probe.index("message == kIOMessageSystemWillNotSleep")
        cancel = probe.index("__atomic_store_n(&gSleepDrain.pending,", notice)
        cancel_stmt = probe[cancel:probe.index(";", cancel)+1]
        source = (PROLOGUE + battery + "\nauto tb710fu_battery_sleep_sample=&cachedPower;\n" +
                  drain + reader + "\nvoid cancelPending(){" + cancel_stmt + "}\n" + CASES)
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "drain"
            cxx = shlex.split(os.getenv("CXX", "c++")) + shlex.split(os.getenv("CXXFLAGS", ""))
            subprocess.run([*cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-x", "c++",
                            "-", "-o", str(exe)], input=source, text=True, check=True)
            subprocess.run([str(exe)], timeout=10, check=True)


if __name__ == "__main__":
    unittest.main()
