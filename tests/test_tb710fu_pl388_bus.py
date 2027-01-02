# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Replay the PL388 unplug and MM0 guards. No IOKit, hardware or device access."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

PACKAGE = Path(__file__).resolve().parents[1] / "package"


def part(text, start, end):
    i = text.index(start)
    return text[i:text.index(end, i)]


def replay(code):
    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(tmp) / "guard"
        cxx = shlex.split(os.getenv("CXX", "c++")) + shlex.split(os.getenv("CXXFLAGS", ""))
        subprocess.run([*cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-x", "c++",
                        "-isystem", str(PACKAGE / "Tb710fuPower"), "-", "-o", str(exe)],
                       input=code, text=True, check=True)
        subprocess.run([str(exe)], check=True, timeout=8)


def cdc_model(cdc):
    # Real ownership acquisition, generation, session and proof. Model the
    # blocking worker handoff so that an edge can occur while PM is waiting.
    return part(cdc, "enum { kCdcHost =", "static uint32_t gCdcDarkWaits;") + r"""
typedef void* event_t;
void thread_wakeup(event_t) {}
bool dropped=false, competing=false;
void (*duringPark)()=nullptr;
""" + part(cdc, 'void tb710fu_cdc_detached_hint(', 'uint32_t tb710fu_cdc_poll_status(') + \
          part(cdc, 'static int cdc_request_park(', '    // Wake a normal poll') + r"""
    if(owner==kCdcHost) return 1;
    assert(owner==kCdcSleep && timeout_ms==200);
    if(duringPark) duringPark();
    gUsbSession=0;  // The real worker clears the session BEFORE confirming park.
    gCdcPark|=(dropped?0u:unsigned(kCdcParked)) | (competing?unsigned(kCdcHost):0u);
    return !dropped;
}
void cdc_release_park(unsigned owner) {
    gCdcPark &= ~owner;
    if(gCdcPark==kCdcParked) gCdcPark=0;
}
""" + part(cdc, 'uint32_t tb710fu_cdc_usb_session(', 'static int cdc_prepare_worker(') + \
          part(cdc, 'void tb710fu_cdc_sleep_suspend(', 'int tb710fu_cdc_smmu_settled(')


