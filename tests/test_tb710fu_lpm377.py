# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise the production LPM owner with synthetic MMIO, no device access."""
import os
import sys
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PRELUDE = r"""
#include <cstring>
#include <cstdio>
#include <cstdlib>
#include <cstdint>
#include <cerrno>
#include <cassert>
#include "Tb710fuA750/QcomRpmh.h"
#include "Tb710fuSleepResidency.h"
#include "Tb710fuWakeRoutes.h"
struct IOLock { bool held; };
IOLock *IOLockAlloc(){static IOLock gate{};return &gate;}
void IOLockLock(IOLock *p){assert(!p->held);p->held=true;}
void IOLockUnlock(IOLock *p){assert(p->held);p->held=false;}
#define SYSCTL_PROC(...)
#define panic(...) abort()
struct sysctl_req { int *newptr; size_t newlen; char text[2560]; };
struct sysctl_oid {};
int readValue;
int sysctl_handle_int(sysctl_oid *,void *v,int,sysctl_req *r){
 if(r->newptr)memcpy(v,r->newptr,4);else memcpy(&readValue,v,4);
 return 0;
}
int SYSCTL_OUT(sysctl_req *r,const char *buf,size_t size){
 assert(size<=sizeof(r->text));memcpy(r->text,buf,size);return 0;
}
int SYSCTL_IN(sysctl_req *,char *,size_t){abort();}
#define PE_parse_boot_argn(...) 0
using IOReturn = int;
enum { kIOReturnSuccess=0,kIOReturnNotReady=1,kIOMapAnywhere=1,kIOMapReadOnly=2,kIOMapInhibitCache=4 };
struct IOMemoryMap { uintptr_t getVirtualAddress(){abort();} void release(){abort();} };
struct IODeviceMemory {
 static IODeviceMemory *withRange(uint64_t,uint64_t){abort();}
 IOMemoryMap *map(unsigned){abort();}
 void release(){abort();}
};
void *IOMallocData(size_t){abort();}
void IOFreeData(void*,size_t){abort();}
uint32_t rsc[16384], hc[3072], gcc[1024], key[128], alarm[128], rtc[128], stats[256];
uint32_t smem[8],seconds,spi,blocks,osc,exits,parks,mode;
bool cpuReady=true, peer=false, failOsiRestore=false, badTcs=false, linkStuck=false;
uint64_t ticks;
uint8_t reg[256],clockSec=10,clockCtrl=128;
bool invalidateAtPark=false, masked513=false;
unsigned swallow=0;
bool rtcFill=false;
uint32_t intr[32],pdc[2048],observer[32],dsp[8];
uint8_t ponEnable=128, ponLatch, ponRt;
bool gpu=true,audio=true,hasDsp=false,audioFault=false;
bool cpuSafe=true, readyDisplay=true, openLid=true, displayFault=false, noContext=false;
volatile uint8_t *mem(uint32_t *words){ return reinterpret_cast<volatile uint8_t*>(words); }
uint32_t readWord(volatile uint8_t *base,uint32_t off){
 assert(base && !(off&3));
 return reinterpret_cast<volatile uint32_t*>(base)[off/4];
}
void writeWord(volatile uint8_t *base,uint32_t off,uint32_t val){
 auto *data=reinterpret_cast<volatile uint32_t*>(base);
 assert(base && !(off&3));
 if(base==mem(hc)){
   if(off==0x20){data[off/4]&=~val;return;}
   if(off==0x90){
     if(val==0x17) {++parks;if(invalidateAtPark)clockSec=25;}
     if(val==0x18) ++exits;
     data[0x20/4]|=1024+(val==0x17?64:linkStuck?0:32); // rejection has no UHXS
     data[0x98/4]=linkStuck&&val==0x18;
   }
 }
 if(base==mem(rsc) && badTcs && off==0xd00+672*3+0x2c && val) return;
 if((base==mem(alarm) || base==mem(rtc)) && off==0){
   uint8_t address=uint8_t(val>>4);
   if(val&(1u<<27)) data[6]=base==mem(rtc)?(rtcFill?255:address==0x48?clockSec:address==0x46?clockCtrl:0):reg[address];
   else if(address==0x14) {if(swallow!=1) reg[0x18]&=~data[4];}
   else if(address!=0x48 || swallow!=2) reg[address]=uint8_t(data[4]);
   data[2]=1;
 }
 if(base==mem(alarm)&&off==0x108){assert(val==2);if(swallow!=3)data[0x104/4]&=~val;}
 if(base==mem(key)&&off==0x108){assert(val==128);if(swallow!=4)data[0x104/4]&=~val;}
 if(base==mem(observer)&&off==0){
   assert(val&(1u<<27)); unsigned addr=(val>>4)&255;
   data[2]=1;data[6]=addr==0x15?ponEnable:addr==0x18?ponLatch:ponRt;
 }
 if(base==mem(key)&&off==0){assert(data[4]==128);data[2]=1;}
 data[off/4]=val;
}
"""

