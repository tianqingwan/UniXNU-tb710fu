# SPDX-License-Identifier: BSD-2-Clause-Patent
"""PL382 UFS. Compile the real masked owner against deterministic MMIO."""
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
static unsigned lane, writes, afterGate, refTries, ahbReads, issuedReads, exitReads, externalWrites;
static bool inject(const char *name) { return !strcmp(scenario,name); }

inline uint32_t rd32(volatile uint8_t *base, uint32_t off) {
    if (base==mem(hc)) {
        if (inject("ahb_down") && afterGate) abort(); // absolutely no HCI when AHB is down
        if (off==0x20 && parks && !exits) {
            ++issuedReads;
            if (inject("both_enter")) return 0x460;
            if (inject("wrong_enter")) return 0x420;
            if (inject("miss_enter")) return readWord(base,off)&~0x40u;
            if (inject("late_opposite") && issuedReads==2) return 0x460;
            if (inject("enter_pre_ack") && issuedReads==3) return 0x444;
            if (inject("enter_post_ack") && issuedReads==4) return 0x80;
            if (inject("residual_enter") && issuedReads==4) return 0x40;
        }
        if (exits && off==0x20) {
            ++exitReads;
            if (inject("both_exit")) return 0x460;
            if (inject("wrong_exit")) return 0x440;
            if (inject("exit_pre_ack") && exitReads==3) return 0x420|0x10000;
            if (inject("exit_post_ack") && exitReads==4) return 0x80;
            if (inject("residual_exit") && exitReads==4) return 0x20;
            if (inject("lost_uccs")) return 0;
            if (inject("lost_uhxs")) return 1u<<10;
            if (inject("fatal")) return 1u<<16;
            if (inject("link_lost")) return 0x80;
            if (inject("utp")) return 0x1000;
            if (inject("uic_error")) return 4;
            if (inject("retry") && exits==1) return readWord(base,off)&~32u;
        }
        if (exits && off==0x30 && inject("lost_hcs")) return ~0u;
        if (exits && off==0x98 && inject("conflict")) return 8;
        if (exits && off==0x98 && inject("lost_arg2")) return ~0u;
        if (exits && off==0x98 && inject("retry") && exits==1) return 7u;
        if (exits && off==0x30 && inject("power_mode")) return 0x20bu;
    }
    if (base==mem(gcc)) {
        const auto b=kSm8650UfsBranches[lane];
        if (parks && off==b.cbcr && inject("external_cbcr")) return 0;
        if (parks && off==b.mux && inject("external_mux")) return 3;
        if (parks && off==b.cbcr && inject("gate_read_fail")) return ~0u;
        if (off==b.cbcr && inject("bad_snapshot")) return ~0u;
        if (off==b.cbcr && afterGate && inject("late_bad")) return ~0u;
        if (off==0x24 && afterGate && inject("ahb_down")) return 0x80000001u;
        if (off==0x24 && afterGate && inject("stale_ahb")) {
            // AHB stays voted throughout. Fail the first readiness poll,
            // then lose the vote while the NoC independently reads ON.
            ++ahbReads;
            if (ahbReads<=101) return 0x80000001u;
            return 0xa0000000u;
        }
    }
    return readWord(base,off);
}
inline void wr32(volatile uint8_t *base, uint32_t off, uint32_t val) {
    if (base==mem(gcc)) {
        assert(off!=0x24); // PL383 retains AHB, even on unwind.
        ++writes;
        const auto b=kSm8650UfsBranches[lane];
        if ((off==b.cbcr && (inject("external_cbcr") || inject("gate_read_fail"))) ||
            (off==b.mux && inject("external_mux"))) ++externalWrites;
        if (off==b.cbcr) {
            if (inject("skip")) abort();
            if (inject("gate_vote") && !(val&1u)) return;
            if (inject("restore_vote") && (val&1u)) return;
        }
        if (b.mux && b.mux==off) {
            if (inject("gate_mux") && (val&3u)==2u) return;
            if (inject("restore_mux") && (val&3u)!=2u) return;
        }
    }
    if (base==mem(hc)) {
        if (inject("ahb_down") && afterGate) abort();
        if (off==0xdc && !(val&(1u<<26)) && inject("gate_ref")) return;
        if (off==0xdc && afterGate && ++refTries==1 && inject("recover_ref")) return;
        if (off==0x24 && val && inject("late_fail")) return;
    }
    writeWord(base,off,val);
}
"""

MAIN = r"""
int main(int argc,char **argv) {
    assert(argc==3);
    scenario=argv[1]; lane=unsigned(atoi(argv[2])); assert(lane<8);
    init();
    assert(!control(1,sleepDepthSysctl));
    const auto &b=kSm8650UfsBranches[lane];
    uint32_t &cb=gcc[b.cbcr/4];
    if (inject("hwcg")) cb=0x80000003;
    if (inject("fsm")) cb=0xa0000001;
    if (inject("halted")) cb=0x80000001;
    if (inject("skip")) cb=2;
    if (inject("ahb_down")) gcc[0x24/4]=1;
    if (inject("late_fail")) linkStuck=true;
    if (inject("gate_mux") || inject("restore_mux")) assert(b.mux);
    hc[0x18/4]=0x123;
    tb710fu_lpm_before_sleep();
    tb710fu_lpm_enter_masked();
    auto &e=gUfsEvidence;
    if (inject("external_cbcr") || inject("external_mux") || inject("gate_read_fail")) {
        assert(!externalWrites && !exits && !refTries && (gCycle.undo&LpmLink));
        assert(gUfsParkRc==-15 && gUfsUnparkRc==-7 && e.lane==lane+1 && gUfsState.clksGated);
        assert(e.step==(inject("external_mux") ? UfsGateMux : UfsGateCbcr));
        if (inject("external_cbcr") && b.mux) assert(gcc[b.mux/4]==0);
        return 0;
    }
    if (inject("both_enter") || inject("wrong_enter") || inject("late_opposite") ||
        inject("enter_pre_ack") || inject("enter_post_ack") || inject("residual_enter") || inject("miss_enter")) {
        assert(gCycle.veto==LpmPark && (gCycle.undo&LpmLink) && (e.state&UfsUncertain));
        assert(exits==unsigned(inject("miss_enter")) && !writes && !(e.state&UfsGated));
        assert(gUfsParkRc==(inject("miss_enter") ? -4 : -2));
        return 0;
    }
    const bool noEnter=inject("bad_snapshot");
    const bool rollback=inject("gate_vote") || inject("gate_mux") || inject("gate_ref");
    if (rollback || noEnter) {
        assert(gCycle.veto==LpmPark && !gUfsState.parked && !gUfsState.clksGated);
        assert(gUfsParkRc==(noEnter?-14:-15));
        assert(parks==!noEnter && exits==parks && e.exits==exits);
        assert(!gCycle.undo && !gPoison && hc[0x24/4]==26 && hc[0x18/4]==0x123);
        if (noEnter) { assert(!writes && e.step==UfsSave && e.value==~0u); return 0; }
        assert(e.state&UfsRollback);
        assert(e.step==(inject("gate_vote")?UfsGateCbcr:(inject("gate_mux")?UfsGateMux:UfsRefOff)));
        assert(e.lane==(inject("gate_ref")?0:lane+1));
        for (auto x:kSm8650UfsBranches) {
            assert(gcc[x.cbcr/4]==1);
            if (x.mux) assert(!gcc[x.mux/4]);
        }
        return 0;
    }
    assert(tb710fu_lpm_entry_ok() && !gUfsParkRc && (e.state&UfsGated));
    afterGate=1;
    tb710fu_lpm_exit_masked();
    tb710fu_lpm_complete();
    tb710fu_lpm_after_wake();
    assert(exits==e.exits && exits<=3);
    if (inject("recover_ref") || inject("retry") || inject("normal") || inject("hwcg") || inject("skip") || inject("fsm")) {
        assert(!gPoison && !gCycle.undo && !gUfsUnparkRc && !gUfsState.parked);
        assert((e.state&0x1ff0000u)==0x1ff0000u);
        const unsigned mask=0x7fu & ~(inject("skip") ? (1u<<lane) : 0u);
        assert((e.state&65535)==mask*257);
        if (inject("retry")) {
            assert(e.step==UfsResult && e.reg==0x98 && e.value==7 && e.exits==2 && (e.state&UfsRetry));
            tb710fu_lpm_before_sleep();
            assert(!e.state && !e.step && !e.exits && !e.value);
        } else if (inject("recover_ref")) {
            assert(e.step==UfsRefOn && e.reg==0xdc && e.mask==(1u<<26) && exits==1 && refTries==2);
        } else assert(!e.step && exits==1);
        if (inject("hwcg")) assert(cb==0x80000003u && (e.state&UfsHwcg));
        if (inject("fsm")) assert(cb==0xa0000001u && (e.state&UfsFsmOn));
        return 0;
    }
    assert((gPoison&LpmLink) && (gCycle.undo&LpmLink));
    if (inject("both_exit") || inject("wrong_exit") || inject("exit_pre_ack") ||
        inject("exit_post_ack") || inject("residual_exit"))
        assert(exits==1 && gUfsUnparkRc==-2 && (e.state&UfsUncertain) && !(e.state&UfsExited));
    if (inject("stale_ahb")) assert(!exits && !refTries && e.step==UfsAhbReady && gUfsState.clksGated);
    if (inject("conflict")) assert(e.step==UfsResult && (e.state&UfsUncertain) && exits==1);
    if (inject("lost_hcs")) assert(e.step==UfsUpmcrs && e.value==~0u && exits==1);
    if (inject("link_lost") || inject("utp") || inject("uic_error"))
        assert(e.step==UfsFatal && (e.state&UfsFatalSeen) && exits==1);
    if (inject("fatal")) assert(e.step==UfsFatal && e.value==0x10000 && (e.state&UfsFatalSeen));
    if (inject("lost_uccs")) assert(e.step==UfsUccs && e.reg==0x20 && e.mask==1024);
    if (inject("lost_uhxs")) assert(e.step==UfsDone && e.mask==32);
    if (inject("lost_arg2")) assert(e.step==UfsResult && e.value==~0u);
    if (inject("power_mode")) assert(e.step==UfsUpmcrs && e.value==0x20b);
    if (inject("late_fail")) {
        assert(e.step==UfsResult && e.value==1 && e.mask==255 && exits==3);
        assert(!(e.state&UfsControls));
    }
    if (inject("ahb_down")) assert(e.step==UfsAhbReady && !exits && gUfsState.clksGated);
    if (inject("halted") || inject("restore_vote") || inject("restore_mux") || inject("late_bad"))
        assert(!exits && !refTries && gUfsState.clksGated && gUfsState.parked);
    if (inject("halted")) assert(e.step==UfsBranchReady && e.lane==lane+1);
    if (inject("late_bad") || inject("restore_vote")) assert(e.step==UfsRestoreCbcr && e.lane==lane+1);
    if (inject("restore_mux")) assert(e.step==UfsRestoreMux && e.lane==lane+1);
    if (e.state&UfsUncertain) assert(exits==1 && !(e.state&UfsRetry));
    if (inject("lost_uccs") || inject("lost_arg2") || inject("lost_uhxs") || inject("power_mode") || inject("fatal"))
        assert((e.state&UfsUncertain) && exits==1 && gUfsState.parked);
    return 0;
}
"""


class UfsRecovery(unittest.TestCase):
    def test_masked_transitions(self):
        pkg = ROOT / "package"
        code = (pkg / "Tb710fuSleepLpm.cpp").read_text(encoding="utf-8")
        code = code[code.index('extern "C" {'):].replace("weak_import", "weak")
        code = code[:code.index("inline uint32_t rd32")] + IO + code[code.index("inline uint16_t le16p"):]
        code = (code[:code.index("inline uint64_t qtimerTicks")] +
                "inline uint64_t qtimerTicks(){ticks+=192;return ticks;}\n" +
                code[code.index("inline void spinUs"):])
        cases = {k: (0,) for k in ("normal", "gate_ref", "lost_uccs", "lost_uhxs", "lost_arg2",
                                  "retry", "fatal", "ahb_down", "late_fail", "power_mode", "stale_ahb",
                                  "link_lost", "utp", "uic_error", "conflict", "recover_ref", "lost_hcs",
                                  "both_enter", "wrong_enter", "late_opposite", "enter_pre_ack",
                                  "enter_post_ack", "residual_enter", "miss_enter", "both_exit",
                                  "wrong_exit", "exit_pre_ack", "exit_post_ack", "residual_exit")}
        for key in ("gate_vote", "restore_vote"):
            cases[key] = range(7)  # AHB is no longer a writable branch
        for key in ("bad_snapshot", "skip", "late_bad"):
            cases[key] = range(8)
        cases["gate_read_fail"] = cases["external_cbcr"] = (0, 1)
        cases["external_mux"] = (1,)
        cases["hwcg"] = cases["halted"] = (0, 4, 5, 6)
        cases["fsm"] = (0, 4, 5, 6, 7)
        cases["gate_mux"] = cases["restore_mux"] = (1, 2, 3)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ufs.cpp"
            exe = path.with_suffix("")
            path.write_text(PRELUDE + code + DRIVER[:DRIVER.index("static void finish()")] + MAIN,
                            encoding="utf-8")
            san = (["-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-no-pie"]
                   if os.getenv("LPM_SANITIZE") else [])
            subprocess.run([os.getenv("CXX", "c++"), "-std=c++17", "-O2", "-UNDEBUG", *san,
                            "-I", str(pkg), str(path), "-x", "c++", str(pkg / "Tb710fuA750/QcomRpmh.c"),
                            "-o", str(exe)], check=True, timeout=90)
            for case, lanes in cases.items():
                for lane in lanes:
                    with self.subTest(case=case, lane=lane):
                        subprocess.run([str(exe), case, str(lane)], check=True, timeout=10, cwd=tmp)


if __name__ == "__main__":
    unittest.main()
