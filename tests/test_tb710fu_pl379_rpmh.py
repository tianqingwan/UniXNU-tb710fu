# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise the production RPMh prepare, readback and unwind using synthetic MMIO."""
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest

LPM = runpy.run_path(str(Path(__file__).with_name("test_tb710fu_lpm377.py")))
PACKAGE = LPM["ROOT"] / "package"


def harness():
    # Same board, timers and firmware callbacks as the complete LPM test.
    # Faults affect the mock register file only, never the owner's decisions.
    source = (PACKAGE / "Tb710fuSleepLpm.cpp").read_text(encoding="utf-8")
    source = source[source.index('extern "C" {'):].replace("weak_import", "weak")
    source = source[:source.index("inline uint32_t rd32")] + r"""
unsigned skipWrite=UINT32_MAX, tearRead=UINT32_MAX, tearCount;
inline uint32_t rd32(volatile uint8_t *b,uint32_t off){
    const unsigned word=readWord(b,off);
    if(b==mem(rsc) && off==tearRead && ++tearCount==2) return word ^ 1u;
    return word;
}
inline void wr32(volatile uint8_t *b,uint32_t off,uint32_t value){
    if(b==mem(rsc) && off==skipWrite && value){ skipWrite=UINT32_MAX; return; }
    writeWord(b,off,value);
}
""" + source[source.index("inline uint16_t le16p"):]
    source = source[:source.index("inline uint64_t qtimerTicks")] + """
inline uint64_t qtimerTicks(){ticks+=192;return ticks;}
""" + source[source.index("inline void spinUs"):]
    return LPM["PRELUDE"] + source + LPM["DRIVER"].split("static void journalCheck")[0] + CASES