DRIVER = r"""
extern "C" {
volatile uint32_t armcpu_sleep_deep[8]={};
int tb710fu_a750_sleep_prepared(){return gpu;}
int tb710fu_a750_sleep_ready(){return gpu;}
#ifndef PL388_EXPERIMENT_FIXTURE
int tb710fu_a750_boot_rails(unsigned*,unsigned*){return 0;}
int tb710fu_a750_exp_seal(unsigned){return 0;}
int tb710fu_a750_exp_ready(unsigned,unsigned*,unsigned*){return 0;}
int tb710fu_a750_exp_release(unsigned){return 0;}
int tb710fu_lpm_unplugged(){return 0;}
int tb710fu_rpmh_exp_votes(unsigned,unsigned,TbExp::Votes*){return 0;}
#endif
int tb710fu_audio_sleep_ready(){return audio;}
int tb710fu_audio_sleep_fault(){return audioFault;}
int tb710fu_lpm_cover_open(){return openLid;}
int tb710fu_lpm_display_fault(){return displayFault;}
int tb710fu_gop_sleep_prepared(){return readyDisplay;}
int armcpu_sleep_psci_control(int set,uint32_t x){if(set&&x&&noContext)return -12;if(set)armcpu_sleep_deep[0]=x;return 0;}
uint32_t armcpu_sleep_wake_after(int set,uint32_t x){if(set)seconds=x;return seconds;}
uint32_t armcpu_sleep_force_wake_spi(int set,uint32_t x){if(set)spi=x;return spi;}
int32_t armcpu_sleep_set_osi(uint32_t x){
 if(peer && x) { ++blocks; return -3; }
 if(failOsiRestore&&!x&&mode) return -2;
 mode=x;
 ++osc;
 return 0;
}
int tb710fu_adsp_smem_peek(uint16_t,uint16_t item,uint32_t *out,uint32_t n){
 if(item==606 && hasDsp){memcpy(out,dsp,4*n);return n;}
 if(item!=631)return -1;
 memcpy(out,smem,4*n);return n;
}
int tb710fu_cpu_sleep_votes_ready(){return cpuReady;}
int tb710fu_lpm_cpu_safe(){return cpuSafe;}
IOReturn armcpu_spi_attach(uint32_t,bool,void(*)(void*),void*,uint32_t*,uint64_t*){abort();}
IOReturn armcpu_spi_mask(uint32_t id,bool mask){assert(id==513 && mask);masked513=true;return 0;}
uint32_t armcpu_gic_spi_status(uint32_t){abort();}
}
static void init(){
 gPmicArmed=gPmicInited=true; gRpmhInited=gRpmhReady=true;
 gUfsHcVa=mem(hc); gUfsGccVa=mem(gcc); gRscVa=mem(rsc);
 gPmicKey.obs=mem(observer);gPmicKey.owner=0;gPdcVa=mem(pdc);gPdcVer=kPdcEnableInConfig;
 pdc[kPdcCfg1/4]=12;
 gPmicKey.chn=mem(key); gPmicKey.rc=0; key[0x100/4]=1;
 gPmicAlarm.chn=gPmicAlarm.obs=mem(alarm);gPmicAlarm.rc=0;
 gPmicClock.obs=mem(rtc);
 gIntrVa=mem(intr);gSpmiApids=896;
 alarm[0x100/4]=1;reg[0x15]=2;reg[0x40]=45;reg[0x46]=1;
 static IOMemoryMap dummy;gStatsMap=&dummy;gStatsVa=mem(stats);
 gRscLayout=qcom_rsc_layout(3u<<16);
 for (unsigned i=0;i<7;++i)rsc[(0xd00+672*i+0x28)/4]=1;
 for(unsigned i=0;i<3;++i)gDdrTable.add(i+1,0,1);
 rsc[kRscCtlDataHi/4]=12; rsc[kRscCtlDataLo/4]=86;
 hc[0x30/4]=11;hc[0x24/4]=26; hc[0xdc/4]=1u<<26;
 for(auto b:kSm8650UfsBranches)gcc[b.cbcr/4]=1;
 smem[1]=2;smem[2]=1;smem[4]=3;smem[6]=20;
 tb710fu_lpm_init_boot();
}
static int control(int val, int (*op)(sysctl_oid*,void*,int,sysctl_req*)=trialSysctl){
 sysctl_req req{&val,4,{}};
 return op(nullptr,nullptr,0,&req);
}
static void journalCheck(const char *part){
 sysctl_req buf{};
 assert(!Journal::read(nullptr,nullptr,0,&buf));
 if(!strstr(buf.text,part)){puts(buf.text);fprintf(stderr,"missing %s: %s\n",part,buf.text);abort();}
}
static void idle(){
 assert(!pending(nextNotice()) && !seconds && gSleepDepth==0);
 assert(!armcpu_sleep_deep[0] && spi==513 && gPhase==LpmIdle);
}
static void publishTestPair(){
 sysctl_req a{},b{};
 assert(!Journal::read(nullptr,nullptr,0,&a) && !cycleSysctl(nullptr,nullptr,0,&b));
 printf("WIRE:%s|%s\n",a.text,b.text);
}
static void finish(){
 tb710fu_lpm_exit_masked();
 assert(gPhase==LpmExited);
 journalCheck("stage=5 ");
 tb710fu_lpm_after_wake();tb710fu_lpm_complete();
 idle();
 journalCheck("stage=6 ");
 publishTestPair();
}
static void ordinary(){
 tb710fu_lpm_before_sleep();tb710fu_lpm_enter_masked();
 assert(!gCycle.depth && !seconds && !gCycle.armed && !armcpu_sleep_deep[0]);
 finish();
}
static void depthIs(int level) {
 sysctl_req read{};
 assert(!sleepDepthSysctl(nullptr,nullptr,0,&read) && readValue==level);
}
static void defaultEntry(){
 idle();depthIs(3);
 tb710fu_lpm_before_sleep();
 assert(gCycle.requested==300000 && !gCycle.armed && !seconds && armcpu_sleep_deep[0]==0x0100c344);
 tb710fu_lpm_enter_masked();
 assert(tb710fu_lpm_entry_ok() && (gCycle.ready&gCycle.required)==gCycle.required);
 assert(!gCycle.known && !gCycle.awake && !(gCycle.ready&AdspRest));
 assert(!(gCycle.required&AlarmVerified));
 finish();
 assert(!gCycle.undo && !gCycle.veto);
}
static void trialTests(){
 idle();
 journalCheck("seq=0 stage=0 ");
 // Simulate the first complete firmware update after a zero boot baseline.
 gCycle.first[0]={0,0,0,0,0,true};
 gCycle.last[0]=gCycle.first[0];assert(!delta(0,300).valid);
 gCycle.last[0]={100,200,100,1,0,true};assert(delta(0,300).ticks==100);
 gCycle.first[0].valid=false;assert(!delta(0,300).valid);
 gCycle.first[0]={0,0,0,0,1,true};assert(!delta(0,300).valid);
 gCycle.first[0].type=0;gCycle.last[0].leave=0;assert(!delta(0,300).valid);
 assert(control(-1)==EINVAL && control(400015)==EINVAL && control(300000)==EINVAL);
 assert(control(386401)==EINVAL && control(99999)==EINVAL && control(4,sleepDepthSysctl)==EINVAL);
 // Default untimed E3 does not need the alarm channel. Recheck on every cycle.
 gPmicAlarm.rc=-2;defaultEntry();gPmicAlarm.rc=0;
 assert(!control(15));depthIs(0);tb710fu_lpm_before_sleep();tb710fu_lpm_enter_masked();
 assert(!gCycle.depth && seconds==15 && !gCycle.armed);finish();
 defaultEntry();assert(parks==2 && exits==2);parks=exits=0;
 openLid=false;ordinary();assert(gCycle.veto==LpmLid);openLid=true;
 gpu=audio=false;ordinary();assert(gCycle.veto==LpmGpu && !(gCycle.prepared&(GpuParked|AudioParked)));
 gpu=true;ordinary();assert(gCycle.veto==LpmAudio);audio=true;
 audioFault=true;journalCheck("fault=2 ");assert(control(300015)==EBUSY);
 ordinary();assert(gCycle.veto==LpmAudio);audioFault=false;
 assert(!control(0,sleepDepthSysctl));depthIs(0);
 ordinary();
 assert(!control(3,sleepDepthSysctl) && !control(15,sleepWakeAfterSysctl));
 assert(pending(nextNotice())==300015 && !seconds && !armcpu_sleep_deep[0]);
 assert(control(300015)==EBUSY && control(1,sleepWakeIrqSysctl)==EBUSY);
 assert(control(1,sleepRpmhSysctl)==EBUSY && control(0,sleepUfsSysctl)==EBUSY);
 assert(control(15,pmicAlarmTestSysctl)==EBUSY);
 assert(!control(0));idle();
 assert(!control(300015));ticks+=kLifetime;
 ordinary();assert(gCycle.veto==LpmExpired);
 journalCheck("veto=15 ");
 assert(!control(300015));
 { LpmExclusive busy;tb710fu_lpm_before_sleep(); } // lost arbitration invalidates ticket
 idle();ordinary();assert(!control(0,sleepDepthSysctl));
 assert(!control(15));tb710fu_lpm_before_sleep();
 assert(seconds==15 && !gCycle.depth && !gCycle.armed);
 assert(control(0)==EBUSY);
 tb710fu_lpm_enter_masked();finish();
 journalCheck("requested=15 depth=0 ");
 ordinary();
 assert(!control(300015));depthIs(3);tb710fu_lpm_before_sleep();
 assert(gCycle.armed && seconds==15 && armcpu_sleep_deep[0]==0x0100c344);
 tb710fu_lpm_complete();idle();journalCheck("stage=7 ");
 assert(reg[0x46]==1);
 ordinary();
 for(unsigned i=0;i<4;++i) {
   assert(!control(300015));
   if(i==0) readyDisplay=false;
   if(i==1) openLid=false;
   if(i==2) displayFault=true;
   if(i==3) noContext=true;
   tb710fu_lpm_before_sleep();
   assert(!gCycle.depth && !gCycle.armed && !armcpu_sleep_deep[0] && seconds==2);
   assert(gCycle.veto==(i==3?LpmContext:i==1?LpmLid:LpmDisplay));
   tb710fu_lpm_enter_masked();finish();
   if(i==1 || i==2)assert(control(300015)==EBUSY);
   readyDisplay=openLid=true;displayFault=noContext=false;
 }
 for(unsigned i=0;i<2;++i) {
   assert(!control(300015));tb710fu_lpm_before_sleep();
   assert(gCycle.armed);
   if(i)openLid=false;else readyDisplay=false;
   tb710fu_lpm_enter_masked();
   assert(gCycle.veto==(i?LpmLid:LpmDisplay) && !tb710fu_lpm_entry_ok());
   assert(tb710fu_lpm_fallback()==0);
   finish();
   assert(reg[0x46]==1 && !parks);
   readyDisplay=openLid=true;
 }
 // A shuffled RPMh table, one valid zero, one unknown, early PSCI evidence.
 stats[18]=0x20524444;stats[26]=0x44535843;stats[34]=0xFFFFFFFF;
 assert(!control(300015));tb710fu_lpm_before_sleep();tb710fu_lpm_enter_masked();
 journalCheck("stage=2 ");
 assert(tb710fu_lpm_entry_ok() && gCycle.checks==1);
 journalCheck("stage=3 ");
 ticks+=15*19200000u;
 stats[27]=1;stats[28]=1;stats[30]=101;stats[32]=100;
 ++armcpu_sleep_deep[1];++armcpu_sleep_deep[3];
 tb710fu_lpm_exit_masked();
 journalCheck("stage=5 steps=31 requested=300015 depth=3 ");
 journalCheck("att=1 pd=0 inl=1 err=0 ");
 journalCheck("cxsd_valid=1 cxsd_count=1 cxsd_ticks=100 ddr_valid=1 ddr_count=0 ddr_ticks=0 aosd_valid=0");
 tb710fu_lpm_complete();idle();
 journalCheck("stage=6 steps=63 ");
 publishTestPair();
 ordinary();journalCheck("att=0 pd=0 inl=0 err=0 ");
 assert(parks==1 && exits==1);parks=exits=0;
 gPoison=LpmLink;assert(control(300015)==EBUSY);gPoison=0;
 assert(!control(3,sleepDepthSysctl));
 for(unsigned i=0;i<7;++i) {
   tb710fu_lpm_before_sleep();
   if(i==0)pdc[kPdcCfg1/4]=4;
   if(i==1)ponEnable=0;
   if(i==2)ponLatch=128;
   if(i==3)ponRt=128;
   if(i==4)gpu=false;
   if(i==5)audio=false;
   if(i==6)cpuReady=false;
   tb710fu_lpm_enter_masked();
   assert(!tb710fu_lpm_entry_ok() && !parks);
   assert(gCycle.veto==(i==4?LpmGpu:i==5?LpmAudio:i==6?LpmCpuVote:LpmRoute));
   assert(!tb710fu_lpm_fallback());finish();
   pdc[kPdcCfg1/4]=12;ponEnable=128;ponLatch=ponRt=0;gpu=audio=cpuReady=true;
 }
 gSleepRpmhMode=3;gSleepUfsMode=0;ordinary();
 assert(gCycle.veto==LpmPark && !parks);gSleepUfsMode=2;
 gSleepRpmhMode=2;tb710fu_lpm_before_sleep();tb710fu_lpm_enter_masked();
 assert(gCycle.veto==LpmAdsp && !gCycle.known && !gVotesActive);finish();
 assert(!gCycle.undo && parks==1 && exits==1);
 hasDsp=true;dsp[1]=1;dsp[2]=11;dsp[4]=7;
 for(unsigned i=0;i<4;++i)gBusTable.add(i+1,0,1);
 tb710fu_lpm_before_sleep();tb710fu_lpm_enter_masked();
 assert(gCycle.known==2 && !gCycle.awake && (gCycle.ready&AdspRest) && tb710fu_lpm_entry_ok());finish();
 assert(!gCycle.undo && parks==2 && exits==2);hasDsp=false;parks=exits=0;
 gSleepRpmhMode=1;assert(!control(0,sleepDepthSysctl));
 puts("PL378 trial and journal checked");
}
static void guardTests(){
 constexpr uint64_t hz=19200000;
 for(unsigned test=0;test<18;++test){
   assert(!control(300015));tb710fu_lpm_before_sleep();
   journalCheck("stage=1 steps=1 ");
   journalCheck("guard=1 arm_done=1 armed_rc=0 rtc_start=10 rtc_now=10 rtc_goal=25 ");
   switch(test){
    case 0: reg[0x15]=0;break;
    case 1: alarm[0x100/4]=0;break;
    case 2: clockSec=9;break;
    case 3: clockSec=24;ticks+=14*hz;break;
    case 4: clockSec=25;break;
    case 5: reg[0x18]=2;break;
    case 6: reg[0x48]=1;break;
    case 7: clockCtrl=0;break;
    case 8: clockCtrl=255;break;
    case 9: ticks+=3*hz;break; // frozen RTC
    case 10: reg[0x46]^=1;break;
    case 11: alarm[0x104/4]=2;break;
    case 12: invalidateAtPark=true;break;
    default: break;
   }
   tb710fu_lpm_enter_masked();
   if(test<12) {
     assert(!parks && !tb710fu_lpm_entry_ok() && gCycle.reject);
     assert(gCycle.veto==(test==11 ? LpmRoute : LpmAlarm));
   } else {
     assert(gUfsState.parked && gVotesActive && mode);
     if(test==12) {
       assert(!tb710fu_lpm_entry_ok() && gCycle.reject==TooLate);
       journalCheck("stage=2 ");journalCheck("allowed=0 ");
     }
     else {
       clockSec=20;ticks+=10*hz;
       assert(tb710fu_lpm_entry_ok() && gCycle.checks==1);
       switch(test){
        case 13: clockSec=19;break;
        case 14: reg[0x15]=0;break;
        case 15: ponLatch=128;break;
        case 16: gpu=false;break;
        case 17: intr[1]=1;break;
       }
       assert(!tb710fu_lpm_entry_ok() && gCycle.checks==2);
       assert(gCycle.veto==(test==16 ? LpmGpu : (test==15 || test==17) ? LpmRoute : LpmAlarm));
       if(test==17) assert(intr[1]==1);
     }
   }
   if(test==10) reg[0x46]^=1; // return ownership for the teardown
   assert(!tb710fu_lpm_fallback() && !gUfsState.parked && !gVotesActive && !mode);
   tb710fu_lpm_exit_masked();tb710fu_lpm_complete();
   assert(gCycle.veto && !gCycle.ok && !gPoison && gAlarmState==FreeAlarm);
   assert(parks==exits);parks=exits=0;
   clockCtrl=128;clockSec=10;reg[0x15]=2;alarm[0x100/4]=1;
   invalidateAtPark=false;gpu=true;ponLatch=0;intr[1]=0;
 }
 const unsigned invalid[]={0xffu,UINT32_MAX};
 for(const unsigned value : invalid){
   assert(!control(300015));tb710fu_lpm_before_sleep();tb710fu_lpm_enter_masked();
   key[0x104/4]=value;onPmicIrq(nullptr);
   assert(!tb710fu_lpm_pmic_should_wake() && key[0x104/4]==value && !gPmicKeyHits);
   assert(gCycle.irqBits==4);
   tb710fu_lpm_exit_masked();tb710fu_lpm_complete();
   assert(key[0x104/4]==value);key[0x104/4]=0;
 }
 // A simultaneous key and alarm must not count as an isolated RTC wake.
 assert(!control(300015));tb710fu_lpm_before_sleep();tb710fu_lpm_enter_masked();
 key[0x104/4]=128;alarm[0x104/4]=reg[0x18]=2;clockSec=25;
 assert(tb710fu_lpm_pmic_should_wake()==1 && gCycle.irqBits==3);
 tb710fu_lpm_exit_masked();tb710fu_lpm_complete();journalCheck("irq_bits=3 ");
 assert(!gPoison);clockSec=10;
 for(unsigned fault=1;fault<=4;++fault){
   assert(!control(300015));tb710fu_lpm_before_sleep();tb710fu_lpm_enter_masked();
   assert(tb710fu_lpm_entry_ok());swallow=fault;
   if(fault==4) {
     key[0x104/4]=128;
     assert(tb710fu_lpm_pmic_should_wake()==1);
   } else {
     alarm[0x104/4]=reg[0x18]=2;reg[0x48]=1;clockSec=25;
     rtcFill=true;assert(!tb710fu_lpm_pmic_should_wake());rtcFill=false;
     assert(tb710fu_lpm_pmic_should_wake()==2);
   }
   tb710fu_lpm_exit_masked();tb710fu_lpm_complete();
   assert(gPoison==(fault==4?LpmKey:LpmRtc) && gCycle.undo==gPoison);
   assert(control(300015)==EBUSY);journalCheck("stage=8 ");
   // Independent simulated boots only. Production never clears the latch.
   gPoison=0;gAlarmState=FreeAlarm;swallow=0;clockSec=10;
   key[0x104/4]=alarm[0x104/4]=reg[0x18]=reg[0x48]=0;
   reg[0x40]=45;reg[0x46]=1;
 }
 assert(parks==exits);parks=exits=0;
 puts("PL379 18 entry guards and two invalid key status patterns checked");
}
static void cycle(unsigned target,bool drop=false,bool wfi=false){
 // Inject previously authorized trials, then simulate a fault at PM entry.
 if(!wfi)stage(300015,nextNotice());
 uint32_t before=gCycle.seq;
 tb710fu_lpm_before_sleep();
 assert(gPhase==LpmPrepared && gCycle.seq==before+1);
 int val=0;
 sysctl_req edit{&val,4,{}};
 assert(sleepDepthSysctl(nullptr,nullptr,0,&edit)==EBUSY);
 assert(sleepPsciRawSysctl(nullptr,nullptr,0,&edit)==EPERM);
 tb710fu_lpm_after_wake(); // stale work item cannot terminate a new prepare
 assert(gPhase==LpmPrepared);
 if(target!=LpmCancelled){
   tb710fu_lpm_enter_masked();
   assert(gPhase==LpmMasked);
   if(gCycle.depth && (!target || drop)) assert(tb710fu_lpm_entry_ok());
   else assert(!tb710fu_lpm_entry_ok());
   if(gCycle.depth && (!target || drop)) {
     assert(mode && gVotesActive && gUfsState.parked);
     assert(rsc[kRscCtlDataLo/4]==UINT32_MAX);
   }
   if(target) assert(tb710fu_lpm_fallback()==0);
   if(!target && seconds){
      assert(reg[0x46]==129);
      alarm[0x104/4]=2;reg[0x18]=2;
      assert(!tb710fu_lpm_pmic_should_wake()); // premature alarm is not proof
      clockSec+=seconds;assert(tb710fu_lpm_pmic_should_wake()==2);
      assert(reg[0x40]==45 && reg[0x46]==1);
   }
   if(!target&&gCycle.depth){
     ticks+=15u*19200000u;
     ++smem[1];smem[2]=smem[4]+1;smem[4]=smem[2]+14*19200000u;smem[6]+=14*19200000u;
   }
   tb710fu_lpm_exit_masked();
   assert(gPhase==LpmExited);
 }
 tb710fu_lpm_complete();tb710fu_lpm_after_wake();
 assert(gPhase==LpmIdle && gCycle.veto==target && !seconds);
 assert(!gUfsState.clksGated && !gVotesActive && hc[0x24/4]==26);
 assert(rsc[kRscCtlDataHi/4]==12 && rsc[kRscCtlDataLo/4]==86);
 if(!failOsiRestore)assert(!mode);
 sysctl_req out{};
 assert(!cycleSysctl(nullptr,nullptr,0,&out));puts(out.text);
}
int main(){
 init();trialTests();guardTests();seconds=15; cycle(0);
 assert(gCycle.wake==2 && parks==1 && exits==1 && !gPoison);
 assert(delta(0,gCycle.end-gCycle.begin).ticks==14u*19200000u);
 assert(!delta(1,gCycle.end-gCycle.begin).valid);
 cycle(LpmCpuFallback,true);
 seconds=15; cycle(LpmCancelled);assert(reg[0x46]==1);
 reg[0x46]=129;seconds=15;cycle(LpmAlarm);assert(reg[0x46]==129 && reg[0x40]==45);reg[0x46]=1;
 intr[3]=2;cycle(LpmRoute);assert(intr[3]==2 && gPmicForeignLast==97);intr[3]=0;
 key[0x104/4]=129;onPmicIrq(nullptr);assert(key[0x104/4]==1);
 cycle(LpmRoute);assert(key[0x104/4]==1);key[0x104/4]=0;
 alarm[0x104/4]=3;onPmicIrq(nullptr);assert(alarm[0x104/4]==3);alarm[0x104/4]=0;
 const unsigned old=parks;
 cpuSafe=false;cycle(LpmCpuOff);cpuSafe=true;assert(parks==old);
 gPmicArmed=false;cycle(LpmRoute);gPmicArmed=true;
 gPmicAlarm.rc=-2;seconds=15;cycle(LpmAlarm);gPmicAlarm.rc=0;
 cpuReady=false;cycle(LpmCpuVote);cpuReady=true;
 gRpmhReady=false;cycle(LpmMapping);gRpmhReady=true;
 hc[0x78/4]=1;cycle(LpmPark);hc[0x78/4]=0;
 peer=true;cycle(LpmOsi);assert(blocks==60);peer=false;
 badTcs=true;cycle(LpmTcs);badTcs=false;
 auto prev=parks;
 cycle(0,false,true);assert(parks==prev);
 failOsiRestore=true;cycle(0);assert(gPoison==LpmCoord);
 cycle(LpmPoison);assert(parks==prev+1 && exits==parks);
 mode=0;failOsiRestore=false;gPoison=0;linkStuck=true;
 cycle(0);assert((gPoison&LpmLink) && exits==parks+2);
 journalCheck("stage=8 ");journalCheck("undo=4 poison=4 ");
 const auto priorExits=exits;
 cycle(0,false,true);
 assert(exits==priorExits && !gUfsLinkAfter && gUfsState.parked);
 gPmicIdleRun=0;
 for(unsigned i=0;i<32;++i)onPmicIrq(nullptr);
 assert(masked513 && !gPmicArmed && tb710fu_lpm_pmic_isolated());
 puts("PL377 LPM checked");
}
"""


