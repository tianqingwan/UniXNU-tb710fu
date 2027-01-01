# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Check the production UFS sleep path against a synthetic UFSHCI window."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

if __package__:
    from .test_tb710fu_lpm377 import PRELUDE, DRIVER, ROOT
else:
    from test_tb710fu_lpm377 import PRELUDE, DRIVER, ROOT


IO = r"""
static const char *scenario;
static bool inject(const char *name) { return !strcmp(scenario, name); }

inline uint32_t rd32(volatile uint8_t *base, uint32_t off) {
    if (base == mem(hc)) {
        if (off == 0x30 && inject("bad_hcs")) return ~0u;
        if (off == 0x30 && !hc[0x24/4] && inject("bad_ucrdy")) return ~0u;
        if (off == 0x30 && exits && hc[0x24/4] == 26 && inject("bad_final_hcs")) return ~0u;
        if (off == 0x20 && parks && inject("bad_is")) return ~0u;
        if (off == 0x98 && parks && inject("bad_arg2")) return ~0u;
        if (off == 0x78 && !hc[0x24/4] && inject("rollback_ie")) return 1;
    }
    if (base == mem(gcc) && off == 0x24 && gUfsState.clksGated &&
        (inject("ahb_stopped") || inject("ahb_auto")))
        return 1u << 31;
    return readWord(base, off);
}
inline void wr32(volatile uint8_t *base, uint32_t off, uint32_t val) {
    if (base == mem(hc)) {
        if (off == 0x20 && inject("stale_is")) return;
        if (off == 0x24 && !val && inject("ignore_disable")) return;
        if (off == 0x24 && val && (inject("restore_ie") || inject("rollback_ie"))) return;
        if (off == 0x18 && val && inject("restore_ahit")) return;
        if (off == 0xdc && val && inject("restore_refclk")) return;
    }
    writeWord(base, off, val);
}
"""

