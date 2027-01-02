# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Production PL388 PM transaction under synthetic MMIO only."""
import runpy
import unittest
from pathlib import Path

m=runpy.run_path(str(Path(__file__).with_name("test_tb710fu_lpm377.py")))
pre=m["PRELUDE"]+r"""
#include <initializer_list>
#define PL388_EXPERIMENT_FIXTURE 1
#define TB710FU_LPM_PRIORITY_HOOK 1
struct IOService {};
using natural_t=unsigned;
using vm_size_t=size_t;
constexpr unsigned kIOMessageSystemWillSleep=0x101;
#define registerPrioritySleepWakeInterest(...) ((void*)1)
"""
code=m["DRIVER"].split("static void publishTestPair")[0]+r"""
#include "Tb710fuRpmhExperiment.h"
bool detached=true, compatible=true, mm=false, sealed=false, rails=true, cameraBusy=false;
unsigned epoch=0, sealCount=0;
extern "C" {
int tb710fu_a750_boot_rails(unsigned*x,unsigned*y){*x=9;*y=8;return rails;}
int tb710fu_a750_exp_seal(unsigned q){
 assert(gPhase==LpmMasked && !sealed && gUfsState.parked && q==gCycle.seq);
 if(!gpu)return 0;
 sealed=true;epoch=q;++sealCount;return 1;
}
int tb710fu_a750_exp_ready(unsigned q,unsigned*x,unsigned*y){
 return sealed && q==epoch && gpu && tb710fu_a750_boot_rails(x,y);
}
int tb710fu_a750_exp_release(unsigned q){assert(sealed&&epoch==q);sealed=false;return rails;}
int tb710fu_lpm_unplugged(){return detached;}
int tb710fu_lpm_mm_hold(){assert(!mm);return mm=!cameraBusy;}
int tb710fu_lpm_mm_idle(){return mm && !cameraBusy;}
void tb710fu_lpm_mm_release(){assert(mm);mm=false;}
int tb710fu_rpmh_exp_votes(unsigned seq,unsigned level,TbExp::Votes *out){
 assert(seq==gCycle.seq);
 *out={3,level>=2?0x60080020u:0,level==3?9u:0,level==3?8u:0};
 return compatible;
}
}
int set(int val,int confirm=0){
 sysctl_req r{&val,4,{}};
 return expSysctl(nullptr,nullptr,confirm,&r);
}
void arm(int grade){
 clockSec=10;
 assert(!control(300060));
 if(grade==3){
   assert(set(3)==EPERM);
   assert(set(gCycle.seq+1,1)==EINVAL);
   assert(!set(gCycle.seq,1));
 }
 if(grade)assert(!set(grade));
 sysctl_req r{};
 assert(!expSysctl(nullptr,nullptr,0,&r)&&readValue==grade);
 if(grade)assert(set(grade)==EBUSY);
}
constexpr uint64_t hz=19200000;
void enter(unsigned grade){
 tb710fu_lpm_before_sleep();
 assert(gCycle.experiment==grade && !gExperiment && !gConfirmedSeq && !sealed);
 assert(!gCycle.veto && gCycle.depth==3 && seconds==60);
 ticks+=106*hz/10; clockSec=20;
 PrepareNotice::observe(nullptr,nullptr,kIOMessageSystemWillSleep,nullptr,nullptr,0);
 assert(PrepareNotice::mark>=gCycle.handoffAt+106*hz/10);
 ticks+=hz/20;
 tb710fu_lpm_enter_masked();
}
void end(bool ok){
 if(ok){
  tb710fu_lpm_boundary(1);ticks+=49*hz+hz/3;clockSec=70;tb710fu_lpm_boundary(2);
  ++armcpu_sleep_deep[1];++armcpu_sleep_deep[3];
  alarm[0x104/4]=2;reg[0x18]=2;assert(tb710fu_lpm_pmic_should_wake()==2);
 }else assert(!tb710fu_lpm_fallback());
 tb710fu_lpm_exit_masked();tb710fu_lpm_after_wake();tb710fu_lpm_complete();
 idle();
 assert(!sealed&&!mm&&!gVotesActive&&!gPoison&&!gUfsState.parked&&parks==exits);
 for(unsigned i=3;i<7;++i)assert(!rsc[(kRscTcs+gRscLayout.tcs_stride*i+gRscLayout.cmd_enable)/4]);
 assert(!gExperiment && !gConfirmedSeq);
 reg[0x18]=0;alarm[0x104/4]=0;clockSec=10;
}
void good(unsigned grade){
 arm(grade);enter(grade);
 const unsigned count=grade==3?7:3+grade;
 assert(tb710fu_lpm_entry_ok() && gLastVotesRc==int(count));
 assert(gCycle.applied==bool(grade) && sealed==(grade==3));
 unsigned addr[]={0x50000,0x50004,0x50068,0x300d0,0x50028,0x30000,0x30010};
 unsigned val[]={0x63fd4ff5u,0x63e80fa0u,kVoteNone,3,0x60080020,9,8};
 for(unsigned i=0;i<count;++i){
  auto &l=gRscLayout;
  unsigned t=kRscTcs+i*l.cmd_stride;
  for(unsigned base:{3u,5u}){
   unsigned at=t+base*l.tcs_stride;
   assert(rsc[(at+l.cmd_addr)/4]==addr[i]);
   assert(rsc[(at+l.cmd_data)/4]==(base==5?val[i]:(i<3||i==4?kVoteNone:0)));
  }
 }
 end(true);ticks+=hz;
 assert(history.passed&(1u<<grade));
}
void ledger(){
 using namespace TbRpmh;
 Ledger main{},ext{};Catalog db{};
 auto add=[&](unsigned k,unsigned addr){
   db.resources[db.count].addr=addr;db.resources[db.count].vcd=4;
   db.target[k]={1,++db.count,1,Unique};
 };
 add(7,0x50000);add(8,0x50004);add(9,0x50068);add(4,TbExp::Xo);add(12,TbExp::Mm);
 add(2,TbExp::Cx);add(3,TbExp::Mx);
 uint32_t a[]={TbExp::Xo,TbExp::Mm,TbExp::Cx,TbExp::Mx}, v[]={3,0x60080020,9,8};
 main.end(main.begin(TbRpmhUsb,a,v,1),TbRpmhDelay);
 ext.serial=main.serial;ext.end(ext.begin(TbRpmhCamera,a+1,v+1,1),TbRpmhIrqIdle);
 ext.end(ext.begin(TbRpmhGpu,a+2,v+2,2),TbRpmhIrqCmd);
 main.serial=ext.serial;
 main.prepare(1);ext.prepare(1);TbExp::Votes out{};
 auto check=[&](){return TbExp::snapshot(db,main,ext,1,3,out);};
 assert(check() && out.cx==9&&out.mx==8 && out.mm==v[1]);
 ext.live[1].checkedTicket=0;assert(!check());ext.live[1].checkedTicket=ext.live[1].ticket;
 db.target[2].state=Alias;assert(!check());db.target[2].state=Unique;
 main.overflow=1;assert(!check());main.overflow=0;
 ext.live[0].ticket++;assert(!check());
}
int main(){
 ledger();init();
 hasDsp=true; dsp[1]=1; dsp[2]=11;dsp[4]=7;
 stats[18]=0x64736f61;stats[26]=0x64737863;stats[34]=0x20726464;
 gDdrTable.clear();gDdrTable.add(0x50000,kVoteNone,0x63fd4ff5);
 gDdrTable.add(0x50004,kVoteNone,0x63e80fa0);gDdrTable.add(0x50068,kVoteNone,kVoteNone);
 assert(set(1)==EBUSY && set(4)==EBUSY && set(5)==EBUSY && set(6)==EINVAL && set(-1)==EINVAL);
 assert(!control(300060)&&set(1)==EBUSY&&!control(0));
 assert(control(2,sleepRpmhSysctl)==EINVAL && control(3,sleepRpmhSysctl)==EINVAL);
 good(0);
 arm(0);tb710fu_lpm_before_sleep();tb710fu_lpm_complete();assert(!history.passed);
 good(0);
 assert(!control(300060)&&set(2)==EBUSY&&!control(0));
 assert(!control(300060)&&!set(1)&&!control(0)&&!gExperiment);
 arm(1);ticks+=61*hz;tb710fu_lpm_before_sleep();
 assert(!gExperiment && !gCycle.depth && gCycle.veto==LpmExpired && seconds==2);
 tb710fu_lpm_complete();
 arm(1);detached=false;tb710fu_lpm_before_sleep();
 assert(!gCycle.depth && gCycle.expError==Cable && seconds==2);
 tb710fu_lpm_complete();detached=true;
 arm(1);compatible=false;enter(1);
 assert(!tb710fu_lpm_entry_ok()&&gCycle.expError==Provenance);end(false);compatible=true;
 arm(1);enter(1);detached=false;assert(!tb710fu_lpm_entry_ok());
 end(false);detached=true;
 arm(1);enter(1);assert(tb710fu_lpm_entry_ok());dsp[4]=12;
 assert(!tb710fu_lpm_entry_ok() && gCycle.expError==Hardware);dsp[4]=7;end(false);
 good(1);
 arm(2);cameraBusy=true;tb710fu_lpm_before_sleep();
 assert(!gCycle.depth && gCycle.expError==Multimedia);
 tb710fu_lpm_complete();cameraBusy=false;
 arm(2);tb710fu_lpm_before_sleep();assert(mm);tb710fu_lpm_complete();assert(!mm);
 good(2);
 auto safe=history;
 stats[19]=1;stats[20]=7;stats[22]=8;stats[24]=1;
 assert(!control(300060)&&set(gCycle.seq,1)==EBUSY&&!control(0));
 assert(!(history.quiet&4u)&&(history.changed&4u));history=safe;
 stats[19]=stats[20]=stats[22]=stats[24]=0;
 history.changed|=2;assert(!history.allow(3,60));history=safe;
 history.quiet&=~4u;assert(!history.allow(3,60));history=safe;
 assert(!control(300060)&&!set(gCycle.seq,1));ticks+=16*hz;
 assert(set(3)==EPERM&&!control(0));
 arm(3);rails=false;enter(3);
 assert(!tb710fu_lpm_entry_ok() && gCycle.expError==GpuSeal);end(false);rails=true;
 good(2);arm(3);enter(3);assert(tb710fu_lpm_entry_ok());
 rails=false;end(true);assert(gCycle.expError==GpuSeal && !(history.passed&8u));rails=true;
 good(2);good(3);
 assert(sealCount==3);
 assert(!control(301800)&&!set(gCycle.seq,1)&&!set(3));
 assert(!control(0)&&!gExperiment&&!gConfirmedSeq);
 good(0);
 puts("PL388: default + 1/2/3, priority, 10.6s, WFI and unwind PASS");
}
"""
class Trial(unittest.TestCase):
    def test_pl388(self):
        run=m["Lpm"]("test_lpm")
        self.assertIn("unwind PASS",run.run_mock(pre,code))
if __name__=="__main__":
    unittest.main()