class Lpm(unittest.TestCase):
    def run_mock(self, prelude, driver):
        s = (ROOT / "package/Tb710fuSleepLpm.cpp").read_text()
        s = s[s.index('extern "C" {'):].replace("weak_import", "weak")
        s = s[:s.index("inline uint32_t rd32")] + """
inline uint32_t rd32(volatile uint8_t *b,uint32_t off){return readWord(b,off);}
inline void wr32(volatile uint8_t *b,uint32_t off,uint32_t v){writeWord(b,off,v);}
""" + s[s.index("inline uint16_t le16p"):]
        s = s[:s.index("inline uint64_t qtimerTicks")] + """
inline uint64_t qtimerTicks(){ticks+=192;return ticks;}
""" + s[s.index("inline void spinUs"):]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lpm.cpp"
            path.write_text(prelude + s + driver)
            exe = path.with_suffix("")
            pkg = ROOT / "package"
            subprocess.run([os.getenv("CXX","c++"), "-std=c++17", "-O2",
                            *(["-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-no-pie"]
                              if os.getenv("LPM_SANITIZE") else []), "-ffunction-sections", "-I", str(pkg),
                            str(path), "-x", "c++", str(pkg/"Tb710fuA750/QcomRpmh.c"), "-o", str(exe)],
                           check=True)
            result = subprocess.run([str(exe)], capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode,0,result.stderr)
            return result.stdout

    def test_lpm(self):
        output = self.run_mock(PRELUDE, DRIVER)
        self.assertIn("PL377 LPM checked", output)
        self.assertIn("PL378 trial and journal checked", output)
        self.assertIn("PL379 18 entry guards", output)
        self.check_consumers(output)

    def check_consumers(self, output):
        # Exercise the real text ABI with both consumers. No macOS commands.
        sys.path.insert(0, str(ROOT / "tools"))
        try:
            import tb710fu_pl378_once as t
            r = t.r
            seen = set()
            for line in output.splitlines():
                if not line.startswith("WIRE:"):
                    continue
                text, cycle = line[5:].split("|", 1)
                j, c = r.fields(text), r.fields(cycle)
                seq = r.n(c, "seq")
                summary = {k: r.n(c, k) for k in ("depth", "wake_s", "ufs")}
                summary.update(tier=r.n(c, "rpmh"), veto=r.VETO[r.n(c, "veto")])
                if r.n(j, "fault"):
                    with self.assertRaisesRegex(ValueError, "driver recovery failure"):
                        r.participation({"lpm_journal": text}, seq, summary)
                    self.assertEqual(summary["cohort"]["restore_faults"],
                                     ["audio" if r.n(j, "fault") == 2 else "display"])
                else:
                    r.participation({"lpm_journal": text}, seq, summary)
                if summary["veto"] == "none":
                    summary["psci"] = [r.n(j, k) for k in ("att", "pd", "inl", "err")]
                    t.verify_journal(j, c, summary)
                    seen.add(r.n(j, "requested"))
                else:
                    self.assertFalse(summary["cohort"]["admitted"])
                    seen.add(summary["veto"])
            self.assertTrue({300000, 300015, 15, "route", "gpu", "audio", "lid", "adsp",
                             "expired", "context", "display"}.issubset(seen), seen)
        finally:
            sys.path.pop(0)


if __name__ == "__main__":
    unittest.main()
