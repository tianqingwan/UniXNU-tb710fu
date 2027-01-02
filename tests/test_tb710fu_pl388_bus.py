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
                        "-", "-o", str(exe)], input=code, text=True, check=True)
        subprocess.run([str(exe)], check=True, timeout=8)


class BusGuards(unittest.TestCase):
    def test_unplug_both_sides_of_park(self):
        cdc = (PACKAGE / "Tb710fuUsbCdc/CdcXnu.c").read_text(encoding="utf8")
        power = (PACKAGE / "Tb710fuPower/Tb710fuBattery.cpp").read_text(encoding="utf8")
        probe = (PACKAGE / "Tb710fuInput/Tb710fuInputProbe.cpp").read_text(encoding="utf8")
        self.assertIn("tb710fu_battery_offline_ticks, 0ull", part(power, "void invalidateInput()", "void publish()"))
        self.assertIn("gCdcParkCable, 0u", part(cdc, "static int cdc_request_park(", "static void cdc_release_park("))
        self.assertIn("gCdcParkCable, 0u", part(cdc, "if (++session == 0u)", "if (gCdc.controller.failed"))
        guarded = part(probe, 'extern "C" int tb710fu_lpm_unplugged(', "// Only immutable MMIO")
        for forbidden in ("IOLock", "mmio", "sleepDrainPower(", "tb710fu_battery_sleep_sample(",
                          "IOSleep", "tb710fu_lpm_cover_open("):
            self.assertNotIn(forbidden, guarded)
        code = r"""
#include <cassert>
#include <cstdint>
uint64_t ticksNow=100000000ULL, powerTicks;
uint64_t *powerPtr=&powerTicks;
#define tb710fu_battery_offline_ticks (*powerPtr)
enum { BmInputOffline=1, BmUsbOnline=0 };
struct B { bool battery_power_valid=true,external=false,charging=false;
           int usb_input_status=BmInputOffline; } s;
struct M { bool usb_changed=false,usb_source=false; int value[1]={0}; } bm;
bool usbNotice=false, wasUp=true;
void update(bool usable=true){
""" + part(power, "        const uint32_t cdcPhase =", "        if (bm.valid").split("\n", 1)[1] + \
            part(power, "            if (usable && s.battery_power_valid", "        }\n        const bool presentKnown") + r"""
}
static unsigned gUsbSession, gCdcCableEpoch, gCdcParkCable, gCdcNeedsPark=1,
    gCdcSleepResult, gCdcWorkerStopped, gCdcPark, gCdcPollChannel;
enum { kCdcHost=1u, kCdcSleep=2u, kCdcParked=4u };
typedef void* event_t;
void thread_wakeup(event_t) {}
bool dropped=false, competing=false;
int cdc_request_park(unsigned owner,unsigned timeout) {
    assert(owner==kCdcSleep && timeout==200);
    gUsbSession=0;  // The real worker clears the session BEFORE confirming park.
    gCdcPark|=owner | (dropped?0u:unsigned(kCdcParked)) | (competing?unsigned(kCdcHost):0u);
    return !dropped;
}
void cdc_release_park(unsigned){gCdcPark=0;}
""" + part(cdc, 'void tb710fu_cdc_detached_hint(', 'uint32_t tb710fu_cdc_poll_status(') + \
            part(cdc, 'uint32_t tb710fu_cdc_usb_session(', 'static int cdc_prepare_worker(') + \
            part(cdc, 'void tb710fu_cdc_sleep_suspend(', 'int tb710fu_cdc_smmu_settled(') + r"""
uint32_t gStandbyWill=0;
int32_t gCoverClosed=0;
bool cached=true;
int rawExternal=0, readCount=0;
int cachedPower(uint32_t *seq,int32_t *out) {
    ++readCount;
    *seq=50;out[3]=rawExternal;
    return cached;
}
auto tb710fu_battery_sleep_sample=&cachedPower;
auto suspendFn=&tb710fu_cdc_sleep_suspend;
auto observeFn=&tb710fu_cdc_sleep_observation;
auto origSession=&tb710fu_cdc_usb_session;
auto sessionFn=origSession;
auto proof=&tb710fu_cdc_detached_park;
#define tb710fu_cdc_sleep_suspend suspendFn
#define tb710fu_cdc_sleep_observation observeFn
#define tb710fu_cdc_usb_session sessionFn
#define tb710fu_cdc_detached_park proof
""" + part(probe, "volatile int32_t gCdcKeepInSleep =", "void sleepDrainEnd()") + guarded + r"""
void start(){
    tb710fu_cdc_sleep_resume(); ++gStandbyWill; sleepDrainBegin(); sleepDrainCdc();
}
int main(){
    update(); start(); assert(!tb710fu_lpm_unplugged());  // no UCSI proof yet
    tb710fu_cdc_detached_hint(1); start(); assert(tb710fu_lpm_unplugged());
    int reads=readCount;
    ticksNow+=14ull*19200000; assert(tb710fu_lpm_unplugged() && readCount==reads);
    ticksNow+=76ull*19200000; assert(tb710fu_lpm_unplugged());
    ++ticksNow; assert(!tb710fu_lpm_unplugged());
    update(); assert(tb710fu_lpm_unplugged());
    --ticksNow; assert(!tb710fu_lpm_unplugged()); ++ticksNow;
    tb710fu_cdc_detached_hint(0); assert(!tb710fu_lpm_unplugged());
    tb710fu_cdc_detached_hint(1); assert(!tb710fu_lpm_unplugged()); // rapid replug
    start(); assert(tb710fu_lpm_unplugged());
    gCoverClosed=-1; assert(!tb710fu_lpm_unplugged());
    gCoverClosed=1; assert(!tb710fu_lpm_unplugged()); gCoverClosed=0;
    ++gStandbyWill; assert(!tb710fu_lpm_unplugged());
    start(); gSleepDrain.pending=0; assert(!tb710fu_lpm_unplugged());
    start(); tb710fu_cdc_sleep_resume(); assert(!tb710fu_lpm_unplugged());
    rawExternal=1; start(); assert(!tb710fu_lpm_unplugged()); rawExternal=0;
    cached=false; start(); assert(!tb710fu_lpm_unplugged()); cached=true;
    dropped=true; start(); assert(!tb710fu_lpm_unplugged()); dropped=false;
    competing=true; start(); assert(!tb710fu_lpm_unplugged()); competing=false;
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
    gCdcPark|=kCdcHost; assert(!tb710fu_lpm_unplugged()); start();
    s.external=true; update(); assert(!tb710fu_lpm_unplugged()); s.external=false;
    s.charging=true; update(); assert(!tb710fu_lpm_unplugged()); s.charging=false;
    s.battery_power_valid=false; update(); assert(!tb710fu_lpm_unplugged()); s.battery_power_valid=true;
    bm.usb_changed=true; update(); assert(!tb710fu_lpm_unplugged()); bm.usb_changed=false;
    bm.usb_source=true; update(); assert(!tb710fu_lpm_unplugged()); bm.usb_source=false;
    bm.value[0]=1; update(); assert(!tb710fu_lpm_unplugged()); bm.value[0]=0;
    usbNotice=true; update(); assert(!tb710fu_lpm_unplugged()); usbNotice=false;
    update(false); assert(!tb710fu_lpm_unplugged());
    update(); assert(tb710fu_lpm_unplugged());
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
struct { bool streamThreadExited=true; int stopRc=0; } gCam;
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
    gMmStopped=true; assert(tb710fu_lpm_mm_hold()); tb710fu_lpm_mm_release();
}
"""
        replay(code)


if __name__ == "__main__":
    unittest.main()
