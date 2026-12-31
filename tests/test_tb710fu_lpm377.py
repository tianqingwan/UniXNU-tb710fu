# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise the production LPM owner with synthetic MMIO, no device access."""
import os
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
#define SYSCTL_PROC(...)
struct sysctl_req { int *newptr; size_t newlen; char text[1024]; };
struct sysctl_oid {};
int sysctl_handle_int(sysctl_oid *,void *v,int,sysctl_req *r){
 if(r->newptr)memcpy(v,r->newptr,4);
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
uint8_t reg[256],clockSec=10;
uint32_t intr[32];
bool cpuSafe=true;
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
     if(val==0x17) ++parks;
     if(val==0x18) ++exits;
     data[0x20/4]|=1024+(val==0x17?64:32);
     data[0x98/4]=linkStuck&&val==0x18;
   }
 }
 if(base==mem(rsc) && badTcs && off==0xd00+672*3+0x2c && val) return;
 if((base==mem(alarm) || base==mem(rtc)) && off==0){
   uint8_t address=uint8_t(val>>4);
   if(val&(1u<<27)) data[6]=base==mem(rtc)?(address==0x48?clockSec:address==0x46?128:0):reg[address];
   else if(address==0x14) reg[0x18]&=~data[4];
   else reg[address]=uint8_t(data[4]);
   data[2]=1;
 }
 if(base==mem(alarm)&&off==0x108){assert(val==2);data[0x104/4]&=~val;}
 if(base==mem(key)&&off==0x108){assert(val==128);data[0x104/4]&=~val;}
 if(base==mem(key)&&off==0){assert(data[4]==128);data[2]=1;}
 data[off/4]=val;
}
"""

DRIVER = r"""
extern "C" {
volatile uint32_t armcpu_sleep_deep[8]={};
int armcpu_sleep_psci_control(int set,uint32_t x){if(set)armcpu_sleep_deep[0]=x;return 0;}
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
 if(item!=631)return -1;
 memcpy(out,smem,4*n);return n;
}
int tb710fu_cpu_sleep_votes_ready(){return cpuReady;}
int tb710fu_lpm_cpu_safe(){return cpuSafe;}
IOReturn armcpu_spi_attach(uint32_t,bool,void(*)(void*),void*,uint32_t*,uint64_t*){abort();}
IOReturn armcpu_spi_mask(uint32_t,bool){abort();}
uint32_t armcpu_gic_spi_status(uint32_t){abort();}
}
static void init(){
 gPmicArmed=gPmicInited=true; gRpmhInited=gRpmhReady=true;
 gUfsHcVa=mem(hc); gUfsGccVa=mem(gcc); gRscVa=mem(rsc);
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
static void cycle(unsigned target,bool drop=false){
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
 init();seconds=15; cycle(0);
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
 gSleepDepth=0;cycle(0);assert(parks==prev);
 gSleepDepth=3;failOsiRestore=true;cycle(0);assert(gPoison==LpmCoord);
 cycle(LpmPoison);assert(parks==prev+1 && exits==parks);
 mode=0;failOsiRestore=false;gPoison=0;linkStuck=true;
 cycle(0);assert((gPoison&LpmLink) && exits==parks+2);
 puts("PL377 LPM checked");
}
"""


class Lpm(unittest.TestCase):
    def test_lpm(self):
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
            path.write_text(PRELUDE + s + DRIVER)
            exe = path.with_suffix("")
            pkg = ROOT / "package"
            subprocess.run([os.getenv("CXX","c++"), "-std=c++17", "-O2", "-ffunction-sections", "-I", str(pkg),
                            str(path), "-x", "c++", str(pkg/"Tb710fuA750/QcomRpmh.c"), "-o", str(exe)],
                           check=True)
            result = subprocess.run([str(exe)], capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn("PL377 LPM checked", result.stdout)


if __name__ == "__main__":
    unittest.main()
