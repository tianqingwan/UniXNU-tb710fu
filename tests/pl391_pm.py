# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Link the production LPM owner against synthetic DRV2, RTC, GPU and UFS."""
import runpy
import unittest
from pathlib import Path

fixture = runpy.run_path(str(Path(__file__).with_name("test_tb710fu_pl388_experiment.py")))
io = r"""
static bool lostIrq, lostDone, lostWrite, noIdle, iris, denyIris, dirtyWait, missCleanup;
#define alarm posix_alarm
#include <sys/wait.h>
#include <unistd.h>
#undef alarm
static bool needRepair, pendingWifi, pendingGpu, stuckEnable, stuckWait;
static unsigned triggers, restoredBcm, lastCmd, busCredits, awake, failedOnce;
static unsigned off(unsigned set,unsigned rel){return (0xd00+set*672+rel)/4;}
"""
pre = fixture["pre"].replace("void writeWord(",io+"void writeWord(").replace(
    "if(base==mem(hc)){", r"""
 if(base==mem(hc) && off==0x90 && val==0x18 && needRepair) assert(restoredBcm);
 if(base==mem(rsc)){
   const unsigned at=0xd00+672*2;
   if(off==0xd08){
     if(!missCleanup)data[0xd04/4]&=~val;
     return;
   }
   if(lostWrite && off==at+0x38)return;
   if(stuckEnable && off==0xd00+672*3+0x2c && !val)return;
   if(stuckWait && off==0xd00+672*5+0x20 && !val)return;
   if(dirtyWait && off==0xd00+672*5+0x20 && val)return;
   if(off==at+0x24 && val==0x1010000u){
     ++triggers;
     assert(!(data[0xd04/4]&4) && (data[0xd00/4]&4));
     unsigned wmask=data[(at+0x20)/4];
     unsigned emask=data[(at+0x2c)/4];
     assert(emask && wmask && (wmask & ~emask) == 0);
     if(noIdle)data[(at+0x28)/4]=0;
     if(!lostIrq)data[0xd04/4]|=4;
     bool bcm=false;
     for (unsigned j=0;emask>>j;++j) {
       const unsigned c=at+j*24;
       const unsigned a=data[(c+0x38)/4];
       const unsigned d=data[(c+0x3c)/4];
       const bool w=(a>>16)!=5 || (d&(1u<<30))!=0;
       assert(w == (((wmask>>j)&1u)!=0));
       assert(data[(c+0x34)/4]==(w ? 0x10108u : 0x10008u));
       assert(a!=0x30080);
       if(j)assert((a>>16)==(lastCmd>>16));
       bcm=(a>>16)==5; lastCmd=a;
       data[(c+0x40)/4]=lostDone||failedOnce ? 0x100 : (w ? 0x10100 : 0x100);
     }
     if (bcm && !lostDone && !lostIrq && !failedOnce) ++restoredBcm;
     if(failedOnce)--failedOnce;
   }
 }
 if(base==mem(hc)){""")