CASES = r"""
int main(int argc, char **argv) {
    assert(argc == 2);
    scenario = argv[1];
    init();
    // Exercise the real owner without coupling storage failures to OSI/TCS.
    assert(!control(1, sleepDepthSysctl));
    gSleepUfsMode = inject("mode1") ? 1 : 2;
    hc[0x18/4] = 0x123;
    if (inject("bad_ie")) hc[0x24/4] = ~0u;
    if (inject("bad_ahit")) hc[0x18/4] = ~0u;
    if (inject("bad_cfg")) hc[0xdc/4] = ~0u;
    if (inject("bad_queue")) hc[0x2700/4] = hc[0x270c/4] = ~0u;
    if (inject("ahb_auto")) gcc[0x24/4] = 0;
    if (inject("stale_is")) hc[0x20/4] = (1u << 10) | (1u << 6);
    if (inject("exit_failed") || inject("fallback_failed")) linkStuck = true;
    tb710fu_lpm_before_sleep();
    tb710fu_lpm_enter_masked();
    assert(gPhase == LpmMasked);
    const bool unknown = inject("bad_is") || inject("bad_arg2");
    int park = 0;
    if (inject("bad_hcs")) park = -12;
    if (inject("bad_ie") || inject("bad_ahit") || inject("bad_cfg")) park = -14;
    if (inject("bad_queue") || inject("ignore_disable") || inject("rollback_ie")) park = -13;
    if (inject("stale_is") || inject("bad_ucrdy")) park = -1;
    if (unknown) park = -2;
    assert(gUfsParkRc == park);
    if (park) {
        assert(!tb710fu_lpm_entry_ok() && gCycle.veto == LpmPark);
        assert(!(gCycle.ready & StorageParked) && parks == unsigned(unknown));
        assert(!gUfsState.parked && !gUfsState.clksGated);
        assert(tb710fu_lpm_fallback() == int(unknown || inject("rollback_ie")));
    } else {
        assert(tb710fu_lpm_entry_ok() && (gCycle.ready & StorageParked));
        assert(gUfsState.parked && gUfsState.clksGated == (gSleepUfsMode == 2));
        assert(!hc[0x18/4] && !hc[0x24/4]);
        if (inject("fallback_failed")) assert(tb710fu_lpm_fallback() == 1);
    }

    tb710fu_lpm_exit_masked();
    tb710fu_lpm_complete();
    tb710fu_lpm_after_wake();
    idle();
    if (park && !unknown && !inject("rollback_ie")) {
        assert(!gCycle.undo && !gPoison && !exits);
        assert(gUfsLinkAfter == (park == -1 ? 11u : 0u));
        assert(hc[0x24/4] == (inject("bad_ie") ? ~0u : 26u));
        assert(hc[0x18/4] == (inject("bad_ahit") ? ~0u : 0x123u));
        return 0;
    }
    if (inject("mode1") || inject("mode2")) {
        assert(!gCycle.undo && !gPoison && !gUfsUnparkRc && parks == 1 && exits == 1);
        assert(!gUfsState.parked && !gUfsState.clksGated && gUfsLinkAfter == 11);
        assert(hc[0x24/4] == 26 && hc[0x18/4] == 0x123 && hc[0xdc/4] == (1u<<26));
        journalCheck("stage=6 ");
        journalCheck("hcs=11 parked=0 gated=0");
        return 0;
    }

    assert(!gCycle.ok && (gCycle.undo & LpmLink) && (gPoison & LpmLink));
    journalCheck("stage=8 ");
    journalCheck("restored=0 finished=0 ");
    if (unknown || inject("rollback_ie")) {
        assert(!exits && gUfsUnparkRc == 1);
    } else if (inject("ahb_stopped") || inject("ahb_auto")) {
        assert(!exits && gUfsUnparkRc == -7 && gUfsState.clksGated);
        journalCheck("hcs=0 parked=1 gated=1");
    } else if (inject("restore_refclk")) {
        assert(!exits && gUfsUnparkRc == -8 && gUfsState.parked);
        assert(!hc[0x18/4] && !hc[0x24/4]);
        journalCheck("hcs=0 parked=1 gated=0");
    } else if (linkStuck) {
        assert(exits == 3 && gUfsUnparkRc == -3 && gUfsState.parked);
        journalCheck("hcs=11 parked=1 gated=0");
    } else if (inject("bad_final_hcs")) {
        assert(exits == 1 && gUfsUnparkRc == -6 && gUfsState.parked);
        journalCheck("hcs=4294967295 parked=1 gated=0");
    } else {
        // The link did exit. Do not resubmit EXIT to repair unrelated registers.
        assert(exits == 1 && gUfsUnparkRc == -8 && !gUfsState.parked);
        journalCheck("hcs=11 parked=0 gated=0");
    }
    const unsigned attempts = exits;
    assert(control(100015) == EBUSY);
    tb710fu_lpm_before_sleep();
    assert(!gUfsLinkAfter && !gCycle.depth && gCycle.veto == LpmPoison);
    tb710fu_lpm_enter_masked();
    tb710fu_lpm_exit_masked();
    tb710fu_lpm_complete();
    assert(exits == attempts && (gPoison & LpmLink)); // no stale replay in WFI
}
"""


class UfsSleep(unittest.TestCase):
    def test_ufs_transitions(self):
        pkg = ROOT / "package"
        code = (pkg / "Tb710fuSleepLpm.cpp").read_text(encoding="utf-8")
        code = code[code.index('extern "C" {'):].replace("weak_import", "weak")
        code = code[:code.index("inline uint32_t rd32")] + IO + code[code.index("inline uint16_t le16p"):]
        code = (code[:code.index("inline uint64_t qtimerTicks")] +
                "inline uint64_t qtimerTicks(){ticks+=192;return ticks;}\n" +
                code[code.index("inline void spinUs"):])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ufs.cpp"
            exe = path.with_suffix("")
            path.write_text(PRELUDE + code + DRIVER[:DRIVER.index("static void finish()")] + CASES,
                            encoding="utf-8")
            sanitizer = (["-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-no-pie"]
                         if os.getenv("LPM_SANITIZE") else [])
            subprocess.run([os.getenv("CXX", "c++"), "-std=c++17", "-O2", "-UNDEBUG", *sanitizer,
                            "-I", str(pkg), str(path), "-x", "c++", str(pkg / "Tb710fuA750/QcomRpmh.c"),
                            "-o", str(exe)], check=True, timeout=90)
            for case in ("mode1", "mode2", "bad_hcs", "bad_ie", "bad_ahit", "bad_cfg", "bad_queue",
                         "ignore_disable", "bad_ucrdy", "stale_is", "bad_is", "bad_arg2", "rollback_ie",
                         "exit_failed", "fallback_failed", "bad_final_hcs", "ahb_stopped", "ahb_auto",
                         "restore_ie", "restore_ahit", "restore_refclk"):
                with self.subTest(case=case):
                    subprocess.run([str(exe), case], check=True, timeout=10, cwd=tmp)


if __name__ == "__main__":
    unittest.main()