class BusGuards(unittest.TestCase):
    def test_cdc_generation_independent_of_poll_hint(self):
        cdc = (PACKAGE / "Tb710fuUsbCdc/CdcXnu.c").read_text(encoding="utf8")
        code = r"""
#include <cassert>
#include <cstdint>
""" + cdc_model(cdc) + r"""
struct Device {uint64_t resets,events; uint8_t connected; bool active,failed;};
struct {Device controller;} gCdc;
Device next{};
void tb710fu_dwc3_poll(Device *d){*d=next;}
bool tb710fu_dwc3_usb_active(Device *d){return d->active;}
void poll() {
    static uint32_t session=0;
""" + part(cdc, 'const uint64_t resets = gCdc.controller.resets;',
           'if (gCdc.controller.failed && recovery_attempts') + r"""
    (void)events_before;
}
int main(){
    gCdcNeedsPark=1;
    const auto gen=tb710fu_cdc_cable_generation();
    assert(gen!=0 && !tb710fu_cdc_detached_park());
    tb710fu_cdc_detached_hint(0); // no detach hint after an old UCSI ACK
    tb710fu_cdc_sleep_suspend();
    assert(tb710fu_cdc_detached_park());
    tb710fu_cdc_detached_hint(1); tb710fu_cdc_detached_hint(0);
    assert(tb710fu_cdc_cable_generation()==gen && tb710fu_cdc_detached_park());
    tb710fu_cdc_cable_event(); tb710fu_cdc_detached_hint(0);
    tb710fu_cdc_cable_event(); tb710fu_cdc_detached_hint(0);
    assert(!tb710fu_cdc_detached_park() && tb710fu_cdc_cable_generation()==gen+2);
    tb710fu_cdc_sleep_resume();
    duringPark=tb710fu_cdc_cable_event;
    tb710fu_cdc_sleep_suspend();
    assert(!tb710fu_cdc_detached_park());
    duringPark=nullptr; tb710fu_cdc_sleep_resume();
    tb710fu_cdc_sleep_suspend(); assert(tb710fu_cdc_detached_park());
    assert(cdc_request_park(kCdcHost,1000));
    cdc_release_park(kCdcHost);
    assert(gCdcPark==(kCdcParked|kCdcSleep) && !tb710fu_cdc_detached_park());
    tb710fu_cdc_sleep_resume(); assert(!tb710fu_cdc_detached_park());
    auto cable=tb710fu_cdc_cable_generation();
    poll(); assert(cable==tb710fu_cdc_cable_generation());
    next.connected=1; poll();
    assert(!gUsbSession && tb710fu_cdc_cable_generation()==cable+1);
    next.active=true; poll(); poll();
    assert(gUsbSession && tb710fu_cdc_cable_generation()==cable+2);
    ++next.resets; poll();
    assert(gUsbSession==2 && tb710fu_cdc_cable_generation()==cable+3);
    next.active=false; poll(); poll(); // suspended, still connected
    assert(!gUsbSession && tb710fu_cdc_cable_generation()==cable+4);
    next.active=true; poll();
    assert(gUsbSession==3 && tb710fu_cdc_cable_generation()==cable+5);
    tb710fu_cdc_sleep_suspend();
    assert(!tb710fu_cdc_usb_session() && !tb710fu_cdc_detached_park());
    tb710fu_cdc_sleep_resume();
    next.active=false; next.connected=0; ++next.resets; poll();
    assert(!gUsbSession && tb710fu_cdc_cable_generation()==cable+6);
    next.failed=true; poll();
    assert(!gUsbSession && tb710fu_cdc_cable_generation()==cable+7);
    gCdcCableGeneration=UINT32_MAX;
    tb710fu_cdc_cable_event(); tb710fu_cdc_sleep_suspend();
    assert(!tb710fu_cdc_cable_generation() && !tb710fu_cdc_detached_park());
}
"""
        replay(code)

    def test_transport_invalidates_before_workloop(self):
        cdc = (PACKAGE / "Tb710fuUsbCdc/CdcXnu.c").read_text(encoding="utf8")
        power = (PACKAGE / "Tb710fuPower/Tb710fuBattery.cpp").read_text(encoding="utf8")
        code = r"""
#include <cassert>
#include <cstdint>
#include <QcomUcsi.h>
#include <Tb710fuBattmgr.h>
""" + cdc_model(cdc) + r"""
int native_battery_stats[16];
struct IOSimpleLock {};
void IOSimpleLockLock(IOSimpleLock *) {}
void IOSimpleLockUnlock(IOSimpleLock *) {}
struct IOInterruptEventSource {void interruptOccurred(void*,void*,int) {}};
struct Tb710fuBattery {
    enum {kMessage=64,kRing=4};
""" + part(power, "    IOInterruptEventSource *inbox =", "    bool wasUp =") + \
            part(power, "    static void linkState(", "    AppleSmartBatteryPack *pack =") + r"""
};
int main() {
    Tb710fuBattery b{};
    IOInterruptEventSource inbox;
    b.inbox=&inbox;
    b.linkState(&b,1);
    gCdcNeedsPark=1;
    tb710fu_cdc_sleep_suspend();
    assert(tb710fu_cdc_detached_park());
    auto send=[&](uint32_t owner,uint32_t op,uint32_t what){
        uint8_t wire[16]{};
        ucsi_put32(wire,owner); ucsi_put32(wire+4,2);
        ucsi_put32(wire+8,op); ucsi_put32(wire+12,what);
        b.linkReceive(&b,wire,sizeof(wire));
    };
    send(TB710FU_BATTMGR_OWNER,TB710FU_BATTMGR_OP_NOTIFICATION,0x80);
    assert(tb710fu_cdc_detached_park()); // ordinary battery notice
    send(QCOM_UCSI_OWNER,kUcsiOpNotify,0);
    assert(!tb710fu_cdc_detached_park());
    auto gen=tb710fu_cdc_cable_generation();
    send(QCOM_UCSI_OWNER,kUcsiOpNotify,0);
    send(TB710FU_BATTMGR_OWNER,TB710FU_BATTMGR_OP_NOTIFICATION,0x100u|TB710FU_BATTMGR_OP_USB_GET);
    assert(tb710fu_cdc_cable_generation()==gen+2 && b.ringCount==4);
    send(QCOM_UCSI_OWNER,kUcsiOpRead,0);
    assert(tb710fu_cdc_cable_generation()!=gen+2 && native_battery_stats[14]==1);
    gen=tb710fu_cdc_cable_generation();
    b.linkState(&b,0); b.linkState(&b,1);
    assert(tb710fu_cdc_cable_generation()!=gen && b.channelLost && !b.ringCount);
}
"""
        replay(code)

    def test_unplug_both_sides_of_park(self):
        cdc = (PACKAGE / "Tb710fuUsbCdc/CdcXnu.c").read_text(encoding="utf8")
        power = (PACKAGE / "Tb710fuPower/Tb710fuBattery.cpp").read_text(encoding="utf8")
        probe = (PACKAGE / "Tb710fuInput/Tb710fuInputProbe.cpp").read_text(encoding="utf8")
        self.assertIn("tb710fu_battery_offline_ticks, 0ull", part(power, "void invalidateInput()", "void publish()"))
        begin = part(power, "    void pump() {", "    void updateCdcHint()")
        self.assertIn("cycleCable = tb710fu_cdc_cable_generation();", begin)
        guarded = part(probe, 'extern "C" int tb710fu_lpm_unplugged(', "// Only immutable MMIO")
        for forbidden in ("IOLock", "mmio", "sleepDrainPower(", "tb710fu_battery_sleep_sample(",
                          "IOSleep", "tb710fu_lpm_cover_open("):
            self.assertNotIn(forbidden, guarded)
        code = r"""
#include <cassert>
#include <cstdint>
""" + cdc_model(cdc) + r"""
uint64_t ticksNow=100000000ULL, powerTicks;
uint64_t *powerPtr=&powerTicks;
uint32_t powerGen, *powerGenPtr=&powerGen;
#define tb710fu_battery_offline_ticks (*powerPtr)
#define tb710fu_battery_offline_generation (*powerGenPtr)
enum { BmInputOffline=1, BmUsbOnline=0 };
struct B { bool battery_power_valid=true,external=false,charging=false;
           int usb_input_status=BmInputOffline,current_ma=-127; bool usb_power_valid=false; } s;
struct M { bool usb_changed=false,usb_source=false; int value[1]={0}; } bm;
bool usbNotice=false, wasUp=true;
void update(bool usable=true,void (*duringSample)()=nullptr){
    const uint32_t cycleCable = tb710fu_cdc_cable_generation();
    if(duringSample) duringSample();
""" + part(power, "        const uint32_t cdcPhase =", "        if (bm.valid").split("\n", 1)[1] + \
            part(power, "            if (usable && s.battery_power_valid", "\n        }\n") + r"""
}
uint32_t gStandbyWill=0;
int32_t gCoverClosed=0;
bool cached=true;
int rawExternal=0, current=-127, readCount=0;
int cachedPower(uint32_t *seq,int32_t *out) {
    ++readCount;
    *seq=50;out[2]=current;out[3]=rawExternal;
    return cached;
}
auto tb710fu_battery_sleep_sample=&cachedPower;
auto suspendFn=&tb710fu_cdc_sleep_suspend;
auto observeFn=&tb710fu_cdc_sleep_observation;
auto origSession=&tb710fu_cdc_usb_session;
auto sessionFn=origSession;
auto origProof=&tb710fu_cdc_detached_park;
auto proof=origProof;
auto generation=&tb710fu_cdc_cable_generation;
#define tb710fu_cdc_sleep_suspend suspendFn
#define tb710fu_cdc_sleep_observation observeFn
#define tb710fu_cdc_usb_session sessionFn
#define tb710fu_cdc_detached_park proof
#define tb710fu_cdc_cable_generation generation
""" + part(probe, "volatile int32_t gCdcKeepInSleep =", "void sleepDrainEnd()") + guarded + r"""
void start(){
    tb710fu_cdc_sleep_resume(); ++gStandbyWill; sleepDrainBegin(); sleepDrainCdc();
}
int main(){
    gCdcNeedsPark=1;
    start(); assert(!tb710fu_lpm_unplugged());  // no valid power sample yet
    update(); start(); assert(tb710fu_lpm_unplugged());  // old ACK left hint false
    tb710fu_cdc_detached_hint(1); start(); assert(tb710fu_lpm_unplugged());
    int reads=readCount;
    ticksNow+=14ull*19200000; assert(tb710fu_lpm_unplugged() && readCount==reads);
    ticksNow+=76ull*19200000; assert(tb710fu_lpm_unplugged());
    ++ticksNow; assert(!tb710fu_lpm_unplugged());
    update(); assert(tb710fu_lpm_unplugged());
    --ticksNow; assert(!tb710fu_lpm_unplugged()); ++ticksNow;
    tb710fu_cdc_detached_hint(0); assert(tb710fu_lpm_unplugged());
    tb710fu_cdc_cable_event(); assert(!tb710fu_lpm_unplugged());
    tb710fu_cdc_cable_event(); assert(!tb710fu_lpm_unplugged()); // rapid replug
    start(); assert(!tb710fu_lpm_unplugged()); // stale battery generation
    update(true,tb710fu_cdc_cable_event);
    assert(!powerTicks); // never label a pre-event sample with a post-event generation
    start(); assert(!tb710fu_lpm_unplugged());
    update(); tb710fu_cdc_sleep_resume(); ++gStandbyWill; sleepDrainBegin();
    tb710fu_cdc_cable_event(); update(); sleepDrainCdc();
    assert(!tb710fu_lpm_unplugged()); // new sample cannot renew a stale WillSleep
    start(); assert(tb710fu_lpm_unplugged());
    gCoverClosed=-1; assert(!tb710fu_lpm_unplugged());
    gCoverClosed=1; assert(!tb710fu_lpm_unplugged()); gCoverClosed=0;
    ++gStandbyWill; assert(!tb710fu_lpm_unplugged());
    start(); gSleepDrain.pending=0; assert(!tb710fu_lpm_unplugged());
    start(); tb710fu_cdc_sleep_resume(); assert(!tb710fu_lpm_unplugged());
    rawExternal=1; start(); assert(!tb710fu_lpm_unplugged()); rawExternal=0;
    current=0; start(); assert(!tb710fu_lpm_unplugged()); current=-127;
    cached=false; start(); assert(!tb710fu_lpm_unplugged()); cached=true;
    dropped=true; start(); assert(!tb710fu_lpm_unplugged()); dropped=false;
    competing=true; start(); assert(!tb710fu_lpm_unplugged()); competing=false; cdc_release_park(kCdcHost);
    gCdcNeedsPark=0; start(); assert(!tb710fu_lpm_unplugged()); gCdcNeedsPark=1;
    gCdcWorkerStopped=1; start(); assert(!tb710fu_lpm_unplugged()); gCdcWorkerStopped=0;
    gCdcKeepInSleep=0; start(); assert(!tb710fu_lpm_unplugged()); gCdcKeepInSleep=2;
    gUsbSession=27; start(); assert(!tb710fu_lpm_unplugged());
    gUsbSession=0; ++gStandbyWill; sleepDrainBegin();
    sessionFn=[](){gUsbSession=42; return 0u;};
    sleepDrainCdc(); assert(!tb710fu_lpm_unplugged()); // enumerated just before park
    sessionFn=origSession;
    start(); assert(tb710fu_lpm_unplugged());
    gUsbSession=3; assert(!tb710fu_lpm_unplugged()); gUsbSession=0;
    gCdcPark|=kCdcHost; assert(!tb710fu_lpm_unplugged()); cdc_release_park(kCdcHost); start();
    s.external=true; update(); assert(!tb710fu_lpm_unplugged()); s.external=false;
    s.charging=true; update(); assert(!tb710fu_lpm_unplugged()); s.charging=false;
    s.current_ma=0; update(); assert(!tb710fu_lpm_unplugged()); s.current_ma=-127;
    s.usb_power_valid=true; update(); assert(!tb710fu_lpm_unplugged()); s.usb_power_valid=false;
    s.battery_power_valid=false; update(); assert(!tb710fu_lpm_unplugged()); s.battery_power_valid=true;
    bm.usb_changed=true; update(); assert(!tb710fu_lpm_unplugged()); bm.usb_changed=false;
    bm.usb_source=true; update(); assert(!tb710fu_lpm_unplugged()); bm.usb_source=false;
    bm.value[0]=1; update(); assert(!tb710fu_lpm_unplugged()); bm.value[0]=0;
    usbNotice=true; update(); assert(!tb710fu_lpm_unplugged()); usbNotice=false;
    wasUp=false; update(); assert(!tb710fu_lpm_unplugged()); wasUp=true;
    update(false); assert(!tb710fu_lpm_unplugged());
    update(); assert(tb710fu_lpm_unplugged());
    powerPtr=nullptr; assert(!tb710fu_lpm_unplugged()); powerPtr=&powerTicks;
    powerGenPtr=nullptr; assert(!tb710fu_lpm_unplugged()); powerGenPtr=&powerGen;
    auto generationFn=generation; generation=nullptr;
    assert(!tb710fu_lpm_unplugged()); start();
    generation=generationFn; assert(!tb710fu_lpm_unplugged()); start();
    assert(tb710fu_lpm_unplugged());
    proof=[](){int ok=origProof(); ++powerTicks; return ok;};
    assert(!tb710fu_lpm_unplugged()); --powerTicks;
    proof=[](){int ok=origProof(); tb710fu_cdc_cable_event(); return ok;};
    assert(!tb710fu_lpm_unplugged()); // edge after the CDC read, before final arm
    proof=origProof; update(); start(); assert(tb710fu_lpm_unplugged());
    proof=nullptr; assert(!tb710fu_lpm_unplugged());
    return 0;
}
"""
        for var in ("now", "ticks"):
            insn = r'__asm__ volatile("isb\n\tmrs %0, cntvct_el0" : "=r"(' + var + '));'
            self.assertIn(insn, code)
            code = code.replace(insn, var+"=ticksNow;")
        replay(code)

    def test_camera_lease(self):
        cam = (PACKAGE / "Tb710fuCamera/Tb710fuCamera.cpp").read_text(encoding="utf8")
        for fn in ("static bool bringUpSubsysForProbe()", "static int32_t runCaptureTest(",
                   "static int streamOpenLocked("):
            body = part(cam, fn, "\n}")
            self.assertLess(body.index("CameraMmUse mm;"), body.index("ensureSubsysReady()"))
            self.assertLess(body.index("if (!mm.owns)"), body.index("ensureSubsysReady()"))
        self.assertEqual(cam.count("ensureSubsysReady()"), 4)
        start = part(cam, "static int streamOpenLocked(", "static int streamGrabLocked(")
        self.assertLess(start.index("kernel_thread_start("), start.index("mm.giveToCaptureThread()"))
        worker = part(cam, "static void streamCaptureLoop(", "static bool bringUpSubsysForProbe()")
        self.assertLess(worker.index("stopCaptureHardware(rear)"), worker.index("&gMmOwner, MmFree"))
        code = r"""
#include <cstdint>
#include <cassert>
struct { bool streamThreadExited=true,subsysMapped=true,clocksInit=true; int stopRc=0; } gCam;
""" + part(cam, "enum : uint32_t { MmFree", "enum : uint32_t { kCameraIdle") + \
            part(cam, 'extern "C" void tb710fu_lpm_mm_release(', 'extern "C" void tb710fu_camera_start(') + r"""
int main(){
    assert(!tb710fu_lpm_mm_idle() && !tb710fu_lpm_mm_hold());
    gMmStopped=true;
    assert(tb710fu_lpm_mm_hold() && tb710fu_lpm_mm_idle());
    { CameraMmUse camera; assert(!camera.owns); }
    assert(!tb710fu_lpm_mm_hold() && tb710fu_lpm_mm_idle());
    tb710fu_lpm_mm_release(); tb710fu_lpm_mm_release();
    assert(!tb710fu_lpm_mm_idle());
    { CameraMmUse shot; assert(shot.owns && !tb710fu_lpm_mm_hold());
      tb710fu_lpm_mm_release(); assert(!tb710fu_lpm_mm_hold()); }
    { CameraMmUse stream; assert(stream.owns);
      gCam.streamThreadExited=false; stream.giveToCaptureThread(); }
    assert(!tb710fu_lpm_mm_hold()); tb710fu_lpm_mm_release(); assert(gMmOwner==MmCamera);
    gMmOwner=MmFree;
    assert(!tb710fu_lpm_mm_hold()); gCam.streamThreadExited=true;
    gCam.stopRc=1; assert(!tb710fu_lpm_mm_hold()); gCam.stopRc=0;
    gMmStopped=false; assert(!tb710fu_lpm_mm_hold());
    gMmStopped=true; assert(tb710fu_lpm_mm_hold());
    assert(tb710fu_lpm_mm_mxc_prepare() && !gCam.clocksInit);
    tb710fu_lpm_mm_release(); assert(!tb710fu_lpm_mm_mxc_prepare());
}
"""
        replay(code)


if __name__ == "__main__":
    unittest.main()
