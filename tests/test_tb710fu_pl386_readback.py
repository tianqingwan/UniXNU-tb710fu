# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Run production LPM code and inspect its RSC fields over synthetic register files."""
from pathlib import Path
import runpy
import sys
import unittest

BASE = runpy.run_path(str(Path(__file__).with_name("test_tb710fu_lpm377.py")))
sys.path.insert(0, str(BASE["ROOT"] / "tools"))
import tb710fu_pl386_rpmh as audit


# Interpose only on the fixture's MMIO, not any retention or PM decision.
PRELUDE = BASE["PRELUDE"].replace("uint32_t readWord(", """
unsigned reads[16384], writes[16384];
unsigned skipOff=UINT32_MAX, skipValue=0, remaining=0;
uint32_t readWord(""").replace(" return reinterpret_cast<volatile uint32_t*>(base)[off/4];", """
 if(base==mem(rsc)){ assert(off<sizeof(rsc)); ++reads[off/4]; }
 return reinterpret_cast<volatile uint32_t*>(base)[off/4];""").replace(" if(base==mem(hc)){", """
 if(base==mem(rsc)){
   assert(off<sizeof(rsc)); ++writes[off/4];
   if(remaining && off==skipOff && val==skipValue){--remaining;return;}
 }
 if(base==mem(hc)){""")

DRIVER = BASE["DRIVER"].split("static void journalCheck")[0] + r"""
static const auto &layout=gRscLayout;
static unsigned addr(unsigned t,unsigned slot=0){
    return kRscTcs+t*layout.tcs_stride+slot*layout.cmd_stride;
}
static unsigned &word(unsigned offset){
    assert(offset<sizeof(rsc) && !(offset&3));
    return rsc[offset/4];
}
static void active(unsigned t,unsigned slot,unsigned reg,unsigned value){
    word(addr(t)+layout.cmd_enable)|=1u<<slot;
    word(addr(t,slot)+layout.cmd_msgid)=kMsgWrite|kMsgAnswer;
    word(addr(t,slot)+layout.cmd_addr)=reg;
    word(addr(t,slot)+layout.cmd_data)=value;
}
static void dump(const char *tag){
    sysctl_req buf{};
    assert(!Journal::read(nullptr,nullptr,0,&buf));
    printf("RSC %s %s\n",tag,buf.text);
}
static void begin(){
    assert(!gPoison && gPhase==LpmIdle);
    tb710fu_lpm_before_sleep();
    tb710fu_lpm_enter_masked();
}
static void dispatch(){
    assert(tb710fu_lpm_entry_ok());
    tb710fu_lpm_boundary(1); ++armcpu_sleep_deep[1];
    tb710fu_lpm_boundary(2); ++armcpu_sleep_deep[3];
}
static void end(const char *tag){
    tb710fu_lpm_exit_masked();
    tb710fu_lpm_complete();
    dump(tag);
    assert(!remaining && gPhase==LpmIdle && !gCycle.undo && !gPoison && !gVotesActive);
    for(unsigned t=3;t<7;++t){
        assert(!word(addr(t)+layout.cmd_enable));
        assert(word(addr(t)+layout.wait_for_cmpl)==t+10);
    }
}
static void drop(unsigned off,unsigned value,unsigned count){
    skipOff=off; skipValue=value; remaining=count;
}
int main(){
    init();
    dump("boot");
    for(unsigned t=3;t<7;++t) word(addr(t)+layout.wait_for_cmpl)=t+10;
    gDdrTable.clear();
    for(unsigned i=0;i<3;++i) assert(gDdrTable.add(0x50000+4*i,kVoteNone,0x60000100+i)==int(i));
    active(0,1,0x50000,0x20000022);  // normalized valid vote
    active(1,15,0x50004,kVoteNone);  // enabled clear, retain template
    active(2,0,0x50088,0x20000033);  // outside this plan
    begin();
    assert(word(addr(5)+layout.cmd_data)==0x60000022);
    assert(word(addr(5,1)+layout.cmd_data)==0x60000101);
    dump("entry");
    dispatch();
    dump("allowed");
    // Inline re-entry must recheck the frozen table, never resample ACTIVE.
    word(addr(0,1)+layout.cmd_data)=0x60000088;
    dispatch();
    assert(word(addr(5)+layout.cmd_data)==0x60000022);
    end("inline");
    for(unsigned t=0;t<3;++t){
        assert(reads[(addr(t)+layout.cmd_enable)/4]==2);
        assert(!writes[(addr(t)+layout.cmd_enable)/4]);
        word(addr(t)+layout.cmd_enable)=0;
    }
    assert(reads[(addr(0,1)+layout.cmd_data)/4]==2);
    assert(reads[(addr(5)+layout.cmd_data)/4]==4);
    assert(writes[(addr(5)+layout.cmd_data)/4]==1);
    tb710fu_lpm_before_sleep();
    dump("prepare");
    tb710fu_lpm_complete();
    dump("cancel");
    // Disabled stale slots are ignored. A single lost clear must retry.
    begin();dispatch();drop(addr(3)+layout.cmd_enable,0,1);end("retry");
    assert(reads[(addr(0)+layout.cmd_enable)/4]==3);
    assert(reads[(addr(0,1)+layout.cmd_data)/4]==2);
    // One payload write never reached the controller. No enable or admission.
    word(addr(5,1)+layout.cmd_data)=0;
    drop(addr(5,1)+layout.cmd_data,0x60000101,1);
    begin();
    assert(gLastVotesRc==-19 && !tb710fu_lpm_entry_ok() && gCycle.veto==LpmTcs);
    end("lost");
    // A later mismatch must not increment either successful verification count.
    begin();dispatch();
    word(addr(5)+layout.cmd_data)^=1u;
    assert(!tb710fu_lpm_entry_ok() && gCycle.veto==LpmTcs);
    assert(!tb710fu_lpm_fallback());
    end("changed");
    // Keep the observed bad value for forensics, never the expected mask.
    for(unsigned wait=0;wait<2;++wait){
        begin();dispatch();
        word(addr(5)+(wait?layout.wait_for_cmpl:layout.cmd_enable))=5;
        assert(!tb710fu_lpm_entry_ok() && gCycle.veto==LpmTcs && gLastVotesRc==-17);
        assert(!tb710fu_lpm_fallback());
        end(wait?"wait_bad":"enable_bad");
    }
    // A contradictory ACTIVE scan never qualifies as a complete snapshot.
    active(0,1,0x50000,0x20000022);
    active(1,1,0x50000,kVoteNone);
    begin();
    assert(gLastVotesRc==-18 && !tb710fu_lpm_entry_ok());
    end("conflict");
    word(addr(0)+layout.cmd_enable)=word(addr(1)+layout.cmd_enable)=0;
    // Permanent lost wait restore: retain the failed group in stage 8 and poison.
    begin();dispatch();drop(addr(5)+layout.wait_for_cmpl,15,2);
    tb710fu_lpm_exit_masked();
    tb710fu_lpm_complete();
    assert(!remaining && (gCycle.undo&LpmVotes) && (gPoison&LpmVotes));
    assert(control(300015)==EBUSY);
    dump("poison");
}
"""


