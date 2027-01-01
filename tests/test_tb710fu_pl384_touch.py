# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Run the real NT36532 recovery transaction and blocked-worker path with fake SPI."""
from pathlib import Path
import os
import shlex
import subprocess
import tempfile
import unittest

BOARD = Path(__file__).resolve().parents[1] / "package/Tb710fuInput"


class TouchRecovery(unittest.TestCase):
    def test_addon_gate(self):
        # Keep proprietary firmware outside the tree. An explicitly supplied
        # path must pass the same three gates as the staged addon.
        image = os.getenv("TB710FU_NVT_FIRMWARE")
        src = r"""
#include "Tb710fuNvt.h"
#include "Tb710fuNvtFirmware.h"
#include <stdio.h>
static unsigned char data[TB710FU_NVT_FW_MAX_BYTES + 1u];
int main(int argc, char **argv) {
    if (argc != 2) return 2;
    FILE *f = fopen(argv[1], "rb");
    if (!f) return 2;
    const size_t n = fread(data, 1u, sizeof(data), f);
    const int error = ferror(f);
    fclose(f);
    if (error || n < TB710FU_NVT_FW_MIN_BYTES || n > TB710FU_NVT_FW_MAX_BYTES) return 2;
    struct tb710fu_nvt_firmware parsed = {0};
    int parse = tb710fu_nvt_firmware_parse(data, n, &parsed);
    int dl = tb710fu_nvt_validate_download(data, n);
    if (parse || !parsed.dlm_crc_valid || dl) return 1;
    printf("NT36532 addon %zu bytes, DLM CRC and download partitions OK\n", n);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "addon"
            cc = shlex.split(os.getenv("CC", "cc"))
            subprocess.run([*cc, "-std=c11", "-I", str(BOARD), "-x", "c", "-",
                            str(BOARD / "Tb710fuNvt.c"), str(BOARD / "Tb710fuNvtFirmware.c"),
                            "-o", str(exe)], input=src, text=True, check=True)
            bad = Path(tmp) / "corrupt.bin"
            bad.write_bytes(bytes(128 * 1024))
            self.assertEqual(subprocess.run([str(exe), str(bad)]).returncode, 1)
            if image:
                subprocess.run([str(exe), image], check=True)

    def test_late_start_retry_and_ownership(self):
        probe = (BOARD / "Tb710fuInputProbe.cpp").read_text(encoding="utf8")

        def part(start, end):
            pos = probe.index(start)
            return probe[pos:probe.index(end, pos)]

        src = r"""
#include <cassert>
#include "Tb710fuStandby.h"
#include "Tb710fuNvt.h"
#define TB710FU_LOG(...) ((void)0)
struct IOLock { bool held; } gate;
"""
        src += part("Tb710fuTouchResume gTouchResume;", "/* Diagnostic counters for COM5")
        src += r"""
bool parkInLock, gStop, dark, gUseGpioSpi, gPenReleasePending;
unsigned gTouchFwVer, gPenDirty, gPenCmdPending, penCmd;
int gPenProAck, gPenLastCmdRc, gGeni;
uint64_t gPenPairActiveUntilNs, now;
const uint8_t image[] = {1};
const uint8_t *gTouchFw = image;
size_t gTouchFwBytes = sizeof(image);
tb710fu_nvt_chip gChip{};
unsigned downloads, checks, lateChecks, stage, sleepMs;
bool calibrated;
void IOLockLock(IOLock *p) {
    assert(p == &gate && !p->held);
    p->held = true;
    if (parkInLock) gTouchResume.park(false);
}
void IOLockUnlock(IOLock *p) { assert(p == &gate && p->held); p->held = false; }
bool tb710fu_backlight_is_off() { return dark; }
uint64_t mach_absolute_time() { return now; }
uint64_t now_ns() { return now * 1000000ull; }
void IOSleep(unsigned) { assert(false); }
void publish_pen_command(int, int, int, bool) { assert(gate.held); }
int tb710fu_geni_recover(int *) { assert(gate.held); return 0; }
int tb710fu_nvt_bootloader_reset(tb710fu_nvt_chip *) { assert(false); return -1; }
int tb710fu_nvt_write_byte(tb710fu_nvt_chip *, uint32_t, uint8_t) { assert(false); return -1; }
int tb710fu_nvt_download_firmware(tb710fu_nvt_chip *, const uint8_t *im, size_t bytes,
                                  tb710fu_nvt_dl_diag *d) {
    assert(gate.held && im == image && bytes == sizeof(image));
    ++downloads;
    d->stage = stage;
    d->attempt = 1;
    return stage ? TB710FU_NVT_ERR_FW : TB710FU_NVT_OK;
}
int tb710fu_nvt_wait_rek(tb710fu_nvt_chip *, uint8_t *reset, tb710fu_nvt_fw_info *info,
                         unsigned polls) {
    assert(gate.held && (polls == 1 || polls == 51));
    if (polls == 1) ++lateChecks;
    else ++checks;
    *reset = calibrated ? 0xa1 : 0xa0;
    info->fw_ver = 22;
    return calibrated ? TB710FU_NVT_OK : TB710FU_NVT_ERR_FW;
}
"""
        src += part("enum class TouchRepair", "static bool readTouchPacket")
        src += part("static void recordTouchStartup", "void touch_loop(void)")
        src += r"""
