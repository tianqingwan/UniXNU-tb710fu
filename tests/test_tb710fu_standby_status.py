"""Replay standby timing and display recovery with simulated board I/O."""
from pathlib import Path
import os
import shlex
import subprocess
import tempfile
import unittest

BOARD = Path(__file__).resolve().parents[1] / "package/Tb710fuInput"


def part(name, start, end):
    body = (BOARD / name).read_text(encoding="utf8")
    pos = body.index(start)
    return body[pos:body.index(end, pos)]


class StandbyStatus(unittest.TestCase):
    def test_panel_time_and_invalid_samples(self):
        source = r"""
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <assert.h>

static uint64_t ticks;
static bool busy, locked, panelOff, gBlEnabled;
static int gBlLastResult, gNoSleepEnabled, gStandbyFail;
static uint32_t gBlPowerGen, gKeepChanges, tb710fu_wake_ready;
static uint32_t gStandbyRequests, gStandbyWill, gStandbyCancelled, gStandbyRestored, gStandbyPowered;
static struct { uint32_t entries, phase, last_reason; } armcpu_sleep_stats;
struct IOLock {} lock;
static IOLock *ensure_bl_lock() { return &lock; }
static bool IOLockTryLock(IOLock *) { assert(!locked); locked = !busy; return locked; }
static void IOLockUnlock(IOLock *) { assert(locked); locked = false; }
static uint64_t mach_absolute_time() { return ticks; }
static bool tb710fu_backlight_is_off() { assert(locked); return panelOff; }
static void absolutetime_to_nanoseconds(uint64_t t, uint64_t *ns) { *ns = 500000 * t; }
"""
        source += part("Tb710fuBacklightPm.cpp", "static uint64_t gBlDarkStart",
                       'static bool changeBacklightPower(')
        source += part("Tb710fuInputProbe.cpp", 'extern "C" int tb710fu_no_sleep_get(void)\n{',
                       'extern "C" bool tb710fu_touch_has_fw(void)')
        source += r"""
int main() {
    char text[448];
    auto read = [&]() { auto n = tb710fu_standby_status(text, sizeof(text)); assert(!locked); return n; };
    assert(!read());
    gBlEnabled = true;
    busy = true;
    assert(!read());
    busy = false;
    ticks = 100;
    assert(read());
    assert(strstr(text, "v=1 off=0 edges=0 awake_ms=50 dark_ms=0 "));
    accountPanelEdge(false); panelOff = true;
    ticks = 150;
    assert(read() && strstr(text, "off=1 edges=1 awake_ms=75 dark_ms=25 "));
    assert(read() && strstr(text, "dark_ms=25 "));
    ticks = 99;
    assert(!read());
    ticks = 160;
    accountPanelEdge(true); panelOff = false;
    ticks = 220;
    gBlLastResult = -1;
    assert(!read());
    gBlLastResult = 0;
    ++gBlFailures;
    tb710fu_no_sleep_set(1);
    tb710fu_no_sleep_set(2);
    assert(!tb710fu_standby_status(nullptr, sizeof(text)));
    assert(!tb710fu_standby_status(text, 12));
    assert(read() && strstr(text, "dark_ms=30 failures=1 keep=1 keep_changes=1 "));
    accountPanelEdge(false); panelOff = true;
    ticks = 242;
    tb710fu_no_sleep_set(0);
    armcpu_sleep_stats.entries = 3;
    gStandbyRestored = 2;
    assert(read() && strstr(text, "off=1 edges=3 awake_ms=121 dark_ms=41 failures=1 keep=0 keep_changes=2 "));
    assert(strstr(text, "entries=3 restores=2 powered=0 "));
    const auto length = read();
    assert(length == strlen(text));
}
"""
        self.compile_and_run(source)

    def test_display_ack_and_scanout_both_required(self):
        source = r"""
#include <cassert>
#include <cstdint>
#include <cstdio>
#include "../GopPanelPower.h"
using IOLock = int;
IOLock lockWord;
bool held, quiet, withFirmware, canStart, canAck, failStop;
unsigned stops, starts, acks, pauses;
#include "../GopSleepRecovery.h"
Tb710fuPanelPower gPanelPower{};
TbGopSleep::Cycle gDisplayCycle{};
unsigned gDisplayPrepared, gDisplayReady = 1;
IOLock *tb710fuPanelLock() { return &lockWord; }
void IOLockLock(IOLock *) { assert(!held); held = true; }
void IOLockUnlock(IOLock *) { assert(held); held = false; }
void tb710fu_vblank_switch_quiet(bool on) { assert(held && on != quiet); quiet = on; }
bool (*tb710fu_touch_has_fw)() = [] { return withFirmware; };
void IOSleep(unsigned ms) { assert(ms == 2 && held); ++pauses; }
unsigned dsiSendShortDcsPair(uint8_t cmd, TbGopSleep::Dcs &dcs) {
    assert(held && quiet);
    if (cmd == 0x28) { dcs.ack = 3; return 1; }
    assert(cmd == 0x29);
    ++acks;
    dcs.ack = canAck ? 3 : 1;
    return canAck ? 1 : 5;
}
constexpr unsigned kIntfBlockBase[2]={0,16}, kIntfTeOffset=0, kIntfStatusOffset=4, kIntfFrameCounter[2]={8,24};
unsigned scan[8]={5,1,0,0,9,1,0,0};
volatile unsigned *scanoutCtl(){return scan;}
unsigned scanoutWord(volatile unsigned *p, unsigned offset){assert(held);return p[offset/4u];}
void IODelay(unsigned us) {
    assert(held && quiet);
    if (us == 25000) {
        if (scan[0] & 1) ++starts;
        else ++stops;
    }
    for (unsigned i=0;i<8;i+=4) {
        scan[i+1] = scan[i] & 1;
        if (us == 25000 && ((canStart && scan[i+1]) || (failStop && !scan[i+1]))) ++scan[i+2];
    }
}
"""
        source += part("../GopDisplaySupport.cpp", "namespace {\nstruct SleepDisplayIo {",
                       'extern "C" bool tb710fu_touch_has_fw(').replace('__asm__ volatile("dsb sy" ::: "memory");', '')
        source += part("../GopDisplaySupport.cpp", 'extern "C" int tb710fu_gop_sleep_ready(',
                       '/* Lenovo TB710FU NT36532 HFP-DFPS')
        source += r"""
int main() {
    bool ready = false;
    tb710fu_gop_sleep_suspend(); // no firmware, no DCS/INTF stop
    assert(tb710fu_gop_sleep_resume() && !stops && !acks);
    assert(gDisplayCycle.degraded && gDisplayReady == 2 && !gDisplayPrepared);
    // A fresh boot with working touch firmware.
    gDisplayCycle = {}; gDisplayReady = 1;
    assert(!tb710fu_gop_scanout_stops());
    withFirmware = true;
    tb710fu_gop_sleep_suspend();
    tb710fu_gop_sleep_suspend();
    assert(tb710fu_gop_scanout_stops() == 1);
    assert(!tb710fu_gop_retry_on_power(&ready) && quiet);
    canAck = true;
    assert(!tb710fu_gop_sleep_resume() && quiet && starts == 1 && !acks);
    assert(!tb710fu_gop_retry_on_power(&ready) && quiet);
    assert(!tb710fu_gop_sleep_resume() && !quiet && starts == 3 && acks == 1);
    assert(!gDisplayReady && !gDisplayPrepared && !gPanelPower.canSwitch());
    tb710fu_gop_sleep_suspend(); // preserve unresolved timing engines
    assert(stops == 1 && quiet && !gDisplayPrepared && !tb710fu_gop_retry_on_power(&ready));
    canStart = true;
    canAck = false;
    assert(!tb710fu_gop_sleep_resume() && !quiet && starts == 4 && acks == 4 && pauses == 2);
    assert(tb710fu_gop_retry_on_power(&ready) && !ready && !held && acks == 7);
    canAck = true;
    assert(tb710fu_gop_retry_on_power(&ready) && ready && acks == 8);
    assert(!tb710fu_gop_retry_on_power(&ready) && !quiet && !held && starts == 6);
    assert(tb710fu_gop_sleep_resume() && acks == 8); // second resume source
    assert(gDisplayReady == 2 && !gDisplayPrepared && gDisplayCycle.degraded);
    assert(gDisplayCycle.faults & TbGopSleep::StartFailed);
    assert(tb710fu_gop_scanout_stops() == 1);
    // Fresh starts isolate the two terminal failures from the next sleep.
    gDisplayCycle = {}; gDisplayReady = 1;
    scan[1] = 0;
    tb710fu_gop_sleep_suspend();
    assert(gDisplayCycle.faults & TbGopSleep::BadPair);
    assert(tb710fu_gop_sleep_resume() && tb710fu_gop_scanout_stops() == 1);
    gDisplayCycle = {}; gDisplayReady = 1;
    scan[1] = 1; failStop = true;
    tb710fu_gop_sleep_suspend();
    assert(gDisplayCycle.faults & TbGopSleep::StopFailed);
    assert(tb710fu_gop_sleep_resume() && tb710fu_gop_scanout_stops() == 1);
    gDisplayCycle = {}; gDisplayReady = 1;
    failStop = false;
    tb710fu_gop_sleep_suspend();
    assert(tb710fu_gop_sleep_resume() && tb710fu_gop_scanout_stops() == 2);
}
"""
        self.compile_and_run(source)

    def test_power_notices_with_and_without_a_board_restore(self):
        source = r"""
#include <cassert>
#include <cstdint>
#include <cstring>
#include "Tb710fuStandby.h"
using IOLock = int;
IOLock lockWord;
IOLock displayLock;
bool displayHeld;
IOLock fwGate, *gTouchFwLock = &fwGate;
unsigned drains;
bool locked, fail, gBlProbed = true, gBlEnabled = true, gAutoJumpNext;
bool closed, panelReady = true, scanout = true;
uint32_t gBlPowerGen, gBlPanelOff, native_legacy_panel_off, gBlSleeps, gBlWakes;
uint32_t gBlNativeOwnsOff, gBlNativeSuppressedLogged, gBlNativeZero;
int gBlLastResult;
enum { kOpPowerOn, kOpPowerOff, kOpProbe };
IOLock *ensure_bl_lock() { return &lockWord; }
void IOLockLock(IOLock *p) {
    if (p == &displayLock) { assert(!displayHeld && !locked); displayHeld = true; }
    else if (p == gTouchFwLock) { assert(!locked); ++drains; locked = true; }
    else { assert(p == &lockWord && !locked); locked = true; }
}
void IOLockUnlock(IOLock *p) {
    if (p == &displayLock) { assert(displayHeld && !locked); displayHeld = false; }
    else { assert((p == &lockWord || p == gTouchFwLock) && locked); locked = false; }
}
int run_backlight_op(int op, unsigned) {
    assert(locked && (op != kOpPowerOn || scanout));
    return fail ? -1 : 0;
}
void PE_parse_boot_argn(const char *, int *, unsigned) { assert(false); }
#define BL_LOG(...) ((void)0)
uint64_t mach_absolute_time() { return 5; }
void tb710fu_interaction_started(uint64_t) { assert(!locked); }
void notifyPanelChange() { assert(!locked); }
uint64_t tb710fu_pen_sleep_token() { return 0; }
void tb710fu_pen_sleep_relit(uint64_t) { assert(!locked); }

using IOReturn = int;
using natural_t = unsigned;
using vm_size_t = unsigned;
enum { kIOReturnSuccess, kIOMessageSystemWillSleep, kIOMessageSystemWillNotSleep,
       kIOMessageSystemWillPowerOn, kIOMessageSystemHasPoweredOn, ArmcpuWakeSource, ArmcpuWakeTimer, ArmcpuWakePowerdown };
struct IOService {
    static IOService *getPMRootDomain() { static IOService root; return &root; }
    unsigned claims = 0, active = 0;
    const char *why = "";
    void claimSystemWakeEvent(IOService *, unsigned, const char *s) { ++claims; why = s; }
    void requestUserActive(void *, const char *) { assert(!displayHeld && !locked); ++active; }
};
uint32_t gStandbyWill, gStandbyRestored, gStandbyCancelled, gStandbyPowered;
uint32_t gWakeByPower, gWakeByCover, gPogoPadEpoch, gPogoLedResyncPending;
uint32_t gCdcKeepInSleep, reports;
uint32_t gKeyResume, timerReleases, gKeyPowerPresses, gKeyWakes, gNoSleepEnabled, tb710fu_wake_ready = 1;
enum { TB710FU_KEY_SAMPLE_POWER = 1 };
struct { unsigned pending; } gSleepDrain;
struct { unsigned last_reason; } armcpu_sleep_stats;
Tb710fuWakeCycle gWakeCycle{};
Tb710fuEntryKey gEntryKey{};
Tb710fuTouchResume gTouchResume{};
unsigned gTouchCancelResume, touchWakes;
using event_t = void *;
void thread_wakeup(event_t e) { assert(e == &gTouchResume && scanout); ++touchWakes; }
bool gTorchBoardRestored;
void (*tb710fu_lpm_exit_masked)();
void *gKeysDevice;
int tb710fu_lpm_cover_open() { return !closed; }
int tb710fu_gop_sleep_ready() { return scanout; }
namespace BoardTrace { void finish() {} }
void tb710fu_cpu_sleep_cancel() {}
void tb710fu_lpm_complete(bool) {}
void (*tb710fu_lpm_devices_finish)();
void (*tb710fu_gop_sleep_suspend)() = [] {
    assert(!locked && drains == gStandbyWill && gTouchResume.parked(gTouchResume.ticket()));
    scanout = false;
};
bool (*tb710fu_gop_sleep_resume)() = [] { return scanout = panelReady; };
bool (*tb710fu_gop_retry_on_power)(bool *) = [](bool *ready) {
    if (scanout) return false;
    *ready = scanout = panelReady;
    return true;
};
void (*tb710fu_cdc_sleep_suspend)(), (*tb710fu_cdc_sleep_resume)();
void (*tb710fu_a750_sleep_prepare)(), (*tb710fu_a750_sleep_resume)();
void (*tb710fu_audio_sleep_suspend)(), (*tb710fu_audio_sleep_resume)();
void (*tb710fu_cpu_sleep_prepare)(), (*tb710fu_cpu_sleep_resume)(), (*tb710fu_lpm_before_sleep)(), (*tb710fu_lpm_notice_done)();
void (*tb710fu_lpm_after_wake)() = [] { ++timerReleases; };
unsigned (*tb710fu_cdc_usb_session)();
void kbd_set_sleeping(bool) {}
void torchPark(bool) {}
void torchResume() {}
void tb710fu_pen_pairing_set(int) {}
void tb710fu_pen_dock_suspend(int) {}
struct Tb710fuPenSleep { enum End { Waking, Cancelled }; };
void beginPenSleep() {}
void endPenSleep(Tb710fuPenSleep::End) {}
void sleepDrainCdc() {} void sleepDrainBegin() { gSleepDrain.pending = 1; }
void reportStandbyResume(bool, bool) { ++reports; gSleepDrain.pending = 0; }
#define TB710FU_LOG(...) ((void)0)
"""
        source += part("Tb710fuBacklightPm.cpp", "static uint64_t gBlDarkStart",
                       'extern "C" int tb710fu_backlight_snapshot(')
        source += part("Tb710fuBacklightPm.cpp", "static bool changeBacklightPower(",
                       'extern "C" int tb710fu_backlight_set_level(')
        source += part("Tb710fuInputProbe.cpp", "void restoreStandby()\n{", "volatile int32_t gCdcKeepInSleep")
        source += part("Tb710fuInputProbe.cpp", "uint32_t gDisplayFault;", "Region gFlashCh;")
        source += part("Tb710fuInputProbe.cpp", "IOLock *gSleepDisplayLock;", "int32_t gStandbyFail")
        source += r"""
int main() {
    gSleepDisplayLock = &displayLock;
    auto *root = IOService::getPMRootDomain();
    auto send = [](unsigned m) { assert(standbyNotice(nullptr, nullptr, m, nullptr, nullptr, 0) == 0); };
    auto begin = [&] { send(kIOMessageSystemWillSleep); };
    auto abort = [&] { send(kIOMessageSystemWillNotSleep); };
    auto finish = [&] {
        send(kIOMessageSystemWillPowerOn);
        send(kIOMessageSystemHasPoweredOn);
    };
    uint64_t pwrSleepDeadlineNs = 1, sysSleepDeadlineNs = 1, pwrDownNs = 1, holdUntilNs = 1;
    uint64_t wakePromoteRetryNs = 1, now = 0;
    const char *wakePromoteReason = "HallCover";
    bool pwrSwallowed = false;
    uint32_t lastSleepNotice = 0, prevStable = 1;
    auto sample = [&](uint32_t rising, uint32_t falling) {
        now += 50000000u;
"""
        source += part("Tb710fuInputProbe.cpp", "const uint32_t notice = __atomic_load_n(&gStandbyWill",
                       "const uint32_t resumeCycle =")
        source += part("Tb710fuInputProbe.cpp", "if (rising & TB710FU_KEY_SAMPLE_POWER)",
                       "uint8_t hidSample = cur;")
        source += r"""
        prevStable = rising;
    };
    begin();
    sample(0, 1); // release of the key that initiated sleep
    assert(!pwrSleepDeadlineNs && !sysSleepDeadlineNs && !holdUntilNs);
    assert(!wakePromoteRetryNs && !wakePromoteReason);
    restoreStandby();
    assert(drains == 1);
    assert(!touchWakes && gTouchResume.parked(gTouchResume.ticket()));
    gWakeByPower = 1;
    armcpu_sleep_stats.last_reason = ArmcpuWakeSource;
    finish();
    assert(touchWakes == 1 && !gTouchCancelResume && gTouchResume.consume(gTouchResume.ticket()));
    assert(root->claims == 1 && root->active == 1 && reports == 1 && !tb710fu_backlight_is_off());
    assert(!strcmp(root->why, "TB710FU power key"));
    begin(); begin();
    assert(!gKeyResume && timerReleases == 1);
    assert(gWakeCycle.ownsOff && tb710fu_backlight_is_off());
    finish(); // stale PON and ArmCpu wake reason, no second board restore
    assert(touchWakes == 2 && gTouchCancelResume == 1 && gTouchResume.consume(gTouchResume.ticket()));
    assert(!tb710fu_backlight_is_off() && !gSleepDrain.pending);
    assert(root->claims == 1 && root->active == 1 && reports == 1);
    assert(tb710fu_backlight_power(false));
    finish(); // duplicate message
    assert(tb710fu_backlight_is_off() && touchWakes == 2);
    begin(); abort();
    assert(tb710fu_backlight_is_off()); // already off on entry
    assert(touchWakes == 3 && gTouchCancelResume == 2);
    begin();
    sample(1, 0);
    assert(pwrSwallowed && tb710fu_backlight_is_off());
    begin();
    abort();
    assert(!tb710fu_backlight_is_off() && !gEntryKey.press());
    sample(0, 1);
    assert(!pwrSleepDeadlineNs);
    begin();
    scanout = true;
    assert(tb710fu_backlight_power(true) && tb710fu_backlight_power(false));
    abort();
    assert(tb710fu_backlight_is_off()); // a newer owner blanked the panel
    assert(tb710fu_backlight_power(true));
    begin();
    closed = true;
    abort();
    assert(tb710fu_backlight_is_off());
    closed = false;
    assert(tb710fu_backlight_power(true));
    fail = true;
    begin();
    assert(!gWakeCycle.ownsOff && !tb710fu_backlight_is_off() && gDisplayFault);
    abort();
    fail = false;
    begin();
    abort();
    assert(!tb710fu_backlight_is_off());
    begin();
    panelReady = false;
    finish();
    const auto beforeRetry = touchWakes;
    assert(tb710fu_backlight_is_off() && !locked && !gWakeCycle.pending);
    sample(1, 0);
    sample(0, 1);
    assert(tb710fu_backlight_is_off() && !pwrSleepDeadlineNs);
    assert(touchWakes == beforeRetry && gTouchResume.parked(gTouchResume.ticket()));
    panelReady = true;
    sample(1, 0);
    sample(0, 1);
    assert(!tb710fu_backlight_is_off() && !pwrSleepDeadlineNs);
    assert(touchWakes == beforeRetry + 1 && gTouchResume.consume(gTouchResume.ticket()));
    sample(1, 0);
    sample(0, 1);
    assert(pwrSleepDeadlineNs > now); // ordinary short press after a successful retry
    assert(touchWakes == beforeRetry + 1);
}
"""
        self.compile_and_run(source)

    def test_touch_check_reuses_resume_and_rejects_a_stale_settle(self):
        source = r"""
#include <cassert>
#include <cstring>
#include "Tb710fuStandby.h"
#include "Tb710fuNvt.h"
Tb710fuTouchResume gTouchResume{};
bool gStop, dark, darkAtSettle, parkAtRead, parkAtPrefix;
struct Chip { unsigned event_buf; } gChip{TB710FU_NVT_EVENT_BUF};
unsigned reads, reloads, goodBuffer, stops, handledStops;
bool fwBlocked, gTouchFwLock = true, gTouchFw, gTouchFwBytes;
struct TouchBusGuard { TouchBusGuard() {} ~TouchBusGuard() {} };
struct { unsigned stops, info, prefix; } gTouchWake;
uint32_t (*tb710fu_gop_scanout_stops)() = [] { return stops; };
bool tb710fu_backlight_is_off() { return dark; }
void IOSleep(unsigned ms) { assert(ms == 35); dark = darkAtSettle; }
int tb710fu_nvt_read_fw_info(Chip *, unsigned buf, tb710fu_nvt_fw_info *) {
    ++reads;
    if (parkAtRead) gTouchResume.park(false);
    return goodBuffer == buf ? TB710FU_NVT_OK : -1;
}
int tb710fu_nvt_read(Chip *, unsigned, uint8_t *, size_t) {
    if (parkAtPrefix) gTouchResume.park(false);
    return TB710FU_NVT_OK;
}
tb710fu_nvt_prefix tb710fu_nvt_prefix_kind(const uint8_t *, size_t) { return TB710FU_NVT_ZERO; }
"""
        source += part("Tb710fuInputProbe.cpp", "enum class TouchRepair", "// Only the touch worker issues SPI")
        source += r"""
TouchRepair lastCause;
bool recoverTouchController(uint32_t ticket, TouchRepair cause) {
    if (!touchCycleLit(ticket) || !gTouchResume.consume(ticket)) return false;
    ++reloads;
    lastCause = cause;
    return true;
}
bool run() {
    const auto touchTicket = gTouchResume.ticket();
    do {
        if (gTouchResume.phase(touchTicket) == Tb710fuTouchResume::Pending) {
"""
        source += part("Tb710fuInputProbe.cpp", "// Allow NT36532 TDDI clocks", "        if (fwBlocked) {\n            // Partial SRAM")
        source += r"""
        return true;
    } while (false);
    return false;
}
int main() {
    gTouchResume.park(false);
    assert(gTouchResume.ready(gTouchResume.ticket()));
    darkAtSettle = true;
    assert(!run() && !reads);
    darkAtSettle = false;
    goodBuffer = TB710FU_NVT_EVENT_BUF_E;
    assert(run() && reads == 2 && !reloads && gChip.event_buf == goodBuffer);
    assert(run() && reads == 2);
    gTouchResume.park(true);
    assert(gTouchResume.ready(gTouchResume.ticket()));
    goodBuffer = 0;
    parkAtRead = true;
    assert(!run() && reads == 3 && !reloads && gTouchResume.parked(gTouchResume.ticket()));
    parkAtRead = false;
    assert(gTouchResume.ready(gTouchResume.ticket()));
    assert(!run() && reloads == 1 && lastCause == TouchRepair::MissingInfo);
    assert(run() && reloads == 1);
    goodBuffer = gChip.event_buf;
    gTouchFw = gTouchFwBytes = true;
    gTouchResume.park(true);
    assert(gTouchResume.ready(gTouchResume.ticket()));
    ++stops;
    parkAtPrefix = true;
    assert(!run() && reloads == 1 && !handledStops);
    parkAtPrefix = false;
    assert(gTouchResume.ready(gTouchResume.ticket()));
    assert(!run() && reloads == 2 && lastCause == TouchRepair::AfterScanout);
    assert(gTouchWake.stops == 1 && gTouchWake.info == 1 && gTouchWake.prefix == TB710FU_NVT_ZERO);
    assert(run() && reloads == 2);
    gTouchResume.park(false);
    assert(gTouchResume.ready(gTouchResume.ticket()));
    assert(run() && reloads == 2); // no further stop
    gTouchFw = gTouchFwBytes = false;
    ++stops;
    gTouchResume.park(true);
    assert(gTouchResume.ready(gTouchResume.ticket()));
    assert(run() && reloads == 2); // healthy controller without an image
}
"""
        self.compile_and_run(source)

    def compile_and_run(self, source):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "standby.cpp"
            exe = path.with_suffix(".exe" if os.name == "nt" else ".out")
            path.write_text(source, encoding="utf8")
            cmd = shlex.split(os.getenv("CXX", "c++")) + shlex.split(os.getenv("CXXFLAGS", ""))
            subprocess.run([*cmd, "-std=c++17", "-I", str(BOARD), str(path), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)


if __name__ == "__main__":
    unittest.main()