CASES = r"""
#include <initializer_list>
static constexpr unsigned bcm=0x50001, fallback=0x63fd4ff5;
static const auto &layout=gRscLayout;
static unsigned at(unsigned t,unsigned c=0){return kRscTcs+t*layout.tcs_stride+c*layout.cmd_stride;}
static uint32_t &word(unsigned off){assert(off<sizeof(rsc) && off%4==0);return rsc[off/4];}
static void active(unsigned t,unsigned c,unsigned addr,unsigned data){
    word(at(t)+layout.cmd_enable)|=1u<<c;
    word(at(t,c)+layout.cmd_msgid)=kMsgWrite|kMsgAnswer;
    word(at(t,c)+layout.cmd_addr)=addr;
    word(at(t,c)+layout.cmd_data)=data;
}
static void begin(){
    assert(gPhase==LpmIdle && !gPoison);
    tb710fu_lpm_before_sleep();
    assert(gCycle.depth==3 && !gWakeKnownCount && !gWakeTemplateCount);
    tb710fu_lpm_enter_masked();
}
static void end(){
    tb710fu_lpm_exit_masked();
    tb710fu_lpm_complete();
    assert(gPhase==LpmIdle && !gCycle.undo && !gPoison && !mode && !gVotesActive);
    assert(!gUfsState.parked && !gUfsState.clksGated && parks==exits);
    assert(word(kRscCtlDataLo)==86 && word(kRscCtlDataHi)==12);
    for(unsigned t=3;t<7;++t){
        assert(word(at(t)+layout.cmd_enable)==0);
        assert(word(at(t)+layout.wait_for_cmpl)==t+10);
    }
}
static void reject(int expected){
    begin();
    assert(!tb710fu_lpm_entry_ok() && gCycle.veto==LpmTcs && gLastVotesRc==expected);
    assert(!(gCycle.ready&TcsWritten) && !gVotesActive && !gCycle.tables && !gCycle.deadline);
    assert(!mode && !gUfsState.parked && !gWakeKnownCount && !gWakeTemplateCount);
    end();
}
static void accept(unsigned known,unsigned first){
    begin();
    assert(tb710fu_lpm_entry_ok() && gVotesActive && gLastVotesRc==3);
    assert(gWakeKnownCount==known && gWakeTemplateCount==3-known);
    assert(word(at(5)+layout.cmd_data)==first && gDdrTable.v[0].wakeVal==fallback);
    assert(word(kRscCtlDataLo)==UINT32_MAX && word(kRscCtlDataHi)==0x80ffffffu);
    end();
}
static void lost(unsigned off,int expected){
    skipWrite=off;
    reject(expected);
    assert(skipWrite==UINT32_MAX);
}
static void corruptAfterReturn(unsigned off,int expected){
    begin();
    assert(tb710fu_lpm_entry_ok());
    word(off)^=1u;
    assert(rpmhVerifyArmed()==expected);
    assert(!tb710fu_lpm_entry_ok() && gCycle.veto==LpmTcs);
    assert(!tb710fu_lpm_fallback());
    assert(!mode && !gUfsState.parked && !gVotesActive && !gCycle.tables);
    end();
}
int main(){
    init();
    for(unsigned t=3;t<7;++t) word(at(t)+layout.wait_for_cmpl)=t+10;
    gDdrTable.clear();
    for(unsigned i=0;i<3;++i) assert(gDdrTable.add(bcm+i,kVoteNone,fallback+i)==int(i));
    // Disabled slots and previous cycles cannot supply wake data.
    active(0,1,bcm,0x20000022);
    word(at(0)+layout.cmd_enable)=0;
    accept(0,fallback);
    word(at(0)+layout.cmd_enable)=2;
    accept(1,0x60000022);
    sysctl_req buf{};
    assert(!lpmSubsSysctl(nullptr,nullptr,0,&buf));
    assert(strstr(buf.text,"wake_known=1 wake_template=2 "));
    word(at(0)+layout.cmd_enable)=0;
    accept(0,fallback);
    active(0,0,bcm+1,0x20000055);
    accept(1,fallback); // slot 1 is still disabled
    word(at(0)+layout.cmd_enable)=2;
    active(1,15,bcm,0x60000022);
    accept(1,0x60000022); // duplicate, BCM commit bit already set
    active(1,15,bcm,0x20000033);
    reject(-18);
    active(1,15,bcm,kVoteNone);
    reject(-18);
    active(0,1,bcm,kVoteNone);
    active(1,15,bcm,0x20000022);
    reject(-18);
    active(0,1,bcm,0x20000022);
    word(at(1)+layout.cmd_enable)=0;
    tearRead=at(0,1)+layout.cmd_data;
    reject(-18);
    tearRead=at(0)+layout.cmd_enable;tearCount=0;
    reject(-16);
    tearRead=UINT32_MAX;
    word(at(0)+layout.status)=0;
    reject(-16);
    word(at(0)+layout.status)=1;
    word(at(0,1)+layout.cmd_msgid)=8; // read
    accept(0,fallback);
    active(0,1,bcm,0x22); // BCM valid bit clear
    accept(0,fallback);
    active(0,1,bcm,UINT32_MAX);
    reject(-18);
    word(at(0)+layout.cmd_enable)=0;
    word(at(3)+layout.status)=UINT32_MAX;
    reject(-16);
    word(at(3)+layout.status)=1;
    lost(kRscCtlDataLo,-20);
    lost(kRscCtlDataHi,-20);
    for(auto t:{3u,5u}){
        for(auto field:{layout.cmd_msgid,layout.cmd_addr,layout.cmd_data}){
            const unsigned off=at(t,2)+field;
            word(off)=0;
            lost(off,-19);
        }
        lost(at(t)+layout.cmd_enable,-17);
    }
    lost(at(5)+layout.wait_for_cmpl,-17);
    // Inline returns must not resample an active command or silently repair
    // the frozen table if hardware changes while the CPU is suspended.
    active(2,0,bcm,0x20000066);
    begin();
    assert(tb710fu_lpm_entry_ok());
    word(at(2,0)+layout.cmd_data)=0x20000077;
    assert(tb710fu_lpm_entry_ok() && word(at(5)+layout.cmd_data)==0x60000066);
    end();
    word(at(2)+layout.cmd_enable)=0;
    corruptAfterReturn(at(3,1)+layout.cmd_msgid,-19);
    corruptAfterReturn(at(5,2)+layout.cmd_data,-19);
    corruptAfterReturn(at(3)+layout.cmd_enable,-17);
    corruptAfterReturn(at(5)+layout.wait_for_cmpl,-17);
    corruptAfterReturn(kRscCtlDataLo,-20);
    gSleepRpmhMode=0;
    begin();
    assert(!gCycle.tables && !gVotesActive && tb710fu_lpm_entry_ok());
    word(at(5,2)+layout.cmd_data)^=1u;
    assert(tb710fu_lpm_entry_ok());
    end();
    corruptAfterReturn(kRscCtlDataHi,-20);
    // Second set, bit 31 of the unique-address mask, and real ARC values.
    gSleepRpmhMode=2;
    hasDsp=true;dsp[1]=1;dsp[2]=11;dsp[4]=7;
    for(unsigned i=0;i<32;++i) assert(gBusTable.add(0x30000+i,0,7)==int(i));
    active(2,0,0x3001f,5);
    begin();
    assert(tb710fu_lpm_entry_ok() && gLastVotesRc==32);
    assert(gWakeKnownCount==1 && gWakeTemplateCount==31 && word(at(6,15)+layout.cmd_data)==5);
    for(unsigned t=3;t<7;++t) assert(word(at(t)+layout.cmd_enable)==0xffff);
    end();
    word(at(6,15)+layout.cmd_data)=0;
    lost(at(6,15)+layout.cmd_data,-19);
    assert(gBusTable.add(0x3001f,0,8)<0);
    reject(-18);
    // A failed CONTROL rollback must poison further deep attempts.
    gSleepRpmhMode=1;
    begin();
    assert(tb710fu_lpm_entry_ok());
    skipWrite=kRscCtlDataHi;
    tb710fu_lpm_exit_masked();
    tb710fu_lpm_complete();
    assert((gCycle.undo&LpmDeadline) && (gPoison&LpmDeadline));
    assert(control(300015)==EBUSY);
}
"""


class Rpmh(unittest.TestCase):
    def test_cycle_vote_sources_payload_and_unwind(self):
        flags = ["-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-no-pie"]
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "rpmh.cpp"
            source.write_text(harness(), encoding="utf-8")
            exe = source.with_suffix("")
            subprocess.run([os.getenv("CXX", "c++"), "-std=c++17", "-O2", "-UNDEBUG",
                            *(flags if os.getenv("LPM_SANITIZE") else []), "-I", str(PACKAGE),
                            str(source), "-x", "c++", str(PACKAGE/"Tb710fuA750/QcomRpmh.c"),
                            "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True, timeout=15)


if __name__ == "__main__":
    unittest.main()
