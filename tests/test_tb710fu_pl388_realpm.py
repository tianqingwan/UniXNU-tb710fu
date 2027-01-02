# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Replay numeric PL388 endpoints through the production LPM owner, offline.

Only the first two default-policy cycles reached E3. The captured third cycle
was vetoed before RTC setup. Every accepted exp=1/2/3 below is a host model
using the second cycle's timings and SMEM edges, not a hardware result.
"""
import os
from pathlib import Path
import runpy
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import tb710fu_pl387_rpmh as rpmh

FIX = runpy.run_path(str(Path(__file__).with_name("test_tb710fu_pl388_experiment.py")))
DIR = "PL388-开盖四轮-20270102"
TIMES = "prepare priority_at masked_at dispatch inline_at window_ticks rtc_start rtc_now rtc_goal apss_ticks".split()
EDGES = ("apss0", "apss1", "adsp0", "adsp1")
# Raw counts in QTimer ticks at 19.2 MHz. Keep the hexadecimal SMEM words
# intact, including high halves and enter > leave at both ADSP boundaries.
SAMPLES = {
    "default": (
        (4702707672, 4905119571, 4906643271, 4906728295, 5856532080, 949900687, 337048, 337059, 337108, 949744264),
        ("empty,1,0,0,0,0", "ok,1,1,124770434,15d12f6bc,389bf288",
         "active,1,b5,1236a1e02,12364681d,9ff845b", "active,1,1c2,15b6be8f2,15b65c753,3b1663a5")),
    "baseline": (
        (13371567053, 13602685824, 13604646352, 13604730962, 14534852028, 930217634, 337500, 337512, 337560, 930061646),
        ("ok,1,1,124770434,15d12f6bc,389bf288", "ok,1,2,32ae80166,362579eb4,700b8fd6",
         "active,1,21b,327d8c038,327d32961,4734d5f0", "active,1,26f,35d50a5cc,35d4a2c4a,7a9cfb3f")),
    "one": (
        (19896873802, 20130556565, 20132174930, 0, 0, 38333260, 0, 0, 0, 0),
        ("ok,1,2,32ae80166,362579eb4,700b8fd6", "ok,1,2,32ae80166,362579eb4,700b8fd6",
         "active,1,29b,4ab8eab20,4ab88ef2d,88ff1173", "active,1,2a4,4b17d3b34,4b1771729,8eb530b7")),
}
# The last four numbers are requests at Prepare, NOT observed SLEEP/WAKE
# commands. Only MC0/SH0/ACV were actually armed, and only in rounds 1 and 2.
WAKE = (0x63fd4ff5, 0x63e80fa0, 0x40000000, 3, 0x60080020, 7, 7)


def words(cell):
    _, kind, count, *counters = cell.split(",")
    result = [int(kind, 16), int(count, 16)]
    for value in counters:
        n = int(value, 16)
        result.extend((n & 0xffffffff, n >> 32))
    return "{" + ",".join(hex(n)+"u" for n in result) + "}"


def declaration():
    out = ["struct Trace { uint64_t prep, priority, masked, invoke, returned, span, rtc, now, goal, apss;",
           "uint32_t row[4][8]; };", "constexpr Trace captures[]={"]
    for timing, edges in SAMPLES.values():
        out.append("{" + ",".join(str(v)+"ull" for v in timing) + ",{" +
                   ",".join(map(words, edges)) + "}},")
    out.append("};")
    out.append("constexpr uint32_t wakeWords[]={" + ",".join(map(hex, WAKE)) + "};")
    return "\n".join(out)+"\n"


def replace_once(src, old, new):
    if src.count(old) != 1:
        raise ValueError("host fixture changed: " + old)
    return src.replace(old, new)


def model():
    # Change only fixture inputs. Keep waitAdspRest, expCheck, clockRead,
    # journal publication, fallback and rollback from Tb710fuSleepLpm.cpp.
    pre = replace_once(FIX["pre"], "uint8_t reg[256],clockSec=10,clockCtrl=128;",
                       "uint32_t clockSec=10; uint8_t reg[256],clockCtrl=128;")
    pre = replace_once(pre, "address==0x48?clockSec:",
                       "address>=0x48 && address<0x4c ? uint8_t(clockSec>>(8*(address-0x48))) :")
    pre += "\nstatic bool unstableDsp; static unsigned reads606;\n" + declaration()
    code = FIX["code"].split("void enter(unsigned grade)")[0]
    code = replace_once(code, "memcpy(out,dsp,4*n);return n;",
                        "memcpy(out,dsp,4*n);++reads606;if(unstableDsp)out[6]^=reads606&1u;return n;")
    code = replace_once(code, "*x=9;*y=8;", "*x=wakeWords[5];*y=wakeWords[6];")
    code = replace_once(code, "*out={3,level>=2?0x60080020u:0,level==3?9u:0,level==3?8u:0};",
                        "*out={wakeWords[3],level>=2?wakeWords[4]:0,level==3?wakeWords[5]:0,"
                        "level==3?wakeWords[6]:0};")
    return pre, code + REPLAY


REPLAY = r"""
// The shared run_mock clock advances by 192 ticks on each read.
static void at(uint64_t target){
    assert(ticks+192<=target);
    ticks=target-192;
}
static void loadEdge(const Trace &t,unsigned right){
    memcpy(smem,t.row[right],sizeof(smem));
    memcpy(dsp,t.row[2+right],sizeof(dsp));
}
static void checkRest(){
    for(const auto &t:captures) for(unsigned side:{0u,1u}){
        loadEdge(t,side);
        assert(waitAdspRest() && gCycle.known==2 && !gCycle.awake && !gAdspWaitMs);
    }
    hasDsp=false;
    assert(!waitAdspRest() && !gCycle.known);
    hasDsp=true; unstableDsp=true;
    assert(!waitAdspRest() && !gCycle.known);
    unstableDsp=false;
    // An equal or newer exit is awake. Do not allow by timeout.
    dsp[4]=dsp[2];dsp[5]=dsp[3];
    assert(!waitAdspRest() && gCycle.awake==2 && gAdspWaitMs>=500);
}
static void finish(){
    tb710fu_lpm_exit_masked();
    tb710fu_lpm_after_wake();
    tb710fu_lpm_complete();
    idle();
    assert(!gPoison && !gVotesActive && !gUfsState.parked && exits==parks);
    assert(!mm && !sealed && !gExperiment && !gConfirmedSeq && !gCycle.undo);
    assert(rsc[kRscCtlDataHi/4]==12 && rsc[kRscCtlDataLo/4]==86);
    for(unsigned t=3;t<=6;++t) {
        auto base=kRscTcs+t*gRscLayout.tcs_stride;
        assert(!rsc[(base+gRscLayout.cmd_enable)/4] && !rsc[(base+gRscLayout.wait_for_cmpl)/4]);
    }
}
static void runTrace(unsigned index,unsigned grade,uint64_t shift=0,unsigned fault=0){
    const auto &t=captures[index];
    const bool cableVeto=index==2;
    const unsigned parkedBefore=parks;
    detached=index==1; // false for the real cable veto, including its unknown cause
    loadEdge(t,0);
    ticks=t.prep+shift-1000000;
    arm(grade);
    if(t.rtc)clockSec=t.rtc;
    ticks=t.prep+shift;
    tb710fu_lpm_before_sleep();
    auto &c=gCycle;
    assert(c.requested==300060 && c.experiment==grade && !gExperiment);
    assert(c.required==(grade?4095u:3071u));
    if(cableVeto){
        assert(c.veto==LpmCohort && c.expError==Cable && !c.depth && !c.armed && seconds==2);
    }else{
        assert(!c.veto && c.armed && c.depth==3 && c.rtcStart==t.rtc && c.rtcGoal==t.goal);
        clockSec=t.now;
    }
    at(t.priority+shift);
    PrepareNotice::observe(nullptr,nullptr,kIOMessageSystemWillSleep,nullptr,nullptr,0);
    reads606=0;
    at(t.masked+shift);
    tb710fu_lpm_enter_masked();
    assert(c.maskedAt==t.masked+shift && Journal::get(Journal::PriorityAt)==t.priority+shift);
    if(cableVeto){
        // Only the two reads from sample(first), no ADSP admission was attempted.
        assert(reads606==2 && !c.known && !c.applied && !c.checks && !c.calls && parks==parkedBefore);
    }else{
        assert(c.ok && !c.veto && c.known==2 && !c.awake && (c.ready&AdspRest));
        assert(c.applied==bool(grade) && mm==(grade>=2) && sealed==(grade==3));
        const unsigned count=grade==3?7:3+grade;
        assert(gLastVotesRc==int(count) && gUfsState.parked);
        for(unsigned i=0;i<count;++i){
            auto addr=kRscTcs+5*gRscLayout.tcs_stride+i*gRscLayout.cmd_stride+gRscLayout.cmd_data;
            assert(rsc[addr/4]==wakeWords[i]);
        }
        if(grade)assert(expCheck(c,true));
        if(fault){
            // Change SMEM after the table was armed. The final gate must
            // read it again; a previously set AdspRest bit is insufficient.
            if(fault==1){dsp[4]=dsp[2]+1;dsp[5]=dsp[3];}
            if(fault==2)unstableDsp=true;
            if(fault==3)hasDsp=false;
            assert(!tb710fu_lpm_entry_ok() && c.expError==Hardware && c.veto==LpmCohort && !c.calls);
            assert(fault==1 ? (c.awake&2u) : !(c.known&2u));
            unstableDsp=false;hasDsp=true;
            assert(!tb710fu_lpm_fallback());
            finish();
            assert(!(history.passed&(1u<<grade)));
            return;
        }
        assert(tb710fu_lpm_entry_ok() && c.rtcNow==t.now);
        at(t.invoke+shift);tb710fu_lpm_boundary(1);
        at(t.returned+shift);tb710fu_lpm_boundary(2);
        ++armcpu_sleep_deep[1];++armcpu_sleep_deep[3];
        clockSec=t.goal;alarm[0x104/4]=2;reg[0x18]=2;
        assert(tb710fu_lpm_pmic_should_wake()==2);
    }
    loadEdge(t,1);
    at(c.begin+t.span);
    finish();
    assert(c.end-c.begin==t.span && c.dispatch==(t.invoke?t.invoke+shift:0));
    assert(c.inlineAt==(t.returned?t.returned+shift:0));
    assert(delta(0,t.span).valid && delta(0,t.span).ticks==t.apss);
    assert(!strcmp(subFailure(1,t.span),"active_boundary") && !delta(1,t.span).valid);
    assert(!Journal::get(Journal::Domains+3)); // adsp_valid
    if(cableVeto){
        assert(history.passed==1 && !history.allow(2,60) && !c.rscArmed && !c.rscPayload);
        journalCheck("steps=59 requested=300060 depth=0 veto=19 ");
    }else{
        assert(!c.veto && !c.expError && c.calls==1 && c.rscArmed==2 && c.rscPayload==3);
        assert(c.rscRestored==15 && c.wake==2 && c.irqBits==2 && history.passed&(1u<<grade));
        assert(history.quiet&(1u<<grade));
        journalCheck("steps=63 requested=300060 depth=3 veto=0 ");
    }
    ticks+=hz;
    sysctl_req statsOut{};
    assert(!rawStatsSysctl(nullptr,nullptr,0,&statsOut));
    assert(strstr(statsOut.text," adsp=active_boundary ") && strstr(statsOut.text," inner=zero,zero,zero "));
    assert(strstr(statsOut.text,cableVeto?" late=none ":" late=ok "));
}
int main(){
    init();hasDsp=true;
    stats[18]=0x64736f61;stats[26]=0x64737863;stats[34]=0x20726464;
    gDdrTable.clear();
    gDdrTable.add(0x50000,kVoteNone,wakeWords[0]);
    gDdrTable.add(0x50004,kVoteNone,wakeWords[1]);
    gDdrTable.add(0x50068,kVoteNone,wakeWords[2]);
    checkRest();
    runTrace(0,0);runTrace(1,0);runTrace(2,1);
    puts("Captured inputs: default, baseline, grade-1 pre-veto reproduced");
    uint64_t offset=8000000000ull;
    // Synthetic retries only. Advance timestamps monotonically, replay
    // baseline edge values, and require fresh stage approval for each.
    for(unsigned grade=1;grade<=3;++grade){
        runTrace(1,grade,offset,grade);offset+=2000000000ull;
        if(grade==3){runTrace(1,2,offset);offset+=2000000000ull;}
        runTrace(1,grade,offset);offset+=2000000000ull;
    }
    assert(history.passed==15 && !history.changed);
    puts("Host only: 1/2/3 admitted and ADSP negative controls rejected");
}
"""


class Replay(unittest.TestCase):
    def test_production_cycle(self):
        driver = FIX["m"]["Lpm"]("test_lpm")
        output = driver.run_mock(*model())
        self.assertIn("grade-1 pre-veto reproduced", output)
        self.assertIn("ADSP negative controls rejected", output)

    def test_numeric_fixture_matches_local_seals(self):
        supplied = os.environ.get("PL388_CAPTURE_ROOT")
        root = Path(supplied) if supplied else ROOT.parents[1] / DIR
        if (root / DIR).is_dir():
            root = root / DIR
        if not supplied and not root.is_dir():
            self.skipTest("local PL388 captures unavailable; numeric replay runs independently")
        for seq, (name, (timing, edges)) in enumerate(SAMPLES.items(), 1):
            with self.subTest(name=name):
                item = rpmh.evidence.load(root / name, "after")["item"]
                raw = item["raw"]
                j = rpmh.fields(raw, "lpm_journal")
                c = rpmh.fields(raw, "lpm_cycle")
                s = rpmh.fields(raw, "sleep_stats_raw")
                self.assertEqual(tuple(int(j[k]) for k in TIMES), timing)
                self.assertEqual(tuple(s[k] for k in EDGES), edges)
                self.assertEqual((s["inner"], s["adsp"]), ("zero,zero,zero", "active_boundary"))
                self.assertEqual((c["exp"], c["exp_err"], c["exp_applied"], c["depth"]),
                                 ("1", "2", "0", "0") if seq == 3 else ("0", "0", "0", "3"))
                base, extra, _, _ = rpmh.decode(raw, seq)
                self.assertEqual(tuple(p["wake"] for p in base["plan"]), () if seq == 3 else WAKE[:3])
                rows = {**base["rows"], **extra["rows"]}
                keys = (("usb", 0x300d0), ("camera", 0x50028), ("gpu", 0x30000), ("gpu", 0x30010))
                self.assertEqual(tuple(rows[key]["pre"]["word"] for key in keys), WAKE[3:])


if __name__ == "__main__":
    unittest.main()
