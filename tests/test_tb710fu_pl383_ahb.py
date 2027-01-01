# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Compile the production masked owner with a stateful SM8650 AHB readback model."""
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
static bool inject(const char *name) { return !strcmp(name,scenario); }
constexpr unsigned ahbOff=0x024, axiOff=0x018, aggOff=0xe4, domainOff=0x004;
constexpr uint32_t halt=0x80000000u;
static bool waking, needsProof, forbidHost;
static unsigned hostReads, hostWrites, proof, sentinels;
static uint32_t &ahb=gcc[ahbOff/4], &axi=gcc[axiOff/4], &agg=gcc[aggOff/4], &domain=gcc[domainOff/4];

// PL382: lane 8, CLK_OFF+HWCG+EN = 0x80000003. Separate proof of the
// power domain and both AXI feeds from the four read-only HCI sentinels.
static unsigned bitFor(uint32_t off) {
    switch(off) {
    case 0x34: return 1;
    case 0x60: return 2;
    case 0x50: return 4;
    case 0x54: return 8;
    default: return 0;
    }
}
static bool validFeed(uint32_t v) {
    return v!=~0u && (v&1) && ((v&2) || !(v&halt) || ((v>>28)&7)==2);
}
inline uint32_t rd32(volatile uint8_t *base,uint32_t off) {
    if (base==mem(gcc)) {
        if (!waking && parks && off==ahbOff && inject("gate_vote_lost")) return 2;
        if (waking) {
            if (off==ahbOff && ahb!=~0u && (ahb&3u)==3u) proof|=1;
            if (off==domainOff && (domain&(halt|1u))==halt) proof|=2;
            if (off==axiOff && validFeed(axi)) proof|=4;
            if (off==aggOff && validFeed(agg)) proof|=8;
        }
    }
    if (base==mem(hc) && waking) {
        assert(!forbidHost);
        ++hostReads;
        if (needsProof) {
            assert(proof==15);
            if (sentinels!=15) assert(bitFor(off));
            sentinels|=bitFor(off);
            // The first bus proof is no longer sufficient once the HCI
            // witness has been sampled. Inject drift before revalidation.
            if (sentinels==15 && inject("after_domain")) domain=0;
            if (sentinels==15 && inject("after_ahb")) ahb=2;
            if (sentinels==15 && inject("after_axi")) axi&=~1u;
            if (sentinels==15 && inject("after_agg")) agg&=~1u;
            if (off==0x34 && inject("retry_lost_domain")) {
                domain=0; // a second pass must not inherit the first bus check
                return 0;
            }
        }
        if (exits && off==0x30 && inject("hcs_fails")) return ~0u;
    }
    return readWord(base,off);
}
inline void wr32(volatile uint8_t *base,uint32_t off,uint32_t val) {
    if (base==mem(gcc)) {
        assert(off!=ahbOff && off!=domainOff);
        if (waking && (off==axiOff || off==aggOff)) {
            if (inject("axi_vote") && off==axiOff) return;
            if (inject("agg_vote") && off==aggOff) return;
        }
    }
    if (base==mem(hc)) {
        assert(!bitFor(off));  // sentinels must never be repaired
        if (waking) {
            assert(!forbidHost);
            if (needsProof) assert(proof==15 && sentinels==15);
            ++hostWrites;
            if (off==0xdc && inject("ref_fails")) return;
            if (off==0x24 && val && inject("ie_fails")) return;
        }
    }
    writeWord(base,off,val);
}
"""

MAIN = r"""
static void runCycle(bool second) {
    waking=forbidHost=false;
    proof=sentinels=hostReads=hostWrites=0;
    const bool mode1=inject("mode1");
    const bool normal=second || inject("normal") || mode1;
    const bool strict=normal || inject("fsm") || inject("no_vote") || inject("no_hwcg");
    const bool pre=!strncmp(scenario,"pre_",4);
    const bool badSentinel=!strncmp(scenario,"wake_",5);
    const bool drift=!strncmp(scenario,"after_",6) || inject("retry_lost_domain");
    const bool badPath=inject("domain_off") || inject("domain_dead") || inject("domain_collapse") ||
        inject("lost_vote") ||
        inject("lost_hwcg") || inject("ahb_dead") || inject("axi_vote") || inject("agg_vote") ||
        inject("axi_hwcg") || inject("agg_hwcg") || inject("axi_dead") || inject("agg_dead") ||
        inject("axi_stuck") || inject("agg_stuck") || inject("no_vote") || inject("no_hwcg");
    const bool late=inject("exit_rejected") || inject("ref_fails") || inject("hcs_fails") ||
        inject("ie_fails");
    needsProof=!strict;
    if (mode1) assert(!control(1,sleepUfsSysctl));
    ahb=inject("no_vote") ? 0u : strict ? 1u : inject("pre_halted") ? 0x80000003u : 3u;
    const uint32_t initial=ahb;
    domain=inject("pre_domain_off") ? 0u : inject("pre_domain_dead") ? ~0u : halt;
    if (inject("pre_domain_collapse")) domain=halt|1u;
    axi=inject("pre_axi_off") ? 0u : inject("pre_axi_stuck") ? halt|1u : 1u;
    agg=inject("pre_agg_off") ? 0u : inject("pre_agg_stuck") ? halt|1u : 1u;
    if (inject("feeds_auto")) axi=agg=halt|3u;
    if (inject("feeds_fsm")) axi=agg=0xa0000001u;
    hc[0x34/4]=inject("pre_hce") ? 0u : inject("pre_bad_hce") ? ~0u : 1u;
    hc[0x60/4]=inject("pre_rsr") ? 0u : inject("pre_bad_rsr") ? ~0u : 1u;
    hc[0x50/4]=inject("pre_bad_lo") ? ~0u : inject("pre_zero") || inject("high_only") ? 0u : 0x400000u;
    hc[0x54/4]=inject("pre_bad_hi") ? ~0u : inject("pre_zero") ? 0u : 1u;
    hc[0x18/4]=0x123;
    const unsigned before=exits;
    linkStuck=inject("exit_rejected");
    assert(!control(300015));
    tb710fu_lpm_before_sleep();
    tb710fu_lpm_enter_masked();
    assert(gCycle.depth==3 && gCycle.tier==1 && gCycle.ufs==(mode1 ? 1u : 2u));
    auto &e=gUfsEvidence;
    if (pre && !inject("pre_halted")) {
        assert(!tb710fu_lpm_entry_ok() && gCycle.veto==LpmPark);
        assert(gAhb.before==initial && !gAhb.checks);
        assert(gUfsParkRc==-14 && e.step==UfsSave && !parks && !exits);
        assert(hc[0x18/4]==0x123 && hc[0x24/4]==26 && hc[0xdc/4]==(1u<<26));
        return;
    }
    if (inject("gate_vote_lost")) {
        assert(!tb710fu_lpm_entry_ok() && gCycle.veto==LpmPark);
        assert(gUfsParkRc==-15 && e.step==UfsGateCbcr && e.lane==8 && !exits);
        assert(gCycle.undo&LpmLink);
        return;
    }
    assert(tb710fu_lpm_entry_ok() && !gUfsParkRc && gUfsState.parked && ahb==initial);
    assert(gAhb.before==(mode1 ? 0u : initial) && gAhb.checks==unsigned(needsProof));
    assert(gUfsState.clksGated==!mode1);
    assert((e.state&255u)==(mode1 ? 0u : 0x7fu));
    assert(!hc[0x24/4] && !hc[0x18/4]);
    alarm[0x104/4]=2; reg[0x18]=2; clockSec+=15;
    assert(tb710fu_lpm_pmic_should_wake()==2);
    ticks+=15u*19200000u;
    if (!normal && !inject("active")) ahb|=halt;
    if (inject("fsm")) ahb=0xa0000001u;
    if (inject("lost_vote")) ahb=2; // CLK_OFF clears but original control was lost
    if (inject("lost_hwcg")) ahb=1;
    if (inject("ahb_dead")) ahb=~0u;
    if (inject("other_fields")) ahb=0x88000003u;
    if (inject("domain_off")) domain=0;
    if (inject("domain_dead")) domain=~0u;
    if (inject("domain_collapse")) domain=halt|1u;
    if (inject("axi_stuck")) axi=halt;
    if (inject("agg_stuck")) agg=halt;
    if (inject("axi_hwcg")) axi=2;
    if (inject("agg_hwcg")) agg=2;
    if (inject("axi_dead")) axi=~0u;
    if (inject("agg_dead")) agg=~0u;
    if (inject("wake_hce")) hc[0x34/4]=0;
    if (inject("wake_rsr")) hc[0x60/4]=0;
    if (inject("wake_lo")) hc[0x50/4]+=0x400;
    if (inject("wake_hi")) hc[0x54/4]=2;
    if (inject("wake_bad_hce")) hc[0x34/4]=~0u;
    if (inject("wake_bad_rsr")) hc[0x60/4]=~0u;
    if (inject("wake_bad_lo")) hc[0x50/4]=~0u;
    if (inject("wake_bad_hi")) hc[0x54/4]=~0u;
    waking=true;
    forbidHost=badPath;
    if (inject("fallback")) assert(!tb710fu_lpm_fallback());
    tb710fu_lpm_exit_masked();
    tb710fu_lpm_complete();
    tb710fu_lpm_after_wake();
    idle();
    assert(exits-before==e.exits);
    if (badPath || badSentinel || drift || late) {
        assert(gUfsUnparkRc && (gCycle.undo&LpmLink) && (gPoison&LpmLink));
        journalCheck("stage=8 ");
        if (!late) {
            assert(!hostWrites && !e.exits && gUfsState.parked && gUfsUnparkRc==-7);
            assert(!gUfsLinkAfter && !(e.state&(UfsRefBack|UfsExited|UfsControls|UfsHcsOk)));
            if (badSentinel || drift) {
                assert(hostReads && e.step==UfsAhbReady);
                // The owner's AXI vote is re-applied in pass two. Revoke
                // it again after the second HCI check, before any write.
                const bool reapplied=inject("after_axi") || inject("after_agg");
                assert(gAhb.checks==((badSentinel || reapplied) ? 2u : 0u));
                if (reapplied) assert(hostReads==8);
                if (inject("retry_lost_domain")) assert(hostReads==1);
                if (inject("wake_lo") || inject("wake_hi")) assert(e.value==0 && e.expected==1);
            } else {
                assert(!hostReads && !gAhb.checks);
                assert(e.step==UfsAhbReady || e.step==UfsRestoreCbcr || e.step==UfsBranchReady);
            }
        } else {
            assert(hostReads && hostWrites);
            assert(e.exits==(inject("exit_rejected") ? 3u : inject("ref_fails") ? 0u : 1u));
        }
        return;
    }
    journalCheck("stage=6 ");
    assert(gAhb.checks==(needsProof ? 3u : 0u));
    if (needsProof) assert(gAhb.resume==ahb);
    if (inject("observed"))
        journalCheck("ahb_before=3 ahb_resume=2147483651 ahb_checks=3");
    assert(hostReads && hostWrites && !gPoison && !gCycle.undo && !gUfsUnparkRc);
    assert(e.exits==1 && gUfsLinkAfter==11 && !gUfsState.parked && !gUfsState.clksGated);
    assert((e.state&65535u)==(mode1 ? 0u : 0x7f7fu));
    if (!mode1) assert(e.state&UfsAhbOk);
    assert(hc[0x18/4]==0x123 && hc[0x24/4]==26 && hc[0xdc/4]==(1u<<26));
}
int main(int argc,char **argv) {
    assert(argc==2);
    scenario=argv[1];
    init();
    runCycle(false);
    if (inject("repeat")) runCycle(true);
}
"""


class AhbRecovery(unittest.TestCase):
    def test_access_and_ownership(self):
        pkg = ROOT / "package"
        code = (pkg / "Tb710fuSleepLpm.cpp").read_text(encoding="utf-8")
        code = code[code.index('extern "C" {'):].replace("weak_import", "weak")
        code = code[:code.index("inline uint32_t rd32")] + IO + code[code.index("inline uint16_t le16p"):]
        code = (code[:code.index("inline uint64_t qtimerTicks")] +
                "inline uint64_t qtimerTicks(){ticks+=192;return ticks;}\n" +
                code[code.index("inline void spinUs"):])
        cases = ("observed pre_halted active high_only normal fsm mode1 repeat fallback other_fields "
                 "feeds_auto feeds_fsm pre_domain_off pre_domain_dead pre_axi_off pre_agg_off "
                 "pre_axi_stuck pre_agg_stuck pre_hce pre_rsr pre_zero pre_bad_lo pre_bad_hi "
                 "pre_bad_hce pre_bad_rsr gate_vote_lost domain_off domain_dead lost_vote lost_hwcg "
                 "ahb_dead axi_vote agg_vote axi_hwcg agg_hwcg axi_dead agg_dead axi_stuck agg_stuck "
                 "no_vote no_hwcg wake_hce wake_rsr wake_lo wake_hi wake_bad_lo wake_bad_hi "
                 "wake_bad_hce wake_bad_rsr ref_fails ie_fails hcs_fails exit_rejected "
                 "after_domain after_ahb after_axi after_agg retry_lost_domain "
                 "pre_domain_collapse domain_collapse").split()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ahb.cpp"
            exe = path.with_suffix("")
            path.write_text(PRELUDE + code + DRIVER[:DRIVER.index("static void finish()")] + MAIN,
                            encoding="utf-8")
            san = (["-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-no-pie"]
                   if os.getenv("LPM_SANITIZE") else [])
            subprocess.run([os.getenv("CXX", "c++"), "-std=c++17", "-O2", "-UNDEBUG", *san,
                            "-I", str(pkg), str(path), "-x", "c++", str(pkg / "Tb710fuA750/QcomRpmh.c"),
                            "-o", str(exe)], check=True, timeout=90)
            for case in cases:
                with self.subTest(case=case):
                    subprocess.run([str(exe), case], check=True, timeout=10, cwd=tmp)


if __name__ == "__main__":
    unittest.main()
