#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Compile the actual PL390 owner, ioctl bridge and dwell/restore logic.
Low-level transactions are exercised separately in pl390_cx and pl390_gmu.
"""
from pathlib import Path
import subprocess, tempfile, unittest
GPU = Path(__file__).resolve().parents[1] / 'package/Tb710fuA750'

MOCK = r'''
#include <cassert>
#include <cstdio>
#include <cstring>
#include <cstdint>
#include <atomic>
#include <initializer_list>
#include <thread>
#include <chrono>
#include "SlumberControl.h"
#include "Tb710fuA750Sleep.h"
using namespace SlControl;
using namespace std::chrono_literals;
static std::atomic<uint64_t> now{0};
uint64_t mach_absolute_time(){return now.load();}
void absolutetime_to_nanoseconds(uint64_t t,uint64_t *p){*p=t;}
unsigned sleeps[1600];
int fault;
uint64_t gSlTicket;
void IOSleep(unsigned ms) {
    now+=1000000ull*ms;
    ++sleeps[ms];
    if(ms==500&&fault==18)assert(move(gSlTicket,pack(0,4,Running),pack(0,4,Waking)));
    if(ms==1)std::this_thread::sleep_for(200us);
}
void IODelay(unsigned us){now+=1000ull*us;}
using event_t=void*;
void thread_wakeup(event_t){}
void tb710fu_interaction_started(uint64_t){}
enum {THREAD_UNINT,THREAD_WAITING,THREAD_AWAKENED,THREAD_CONTINUE_NULL,NSEC_PER_MSEC};
int assert_wait_timeout(event_t,int,int,int){return THREAD_WAITING;}
int current_thread(){return 0;}
void clear_wait(int,int){}
void thread_block(int){std::this_thread::sleep_for(80us);}
unsigned gSlPoisoned,gSlPause,gGpuWakeFault,gGpuOobBlock,gSlIrqs,gGpuJobs;
constexpr unsigned kGpuOobLost=2,kSlIrqClosed=1u<<31,kSleepReady=2;
uint64_t gGpuGate,gGpuSleepEpoch=4,gGpuSleepAck,gGpuRelease,gGpuWakeDone;
constexpr uint64_t kSlToken=1ull<<62;
TbGpu::Published<TbGpu::Bind> gGpuBind;
struct SlDomains {uint64_t epoch;unsigned seq,gx,cx,pad;};
TbGpu::Published<SlDomains> gSlDomains;
struct {unsigned drop;} gGpuOobOps;
bool gGraphicsLive=true;
unsigned gSmmuGlobalFault,gSmmuGpuFault,gSmmuGmuFault;
bool gpuSleepHealthy(uint64_t e){return e==gGpuSleepEpoch && !gGpuWakeFault;}
bool hfiHealthy(){return true;}
unsigned gpuProtocolFaults(){return 0;}
bool locked,held=true,masked,retained;
unsigned down,up,init,seqno=55,bcl,scm,coldStarts,forced;
int tb710fu_a750_publish_try_lock(unsigned){assert(!locked);return locked=fault!=1;}
void tb710fu_a750_publish_unlock(){assert(locked);locked=false;}
bool gpuDrained(uint32_t &v){v=seqno;return fault!=2;}
struct {
    int retireCompleted(){return 0;}
    int outstanding(){return 0;}
    bool poisoned(){return false;}
    int tableMode(){return 2;}
} gSubmit;
struct {struct {void *cookie;int barrier(void*){return 0;}}io;} gGmuDevice;
struct {unsigned gpu_count=13;}gSavedHfiCfg;
enum {TB_CP_RBBM_INT_CLEAR_CMD,TB_CP_A750_GPU_IRQ_MASK,TB_CP_RBBM_INT_0_MASK,
      TB_CP_RBBM_STATUS,kGpuIrqSpi,ShengGmuCxMisc,kGpuBusyLo,AdrenoPM4Success,
      NativeAdrenoRingFenceComplete,AdrenoHfiSuccess,kGpuCcBase,kGpuCcBytes,kGccGpuBase};
const int kRingClock=1;
int armcpu_spi_mask(int,bool m){masked=m;return 0;}
int cpWrite32(void*,int,unsigned){assert(held);return 0;}
int cpRead32(void*,int,unsigned* s){assert(held);*s=fault==3?1u<<31:0;return 0;}
int slOobSet(uintptr_t){held=true;return 0;}
int slOobClear(){held=false;return 0;}
struct ClockWindows{uintptr_t cc,gcc;};
struct Map{uintptr_t getVirtualAddress(){return 1;}};
Map *mapMmio(uint64_t,uint64_t,bool){static Map m;return &m;}
#define OSSafeReleaseNULL(x) (x=nullptr)
int slGmuDown(uintptr_t,SlGmu &g){
    assert(!held&&locked&&masked&&gGpuGate==kSlToken);
    ++down;
    g.step=2;
    g.ack1=0x103u;g.ack2=0x202u;g.ack0=0x303u;
    if(fault==4)return -202;
    g.committed=true;
    if(fault==5)return -403;
    g.gx_cfg=fault==6?0x04070000u:0x8000u;g.sptprac=3;g.rscc_st0=0x10000;g.rpmh_st=15;
    g.step=8;return 0;
}
int slumberCxDown(ClockWindows&,SlCx &x){x.cx_off=fault!=7;return fault==8?-4:0;}
int slumberCxUp(ClockWindows&,SlCx &x,bool a,bool forceCold=false){
    ++up;
    if(fault==17){x.stage=6;x.clk_sub=14;x.clk_val=0x80000001u;return -6;}
    if(forceCold){assert(a&&!seq(gSlTicket)&&mode(gSlTicket)==4);++forced;}
    x.tcm_ret_after=!a||retained||fault==9;
    x.forced=forceCold&&x.tcm_ret_after&&fault!=9;
    x.warm=x.tcm_ret_after&&!x.forced&&fault!=9; // 9: TCM retained, CB context lost
    x.smmu_restored=!x.warm;
    return fault==10?-8:0;
}
unsigned gScmApertureSupported=1;
int gScmAperture;
struct Secure {int transport;};
template<typename... A> Secure tb710fuScmCall(uint64_t id,A...){
    assert(id==(scm%2 ? 0x42000c1bull : 0x42002801ull));++scm;return {fault==11?-1:0};
}
int slWindowRead(int,unsigned reg,unsigned &v){assert(reg==0x400&&scm==2*coldStarts+1);v=1;return 0;}
int slGmuUp(uintptr_t,bool cold,SlGmu&){
    coldStarts+=cold;
    assert(scm==2*coldStarts);
    held=true;return fault==12?-13:0;
}
struct{unsigned stage=4,route[2];}gLlccGfx;
void configureGpuSystemCache(bool replay){assert(replay&&held);if(fault==13)gLlccGfx.stage=3;}
int enableCpClockGating(){return 0;}
int initializeCp(bool restart,unsigned done,uint32_t *ptr,bool replay){
    assert(!ptr&&replay&&restart&&done==seqno&&held);++init;
    configureGpuSystemCache(replay);return gLlccGfx.stage!=4||enableCpClockGating();
}
int slumberCxBindTable(){assert(init==up);return 0;}
int AdrenoPM4Type7(unsigned cmd,unsigned,unsigned* p){*p=cmd;return AdrenoPM4Success;}
struct {
    int submitUnfenced(uint32_t* p,unsigned){assert(*p==0x66);return 0;}
    int submit(uint32_t* p,unsigned,unsigned* issued){assert(*p==0x10);*issued=++seqno;return 0;}
    int wait(unsigned n,const void*,unsigned t,unsigned *ret){
        assert(n==seqno&&t==20000);*ret=fault==14?n-1:n;return NativeAdrenoRingFenceComplete;
    }
} gCpRing;
uint32_t regs[0x24000],gDcvsBcl=1;
int hfiCoreRead32(unsigned k,uint32_t &v){v=regs[k];return 0;}
int hfiCoreWrite32(unsigned k,unsigned v){regs[k]=v;return 0;}
int hfiExchange(unsigned id,const uint32_t *v,unsigned n,uint32_t &,uint32_t &,void *,unsigned timeout){
    assert(id==11&&n==3&&v[0]==11&&v[1]&&v[2]&&timeout==50);++bcl;
    return fault==15?-1:AdrenoHfiSuccess;
}
int slumberCxFinish(SlCx&){if(fault==16)gSmmuGpuFault=2;return 0;}
#include "SlumberDispatch.h"
#include "SlumberWorker.inc"
#include "SlumberApi.inc"
unsigned lvl=5,prev;
SlResult receipt(){
    SlResult r;
    assert(gSlResult.read(r));
    char text[2048]={};
    const int len=tb710fu_a750_slumber_status(text,sizeof(text));
    assert(len>0&&size_t(len)==strlen(text));
    if(r.g.ack1)assert(strstr(text," ack1=0x00000103 ack2=0x00000202 ack0=0x00000303"));
    const char *tail=strstr(text," clk_sub=");
    assert(tail&&!strcmp(tail,fault==17?" clk_sub=14 clk_val=0x80000001":" clk_sub=0 clk_val=0x00000000"));
    if(fault==17)assert(r.step==10&&r.x.stage==6&&r.rc==-6&&r.recover==-6);
    assert(tb710fu_a750_slumber_status(nullptr,0)==0&&!tb710fu_a750_slumber_status(text,8));
    return r;
}
SlResult pulse(unsigned n){
    assert(tb710fu_a750_slumber_test(n)==1);
    assert(!tb710fu_a750_slumber_test(n));
    assert(slWorker(lvl,prev));
    assert(!gSlTicket&&!locked&&!gSlPause);
    return receipt();
}
void pm(unsigned s,unsigned m,int f,bool success) {
    fault=f;
    gGpuSleepEpoch+=4;
    gGpuBind.store({gGpuSleepEpoch,s,0});
    gGpuSleepAck=gGpuSleepEpoch+kSleepReady;
    assert(tb710fu_a750_slumber_prepare(s+1,m)==-1);
    std::thread w([]{
        while(!get(gSlTicket))std::this_thread::yield();
        assert(slWorker(lvl,prev));
    });
    const int ready=tb710fu_a750_slumber_prepare(s,m);
    if(success){
        assert(ready&&slMaskedReady()&&tb710fu_a750_slumber_ready(s,m));
        assert(!tb710fu_a750_slumber_ready(s+1,m)&&!tb710fu_a750_slumber_ready(s,3-m));
        assert(!tb710fu_a750_slumber_test(1));
        assert(!tb710fu_a750_slumber_restored(s,m));
        assert(!held&&masked&&locked);
        ++gGpuJobs;assert(!slMaskedReady());--gGpuJobs;
    }else assert(!ready);
    const auto ticket=get(gSlTicket);
    slPmResume(pack(s-1,m,Parked));assert(get(gSlTicket)==ticket);
    slPmResume(ticket);slPmResume(ticket);w.join();
    assert(!locked&&!masked&&!gGpuGate);
    assert(tb710fu_a750_slumber_restored(s,m)==(success?1:2));
    assert(!tb710fu_a750_slumber_restored(s+1,m));
    gGpuSleepAck=0;
}
int main(int argc,char** argv) {
    if(argc==2){
        fault=std::atoi(argv[1]);gSlCredits=1;
        auto r=pulse(2);
        bool terminal=fault==5||fault>=10;
        assert(r.fail==1&&r.rc&&r.pass==0);
        if(fault==9)assert(r.rc==-902&&r.x.tcm_ret_after==1&&r.x.smmu_restored);
        assert(bool(gSlPoisoned)==terminal&&bool(gGpuGate)==terminal);
        if(terminal)assert(!tb710fu_a750_slumber_test(1));
        else assert(!masked&&r.restored);
        if(fault==6||fault==7||fault==8||fault==9)assert(up&&r.fenceOk);
        return 0;
    }
    for(unsigned off=0;off<3;++off)for(unsigned ret=0;ret<3;++ret)
        for(unsigned warm=0;warm<3;++warm)for(unsigned saved=0;saved<3;++saved)
            assert(collapsed(2,off,ret,warm,saved)==(off==1&&
                ((ret==1&&warm==1&&saved==0)||(ret==0&&warm==0&&saved==1))));
    { SlDispatch::Guard call; assert(call.entered&&!SlDispatch::close(true)); }
    assert(SlDispatch::close(true));
    { SlDispatch::Guard blocked; assert(!blocked.entered&&sleeps[1]==1500); }
    SlDispatch::open();assert(SlDispatch::close(false));
    { SlDispatch::Guard blocked; assert(!blocked.entered&&sleeps[1]==1500); }
    SlDispatch::open();
    assert(!tb710fu_a750_slumber_test(4)&&!tb710fu_a750_slumber_test(2));
    assert(tb710fu_a750_slumber_test(1)&&tb710fu_a750_slumber_test(0));
    assert(!slWorker(lvl,prev)&&!down);
    assert(tb710fu_a750_slumber_test(1));slQuiesceTests();assert(!gSlTicket);
    assert(!tb710fu_a750_slumber_qualified(1));
    auto a=pulse(1);assert(a.pass&&a.x.warm&&a.fenceOk&&a.gxOff&&!scm);
    assert(!tb710fu_a750_slumber_test(3));
    retained=true;
    auto hot=pulse(2);assert(hot.pass&&hot.x.cx_off&&hot.x.warm&&!hot.x.smmu_restored&&!scm);
    assert(gSlCredits==3&&!tb710fu_a750_slumber_test(4));
    retained=false;
    auto b=pulse(2);assert(b.pass&&b.x.smmu_restored&&b.x.cx_off&&!b.x.warm&&!b.x.tcm_ret_after);
    auto c=pulse(3);assert(c.pass==10&&c.runs==10&&!c.fail&&gSlCredits==7);
    assert(sleeps[500]==3&&sleeps[300]==10&&sleeps[200]==9);
    assert(seqno==68&&bcl==13&&init==13&&scm==22&&!forced);
    assert(tb710fu_a750_slumber_qualified(2)&&!tb710fu_a750_slumber_qualified(4));
    assert(!tb710fu_a750_slumber_test(5)&&tb710fu_a750_slumber_test(4));
    assert(tb710fu_a750_slumber_test(0)&&!slWorker(lvl,prev)&&gSlCredits==7);
    retained=true;
    auto d=pulse(4);
    assert(d.test==4&&!d.seq&&d.mode==2&&d.runs==1&&d.pass==1&&!d.fail&&d.restored);
    assert(d.x.cx_off&&d.x.tcm_ret_after==1&&d.x.forced&&!d.x.warm&&d.x.smmu_restored&&d.fenceOk);
    assert(forced==1&&sleeps[500]==4&&scm==24&&coldStarts==12&&!d.scm&&d.fuse==1&&gSlCredits==7);
    assert(tb710fu_a750_slumber_qualified(1)&&tb710fu_a750_slumber_qualified(2));
    pm(3,2,0,true);pm(4,1,0,true);pm(5,2,6,false);
    assert(forced==1&&scm==24&&gSlCredits==7);
    // Pending but unscheduled worker, late callback, stale awake credits.
    gGpuSleepEpoch+=4;
    gGpuSleepAck=gGpuSleepEpoch+kSleepReady;
    gGpuBind.store({gGpuSleepEpoch,6,0});
    const unsigned before=down;
    assert(!tb710fu_a750_slumber_prepare(6,1));
    assert(!gSlTicket&&down==before&&tb710fu_a750_slumber_restored(6,1)==2);
    gSlTicket=pack(7,2,Parked);
    slPmResume(pack(6,1,Parked));
    assert(gSlTicket==pack(7,2,Parked));
    slPmResume(gSlTicket);
    assert(gSlTicket==pack(7,2,Waking)&&gSlTimeout==gSlTicket);
    assert(!tb710fu_a750_slumber_restored(7,2));
    gSlTicket=gGpuSleepAck=0;
    // Missing CX-off, failed park or PM cancellation during dwell must not force a rebuild.
    for(int f:{7,8,18}){
        gSlCredits=7;fault=f;
        auto rejected=pulse(4);
        assert(rejected.fail&&rejected.restored&&rejected.x.warm&&!gSlCredits&&!gSlPoisoned);
        assert(forced==1&&scm==24&&!tb710fu_a750_slumber_qualified(2)&&!tb710fu_a750_slumber_test(4));
    }
    gSlCredits=7;fault=0;retained=false;
    auto natural=pulse(4);
    assert(natural.pass&&!natural.x.forced&&!natural.x.tcm_ret_after&&natural.x.smmu_restored);
    fault=9;auto mixed=pulse(4);
    assert(mixed.rc==-902&&mixed.fail&&!mixed.x.forced&&mixed.x.smmu_restored&&!gSlCredits);
    gSlCredits=7;fault=3;auto retry=pulse(1);assert(!retry.pass&&!gSlCredits);
    assert(!tb710fu_a750_slumber_qualified(2));
}
'''

class Owner(unittest.TestCase):
    def test_single_route_replay(self):
        src=(GPU/"Tb710fuA750Driver.cpp").read_text()
        body=src[src.index("IOReturn initializeCp("):src.index("IOReturn stageZap(")]
        self.assertEqual(body.count("configureGpuSystemCache(true)"),1)
        self.assertEqual(body.count("enableCpClockGating()"),1)
        self.assertIn("if (!slumber) configureGpuSystemCache();",body)
        worker=(GPU/"SlumberWorker.inc").read_text()
        self.assertIn("initializeCp(true,r.completed,nullptr,true)",worker)
        self.assertNotIn("configureGpuSystemCache(",worker)
        self.assertNotIn("enableCpClockGating()",worker)

    def test_sequences(self):
        def struct(name,unit):
            s=(GPU/unit).read_text()
            i=s.index("struct "+name+" {")
            return s[i:s.index("\n};",i)+3]
        code=MOCK.replace('#include "SlumberControl.h"', '#include <cstdlib>\n#include "SlumberControl.h"\n'+
            struct("SlGmu","SlumberGmu.inc")+'\n'+struct("SlCx","SlumberCx.inc"))
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'owner'
            subprocess.run(['c++','-x','c++','-std=c++17','-pthread','-Wall','-Wextra','-Werror','-O1',
                '-fsanitize=address,undefined','-fno-sanitize-recover=all','-no-pie','-I',str(GPU),'-','-o',str(path)],
                input=code,text=True,check=True,timeout=60)
            for args in [[]]+[[str(n)] for n in range(1,18)]:
                with self.subTest(args=args):
                    subprocess.run([str(path)]+args,timeout=8,check=True)
if __name__=="__main__":
    unittest.main()