int main() {
    gTouchFwLock = &gate;
    bool fwBlocked = false, fwReleased = false, retryWake = false;
    uint64_t lastRecoveryMach = 0, recoveryCooldownTicks = 2000;
    auto endTouchSession = [] { assert(!gate.held); };
    auto pollSleep = [](unsigned ms) { assert(!gate.held); sleepMs = ms; };
"""
        src += part("    auto recoverTouchController =", "    while (!gStop)")
        src += r"""
    auto wake = [&] {
        gTouchResume.park(true);
        assert(gTouchResume.ready(gTouchResume.ticket()));
        return recoverTouchController(gTouchResume.ticket(), TouchRepair::AfterScanout);
    };
    auto mayRead = [&] {
        const auto touchTicket = gTouchResume.ticket();
        do {
"""
        src += part("        const uint32_t runningTicket = Tb710fuTouchResume::running(touchTicket);",
                    "        struct tb710fu_nvt_point rawPoints")
        src += r"""
            return true;
        } while (false);
        return false;
    };
    dark = true;
    assert(!wake() && !downloads && !gate.held);
    dark = false;
    parkInLock = true;
    assert(!wake() && !downloads && !gate.held);
    parkInLock = false;

    // INIT alone is insufficient. A late REK needs no second download.
    assert(wake() && fwBlocked && retryWake && checks == 1 && gTouchWake.rc);
    now = 1999;
    assert(!mayRead() && sleepMs == 100 && !lateChecks && downloads == 1);
    calibrated = true;
    ++now;
    assert(!mayRead() && !fwBlocked && !retryWake && lateChecks == 1);
    assert(mayRead() && downloads == 1 && gTouchWake.ok == 1 && !gTouchWake.rc);
    assert(gTouchWake.reset == 0xa1 && gTouchFwVer == 22 && gPenDirty && !gate.held);

    // Failed before BOOT_RDY. Never interpret partial SRAM as a contact.
    stage = 4;
    assert(wake() && fwBlocked && !fwReleased);
    now += 2000;
    assert(!mayRead() && !retryWake && downloads == 3 && gTouchWake.cause == 5);
    now += 2000;
    assert(!mayRead() && sleepMs == 500 && downloads == 3 && lateChecks == 1);

    // A new verified stop may try again. Stage 8 allows read-only checks.
    stage = 8;
    calibrated = false;
    assert(wake() && fwBlocked && fwReleased && downloads == 4);
    now += 2000;
    assert(!mayRead() && downloads == 5 && lateChecks == 2);
    now += 2000;
    assert(!mayRead() && downloads == 5 && lateChecks == 3 && !gate.held);
    calibrated = true;
    assert(!mayRead() && mayRead() && downloads == 5 && gTouchWake.ok == 2);
    stage = 0;
    assert(wake() && mayRead() && gTouchWake.loads == 6 && gTouchWake.ok == 3);
    assert(!gate.held && checks == 2 && gTouchWake.cause == 1);
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "touch"
            cxx = shlex.split(os.getenv("CXX", "c++")) + shlex.split(os.getenv("CXXFLAGS", ""))
            subprocess.run([*cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-I", str(BOARD),
                            "-x", "c++", "-", "-o", str(exe)], input=src, text=True, check=True)
            subprocess.run([str(exe)], check=True)


if __name__ == "__main__":
    unittest.main()
