# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Link the real PL381 LPM hooks with the memory-only PL377 board."""
from pathlib import Path
import runpy
import unittest

BASE = runpy.run_path(str(Path(__file__).with_name("test_tb710fu_lpm377.py")))
HOOKS = r"""
static int wifiOk=1, wifiBad=0;
static unsigned armedCount, completeCount, prepSeq, endSeq;
static char wire[20][849];
static unsigned frames;
extern "C" int tb710fu_wifi_sleep_ready(){return wifiOk;}
extern "C" int tb710fu_wifi_sleep_fault(){return wifiBad;}
extern "C" void tb710fu_cdc_log_tap_append(const char *line, size_t n) {
    assert(frames<20 && n<sizeof(wire[0]) && n>10 && !memcmp(line,"\nPL381 ",7));
    const char *end=(const char *)memchr(line+1,'\n',n-1);
    assert(end && end>=line+9 && !memcmp(end-8," end=381\n",9));
    if (end+1!=line+n) {
        assert(line+n-end>18 && !memcmp(end+1,"PL382 ",6));
        assert(!memcmp(line+n-9," end=382\n",9));
    }
    memcpy(wire[frames],line,n);
    wire[frames++][n]=0;
}
extern "C" void tb710fu_rpmh_catalog(const uint8_t *,size_t){}
extern "C" void tb710fu_rpmh_prepare(unsigned seq){prepSeq=seq;}
extern "C" void tb710fu_rpmh_capture(unsigned seq,const TbRpmhPlan *plan,uint32_t known,unsigned n) {
    assert(seq==prepSeq && n==3 && known==0 && plan[0].addr==1);
    ++armedCount;
}
extern "C" void tb710fu_rpmh_complete(unsigned seq,unsigned veto,unsigned undo) {
    assert(!undo && seq==prepSeq && (wifiOk&&!wifiBad ? !veto : veto==LpmWifi));
    ++completeCount;
    endSeq=seq;
}
int main(){
    init();
    assert(Journal::bootEpoch());
    wifiOk=0;
    tb710fu_lpm_before_sleep();assert(!gCycle.veto);
    tb710fu_lpm_enter_masked();assert(!tb710fu_lpm_entry_ok());
    finish();assert(gCycle.veto==LpmWifi && !armedCount && endSeq==1);
    frames=0;
    tb710fu_lpm_before_sleep();assert(!gCycle.veto);
    wifiOk=1; // worker completed after the board notice
    tb710fu_lpm_enter_masked();
    assert(armedCount==1 && tb710fu_lpm_entry_ok());
    wifiOk=0;assert(!tb710fu_lpm_entry_ok() && gCycle.veto==LpmWifi);
    assert(!tb710fu_lpm_fallback());finish();assert(completeCount==2);
    frames=0;wifiOk=1;
    tb710fu_lpm_before_sleep();tb710fu_lpm_enter_masked();
    assert(tb710fu_lpm_entry_ok());
    tb710fu_lpm_boundary(1);tb710fu_lpm_boundary(2);
    assert(tb710fu_lpm_entry_ok());
    tb710fu_lpm_boundary(1);tb710fu_lpm_boundary(3);
    assert(gCycle.dispatch<gCycle.inlineAt && gCycle.inlineAt<gCycle.resetAt);
    armcpu_sleep_deep[1]+=2;armcpu_sleep_deep[2]++;armcpu_sleep_deep[3]++;
    finish();
    assert(completeCount==3 && frames==7);
    assert(strstr(wire[0]," stage=1 ") && strstr(wire[0]," arm_done=0 "));
    assert(strstr(wire[1]," stage=1 ") && strstr(wire[1]," arm_done=1 "));
    assert(strstr(wire[6]," stage=6 ") && strstr(wire[6]," att=2 pd=1 inl=1 err=0 "));
    assert(strstr(wire[4],"\nPL382 R=") && strstr(wire[5],"\nPL382 U="));
    assert(strstr(wire[6],"\nPL382 U="));
    journalCheck(" calls=2 ");
    journalCheck(" ufs_step=0 ");
    journalCheck(" ufs_exits=1 ");
    frames=0;wifiBad=1;
    ordinary();assert(gCycle.veto==LpmWifi && recoveryFaults()==4);
    assert(completeCount==4);
    puts("PL381 integrated hooks checked");
}
"""

class Board(BASE["Lpm"]):
    def test_lpm(self):
        prelude = BASE["PRELUDE"] + '\n#include "Tb710fuRpmhTrace.h"\n'
        driver = BASE["DRIVER"].split("int main(){")[0]+HOOKS
        self.assertIn("PL381 integrated hooks checked", self.run_mock(prelude, driver))


if __name__ == "__main__":
    unittest.main()