code=fixture["code"].split("void ledger()")[0].replace(
    " return compatible;",r"""
 if (level>=4) {
    out->cx=9;out->mx=8;out->mxc=5;out->mm1=0x60000001;
    out->sh1=0x20000001;out->sn0=0x60004001;out->sn2=0x60710528;
    out->cn0=0x60000001;out->qup1=0x20004001;
    out->mc0=0x627e49f9;out->sh0=0x627109c4;out->acv=0x60000000;
    const uint8_t v[]={0,1,12,4,4,1,3,3,5,5}; // synthetic grouping stress
    memcpy(out->vcd,v,sizeof(v));
 }
 return compatible;""")+r"""
extern "C" {
int tb710fu_lpm_iris_hold(unsigned mxc) {
 assert(mm&&!iris); if(denyIris)return 0;iris=true;
 assert(mxc==(gCycle.experiment!=6));return 1;
}
int tb710fu_lpm_iris_idle(){return iris && !denyIris;}
unsigned tb710fu_lpm_iris_status(){return denyIris?32:1;}
void tb710fu_lpm_iris_release(){assert(mm&&iris&&!gUfsState.parked);iris=false;}
int tb710fu_wifi_b_busy(){return pendingWifi;}
int tb710fu_a750_slumber_busy(){return pendingGpu;}
int tb710fu_wifi_b_test(unsigned a){awake=a;return 1;}
int tb710fu_wifi_b_qualified(unsigned b){return (busCredits&(1u<<b))!=0;}
}
int drill(int value){sysctl_req req{&value,4,{}};return wifiTestSysctl(nullptr,nullptr,0,&req);}
void ext(unsigned level) {
 assert(!control(300060));
 assert(set(gCycle.seq,1)==0);
 if(level==6)assert(!set(1,2));
 else assert(!set(level));
 assert(gExperiment==level);
}
void status(unsigned grade,unsigned count) {
 assert(tb710fu_lpm_entry_ok());
 auto &p=gCycle.wakeProof;
 assert(p.mask==((1u<<count)-1u)&&gCycle.experiment==grade&&iris&&sealed);
 assert((grade==5 && p.preflight==127) || (grade!=5 && !p.preflight));
 assert(rsc[off(5,0x20)]==TbRscWake::waitMask(experimentTable,0,count) && rsc[off(5,0x2c)]==p.mask);
 assert(!rsc[off(3,0x20)]&&rsc[off(3,0x2c)]==p.mask);
 for(unsigned i=0;i<count;++i) {
   const unsigned arcs=grade==6?3:4;
   const auto& v=experimentTable.v[i];
   const unsigned slot=i<arcs?count-1-i:i-arcs;
   assert(rsc[off(3,slot*24+0x38)]==v.addr && rsc[off(3,slot*24+0x3c)]==v.sleepVal);
   assert(rsc[off(5,i*24+0x38)]==v.addr && rsc[off(5,i*24+0x3c)]==v.wakeVal);
   assert(v.addr!=0x30080);
   if(v.addr==0x50028){
      assert(experimentTable.v[i+1].addr==0x5002c);
      assert(v.wakeVal==0x20080020 && !v.sleepVal);
      assert(experimentTable.v[i+1].wakeVal==0x60000001);
   }
 }
}
void run(unsigned level,unsigned fault) {
 ext(level);
 for(unsigned j=0;j<16;++j)rsc[off(5,j*24+0x40)]=fault==2?0x10100u:0;
 enter(level);tb710fu_lpm_notice_done();
 unsigned count=level==6?8:level==4?9:14;
 status(level,count);
 for(unsigned i=0;i<count;++i)rsc[off(5,i*24+0x40)]=0x10100;
 if(fault==1)rsc[off(5,0x40)]=0x100;
 if(fault==3)rsc[off(5,0x38)]^=4;
 if(fault==4)rsc[off(5,0x20)]=0;
 if(fault==5){rsc[off(5,0x40)]=0xffffffff; failedOnce=1;}
 if(fault==6){
   tb710fu_lpm_boundary(1);tb710fu_lpm_boundary(2);
   ++armcpu_sleep_deep[1];++armcpu_sleep_deep[3];
   assert(tb710fu_lpm_entry_ok());
 }
 const bool expectRepair = fault!=0 && fault!=2 && fault!=6;
 needRepair=expectRepair; restoredBcm=0;
 end(true);ticks+=hz;needRepair=false;
 const auto &p=gCycle.wakeProof;
 assert(!iris&&p.restored==(expectRepair?2u:1u));
 assert(p.returns==gCycle.calls && p.returns==(fault==6?2u:1u));
 assert(p.repairs==(expectRepair?1u:0u));
 assert(!p.rc && !p.cleanup && !gCycle.expError && (history.passed&(1u<<level)));
 if(expectRepair)assert(p.repair==p.mask);
 assert(!rsc[off(2,0x2c)]&&rsc[off(0,0)]==2 && rsc[off(2,0x20)]==3);
 sysctl_req req{};assert(!wakeProofStatus(nullptr,nullptr,0,&req));
}
int main(){
 init();hasDsp=true;dsp[1]=1;dsp[2]=11;dsp[4]=7;
 stats[18]=0x64736f61; stats[26]=0x64737863; stats[34]=0x20726464;
 gDdrTable.clear();gDdrTable.add(0x50000,kVoteNone,0x63fd4ff5);
 gDdrTable.add(0x50004,kVoteNone,0x63e80fa0);gDdrTable.add(0x50068,kVoteNone,kVoteNone);
 assert(drill(1)==EBUSY && drill(5)==EINVAL);
 proofs.singles=4;pendingGpu=true;assert(drill(1)==EBUSY);pendingGpu=false;
 pendingWifi=true;assert(drill(1)==EBUSY && control(300060)==EBUSY);pendingWifi=false;
 assert(!drill(1)&&awake==1&&!drill(2)&&awake==2);
 assert(drill(3)==EBUSY&&!busAllowed(2));
 busCredits=4;assert(busAllowed(2)&&!busAllowed(3));
 proofs.singles|=8;assert(!drill(3)&&!drill(4));busCredits|=8;assert(busAllowed(3));
 proofs={};
 good(0);good(1);good(2);good(3);
 assert(!control(300060)&&drill(1)==EBUSY);
 assert(set(6)==EINVAL && set(5)==EPERM);
 assert(!set(gCycle.seq,1)&&set(4)==EBUSY&&set(5)==EBUSY);
 assert(!set(1,2)&&!set(0,2)&&!gExperiment&&!control(0));
 rsc[off(0,0)]=2; rsc[off(2,0x20)]=3;
 run(6,0);
 assert(!control(300060)&&!set(gCycle.seq,1)&&set(5)==EBUSY&&!control(0));
 run(4,1);
 for(unsigned fault=0;fault<=6;++fault)run(5,fault);
 MaskedRsc io;TbRscWake::Proof proof{};unsigned verified=0;
 auto retry=[&](){return TbRscWake::replay(io,gRscLayout,experimentTable,verified,proof);};
 lostWrite=true;assert(retry()==-4&&!verified);lostWrite=false;
 lostDone=true;assert(retry()==-7&&!verified);lostDone=false;
 lostIrq=true;assert(retry()==-6&&!verified);lostIrq=false;
 rsc[off(0,4)]=4;assert(retry()==-2);rsc[off(0,4)]=0;
 rsc[off(2,0x2c)]=1;assert(retry()==-2);rsc[off(2,0x2c)]=0;
 rsc[off(2,0x24)]=1;assert(retry()==-2);rsc[off(2,0x24)]=0;
 assert(!retry()&&verified==16383);
 missCleanup=true;assert(retry()==-8&&proof.cleanup);missCleanup=false;rsc[off(0,4)]=0;
 // A missing completion during admission cannot arm either table.
 const auto approved=gCycle;const auto eligibility=history;
 ext(5);lostDone=true;enter(5);lostDone=false;
 assert(!gCycle.ok && !gCycle.tables && gCycle.expError==ActiveProof);
 end(false);gCycle=approved;history=eligibility;
 // A lost WAIT write must not let the sleep set run alone.
 ext(5);dirtyWait=true;enter(5);
 assert(!gCycle.ok && !gCycle.applied && !gCycle.tables);
 dirtyWait=false;end(false);
 assert(!iris&&!mm&&!sealed&&parks==exits);
 // Terminal proof loss: test the quarantine BEFORE the fatal exit.
 gCycle=approved;history=eligibility;
 for(unsigned kind=0;kind<4;++kind) {
   const auto pid=fork(); assert(pid>=0);
   if(!pid) {
     ext(5);enter(5);status(5,14);tb710fu_lpm_boundary(1);
     unsigned up=exits;
     if(kind==0){rsc[off(5,0x40)]=0;lostDone=true;}
     if(kind==1)rsc[off(5,0x28)]=0;
     if(kind==2)stuckEnable=true;
     if(kind==3)stuckWait=true;
     assert(unwindMasked()==1&&gCycle.expError==WakeProof&&gPoison);
     assert(gCycle.wakeProof.rc==(kind==0?-7:kind==1?-10:-12));
     if(kind<2)assert(!gCycle.wakeProof.restored);
     releaseExperiment(gCycle);
     assert(iris && mm && gUfsState.parked && exits==up);
     _exit(0);
   }
   int st=0;
   assert(waitpid(pid,&st,0)==pid && WIFEXITED(st) && !WEXITSTATUS(st));
 }
 puts("PL391 7/8/9/14 pairs, IRQ, stale, partial, retry, inline, cancel and UFS order PASS");
}
"""

class Pm(unittest.TestCase):
    def test_masked(self):
        output=fixture["m"]["Lpm"]("test_lpm").run_mock(pre,code)
        self.assertIn("UFS order PASS",output)

if __name__=="__main__":
    unittest.main()