class Readback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        output = BASE["Lpm"]().run_mock(PRELUDE, DRIVER)
        cls.samples = {}
        for line in output.splitlines():
            if line.startswith("RSC "):
                _, name, journal = line.split(" ", 2)
                src = dict(lpm_journal=journal)
                cls.samples[name] = audit.fields(src, "lpm_journal"), audit.registers(src)

    def test_capture_and_inline(self):
        for name, count in (("allowed", 1), ("inline", 2)):
            j, hw = self.samples[name]
            self.assertEqual((hw["snap"], hw["seen"], hw["clear"]), (1, 1, 2))
            self.assertEqual([hw["a%d" % i] for i in range(3)], [2, 32768, 1])
            self.assertEqual([hw["en%d" % i] for i in range(4)], [7, 0, 7, 0])
            self.assertEqual([hw["wait%d" % i] for i in range(4)], [0, 0, 7, 0])
            self.assertEqual((hw["payload"], hw["armed"]), (count + 2, count + 1))
            if name != "inline":
                self.assertEqual((hw["unwind"], hw["restored"]), (0, 0))
        result = audit.hardware(j, hw, dict(plan=[dict(addr=0x50000 + 4*i, wake=0x60000022)
                                                   for i in range(3)], calculated=dict(active_mask=1)))
        self.assertEqual(result["status"], "readback_verified")

    def test_actual_masks_on_refusal(self):
        for name, key in (("wait_bad", "wait2"), ("enable_bad", "en2")):
            j, hw = self.samples[name]
            self.assertEqual(hw[key], 5)
            self.assertNotEqual(j["veto"], "0")
            self.assertEqual((hw["payload"], hw["armed"], hw["restored"]), (3, 2, 15))

    def test_reset(self):
        for name in ("boot", "prepare", "cancel"):
            _, hw = self.samples[name]
            self.assertEqual(hw, {k: int(k == "v") for k in audit.RSC})
        _, hw = self.samples["conflict"]
        self.assertEqual((hw["snap"], hw["payload"], hw["armed"], hw["unwind"]), (0, 0, 0, 0))

    def test_recovery(self):
        for name, counts in (("retry", (3, 2, 2, 15)), ("lost", (0, 0, 1, 15)),
                             ("changed", (3, 2, 1, 15)), ("poison", (3, 2, 2, 11))):
            j, hw = self.samples[name]
            self.assertEqual(tuple(hw[k] for k in ("payload", "armed", "unwind", "restored")),
                             counts, name)
            self.assertEqual(j["stage"], "8" if name == "poison" else "6")
            self.assertEqual((hw["seen"], hw["clear"], hw["a0"], hw["a1"], hw["a2"]),
                             (0, 0, 0, 0, 0))


if __name__ == "__main__":
    unittest.main()
