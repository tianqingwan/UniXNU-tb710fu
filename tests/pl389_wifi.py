"""PL389 B. Run the real Wi-Fi notice, worker, bus transitions and endpoint PM.

MMIO, XNU waiting, Linux and the LPM ticket come from a deterministic fixture.
Existing PL388 records do not contain PMCSR, PARF LTSSM or PCIe PHY snapshots.
"""
from pathlib import Path
import os
import runpy
import shlex
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
BOARD = ROOT / "package/Tb710fuWifi"
PL385 = runpy.run_path(str(HERE / "test_tb710fu_pl385_wifi.py"))
OLD = PL385["OLD"]
MOD = ROOT / "drivers/Ath12kWifi"

IO = r"""
using namespace TbWifiBus;
enum Condition { Pass, ShortRetrain, BadCaps, NoClock, D3Reject, CancelD3, TimeoutPME, DetectOnly,
    CancelPME, CancelPipe, DropRef, NoTrain, BadDomain, NoPhy, BadSid, NoD0,
    BadAddress, StaleMsi, BadDma, NewSleepBus, FailCfg, DeadRef, BadMask, MissedPipe, FlapLink };
Condition cond;
unsigned gcc[0x70000/4], ph[0x2000/4], ts[0x40000/4], tl[0x70000/4], pf[0x3000/4], at[1024];
unsigned writeCount, selection, notices, want, pmeCount, us, gPcieCap=0x70, gMsiCap=0x50;
unsigned trainStart, linkReads;
bool waking, shutdown, canceling;
static unsigned gBusIsolated;
unsigned claim(unsigned *seq) {
    ++notices;
    *seq = selection ? 77 : 0;
    unsigned b=selection; selection=0;
    return b;
}
void IODelay(unsigned n) { us += n; }
void initBus(unsigned b, Condition c) {
    gBusGeneration=gBusLevel=gBusSeq=gBusIsolated=gBusCanceled=gWifiSleepMode=0;
    gBusRequest=claim;
    cond=c; want=selection=b; clock_ms=notices=writeCount=pmeCount=us=0;
    trainStart=linkReads=0;
    waking=shutdown=canceling=false;
    std::memset(dbi,0,sizeof(dbi)); std::memset(cfg,0,sizeof(cfg));
    std::memset(gcc,0,sizeof(gcc)); std::memset(ph,0,sizeof(ph));
    std::memset(ts,0,sizeof(ts)); std::memset(tl,0,sizeof(tl));
    std::memset(pf,0,sizeof(pf)); std::memset(at,0,sizeof(at));
    initRoot();
    gWifi.pci.gcc=gcc; gWifi.pci.phy=ph; gWifi.pci.tcsr=ts;
    gWifi.pci.tlmm=tl; gWifi.pci.parf=pf; gWifi.pci.atu=at;
    gWifi.pci.memory_window=gWifi.pci.config_window=gWifi.pci.used_clkref=1;
    smmu[0x2058/4]=0x400;
    gcc[0x6b008/4]=gcc[0x6c004/4]=1u<<16;
    gcc[0x52008/4]=0x8810007f;
    ts[0x31100/4]=(cond==NoClock ? 0x20 : 0x21);
    ph[0x240/4]=ph[0x244/4]=3;
    tl[perst/4]=0x201; tl[gpio/4]=2;
    pf[0x1b0/4]=0x111;
    pf[Transition<int>::sidReg()/4]=0x01000100;
    dbi[4/4]=6; dbi[0x18/4]=0x10100;
    cfg[0]=0x110717cb;
    cfg[0x34/4]=0x40;
    cfg[0x40/4]=cond==BadCaps ? 0x4001 : 0x5001;
    cfg[0x44/4]=0x8100; // pending PME status and PME enable
    cfg[0x50/4]=0x01807005; cfg[0x54/4]=0x98000000; cfg[0x5c/4]=0x11;
    cfg[0x60/4]=0x22;
    cfg[0x70/4]=0x20010; cfg[0x78/4]=0x00100012;
    for (unsigned n=0;n<2;n++) {
        auto *a=&at[n*128];
        a[0]=n?0:4; a[1]=1u<<31;
        a[2]=n ? 0x60300000 : 0x60100000;
        a[4]=n ? 0x63ffffff : 0x601fffff;
        a[5]=n ? a[2] : 0x1000000;
    }
}
void fakeWrite(volatile unsigned *base,Space b,unsigned r,unsigned v) {
    assert(gBusIsolated && !ctrl.mhi_ctxt && paused && !msi);
    writeCount++;
    if (b==Gcc) assert(r==0x52008 || r==0x6b070);
    if (b==Tcsr) assert(r==0x31100);
    if (b==Tlmm) assert(r==gpio);
    if (b==Cfg) {
        assert(linkState==16 && !shutdown);
        if (r==4) {assert(!(v&4) && !(v>>16)); cmd=v;}
        if (r==0x44) {
            assert(!(v&0x8000));
            if (cond==D3Reject && (v&3))return;
            if (cond==CancelD3 && (v&3)) {gSleepTimeout=gSleepGeneration;canceling=true;}
            if (cond==NoD0 && !(v&3)) v |= 3;
        }
        if (r==0x10 && cond==FailCfg)return;
        if (r==0x54 && cond==BadAddress)return;
    }
    if (b==Dbi && r==elbi) {
        assert(v==16 && !waking && (cfg[0x44/4]&3)==3 && dbi[msiMask/4]==~0u);
        pmeCount++;
        if (cond==CancelPME) {gSleepTimeout=gSleepGeneration;canceling=true;}
        if (cond!=TimeoutPME) {
            pf[0x1b0/4]=cond==DetectOnly ? 0x100 : 0x115; linkState=0;
        }
    }
    if (b==Dbi && r==msiMask && v && cond==BadMask) return;
    if (b==Dbi && r==msiStatus) {base[r/4]&=~v; return;}
    if (b==Tlmm && !(v&2)) {
        assert(pmeCount);
        shutdown=true;
        linkState=0;
        cfg[0x10/4]=cfg[0x54/4]=cfg[0x44/4]=0;
        cmd=0;
    }
    if (b==Tlmm && (v&2)) {
        assert(clock_ms>=100 && (gcc[0x52008/4]&pipe) && (ts[0x31100/4]&1));
        shutdown=false;
    }
    if (b==Parf && r==0x1b0 && (v&0x100)) {
        assert(!shutdown);
        trainStart=clock_ms;
        if (cond!=NoTrain) linkState=16;
    }
    if (b==Gcc && r==0x52008 && !(v&pipe)) {
        if (cond==CancelPipe) {gSleepTimeout=gSleepGeneration;canceling=true;}
        if (cond==MissedPipe)return;
    }
    if (b==Phy) assert(shutdown && (ts[0x31100/4]&1));
    if (b==Tcsr && !(v&1)) {
        assert(shutdown && !(gcc[0x52008/4]&pipe) && !ph[0x244/4] && !ph[0x240/4]);
        if (cond==DropRef)return;
    }
    if (b==Tcsr && (v&1) && cond==DeadRef)return;
    if (b==Parf && r==Transition<int>::sidReg() && cond==BadSid)return;
    base[r/4]=v;
}
unsigned fakeRead(volatile unsigned *base, Space b,unsigned r) {
    if (b==Dbi && r==TB710FU_WIFI_PCI_PORT_DEBUG1 && cond==ShortRetrain && linkReads++<4)
        return 1u<<29;
    if (b==Dbi && r==TB710FU_WIFI_PCI_PORT_DEBUG1 && trainStart && cond==FlapLink)
        return (++linkReads & 1u) ? 16u : 0u;
    if (b==Cfg) {assert(!shutdown && linkState==16); if (r==4) return cmd;}
    return base[r/4];
}
using natural_t=unsigned; using IOService=int; using vm_size_t=unsigned; using IOReturn=int;
enum { kIOMessageSystemWillSleep=1,kIOMessageSystemWillPowerOn,kIOMessageSystemHasPoweredOn,
       kIOMessageSystemWillNotSleep, kIOReturnSuccess=0 };
static void wifiWorkerStandby(uint32_t);
using event_t=void *;
void thread_wakeup(event_t e) { assert(e==&gSleepAck || e==&gSleepGeneration); }
void wifiIdleWake(){}
bool wifiWaitForAck(unsigned req) {
    if (req!=gSleepAck) wifiWorkerStandby(req);
    return true;
}
"""
WAKE = r"""
void wifiParkUntilResume(uint32_t req) {
    assert(gSleepAck==req);
    bool accepted=(cond==Pass || cond==ShortRetrain || cond==DetectOnly || cond==NoTrain || cond==FlapLink || cond==BadDomain ||
      cond==NoPhy || cond==BadSid || cond==NoD0 || cond==BadDma || cond==FailCfg ||
      cond==BadAddress || cond==DeadRef || cond==StaleMsi || cond==NewSleepBus);
    if (tb710fu_wifi_sleep_ready()!=int(accepted) ||
        tb710fu_wifi_b_ready(77,want)!=int(accepted && want)) {
        char line[512]; tb710fu_wifi_b_status(line,sizeof(line));
        fprintf(stderr,"case %u/%u %s\n",want,unsigned(cond),line);
    }
    assert(tb710fu_wifi_sleep_ready()==int(accepted));
    assert(tb710fu_wifi_b_ready(77,want)==int(accepted && want));
    assert(!tb710fu_wifi_b_ready(76,want) && !tb710fu_wifi_b_ready(77,want+1));
    assert(!tb710fu_wifi_b_result(77,want) || !accepted);
    if (accepted && want) {
        assert(gBusIsolated && !(cmd&4));
        if (want>=2) assert(shutdown && pmeCount==1);
        if (want==3) assert(!(ts[0x31100/4]&1) && !ph[0x240/4]);
        if (cond==BadDma) smmu[0x2058/4] |= 2;
        if (cond==NoPhy) ph[0x214/4]=0x40;
        if (cond==BadSid) pf[Transition<int>::sidReg()/4]=0;
        if (cond==StaleMsi) dbi[msiStatus/4]=0xa5;
        if (cond==BadDomain) gcc[0x6b008/4]=0;
        if (want==3) {
            dbi[msiLo/4]=0;
            at[1]=0; at[2]=0; at[128+1]=0; at[128+2]=0;
        }
    }
    waking=true;
    wifiSleepNotice(nullptr,nullptr,cond==NewSleepBus ? kIOMessageSystemWillNotSleep :
                    kIOMessageSystemWillPowerOn,nullptr,nullptr,0);
}
"""

CHECKS = r"""
void exercise(unsigned b,Condition c,bool fatal=false,bool fail=false) {
    initBus(b,c); gBusImage={}; gBusStep=wifiBusStep;
    run(Normal,0);
    assert(notices==1 && !selection && !gSleepArmed);
    assert(!tb710fu_wifi_b_ready(77,b));
    char line[512]; int n=tb710fu_wifi_b_status(line,sizeof(line));
    assert(n>0 && n<512 && strstr(line,"b_seq="));
    if (!b) {
        assert(!writeCount && !late && !gSleepFatal && opens==1);
        return;
    }
    assert(stops==1 && late==1);
    const auto &s=gSleepStats;
    if (fatal) {
        assert(gSleepFatal && !opens && !resumed && !(cmd&4));
        if (cond==FlapLink || cond==NoTrain) {
            assert(s.busUndo==Train && trainStart && clock_ms-trainStart==1000);
            if (cond==FlapLink) assert(linkReads==20);
        }
        assert(tb710fu_wifi_b_result(77,b)==-1);
        return;
    }
    assert(!gSleepFatal && !gBusIsolated && opens==1 && resumed==1 && cmd==6);
    assert(!dbi[msiMask/4] && !shutdown && linkState==16 && cfg[0x10/4]==0x41000004);
    assert(gcc[0x52008/4]==0x8810007f && (ts[0x31100/4]==(cond==NoClock?0x20u:0x21u)));
    assert(!s.restore && !s.busUndo && s.steps==1023);
    if (fail) {assert(s.park && s.busError && tb710fu_wifi_b_result(77,b)!=1); return;}
    assert(tb710fu_wifi_b_result(77,b)==(cond==NewSleepBus ? 0 : 1));
    assert(!tb710fu_wifi_b_result(78,b) && !tb710fu_wifi_b_result(77,b+1));
    assert(!s.park && !s.busError && (s.busSteps&Restored));
    assert(pmeCount==(b>=2 ? 1u : 0u));
    assert((s.busSteps&Ref)==(b==3 ? unsigned(Ref):0u));
    assert((s.busSteps&Detect)==(cond==DetectOnly ? unsigned(Detect):0u));
    assert(cfg[0x44/4]==0x100 && cfg[0x54/4]==0x98000000 && cfg[0x60/4]==0x22);
    if (c==StaleMsi)assert(s.stale==0xa5 && dbi[msiStatus/4]==0);
    const unsigned old=writeCount;
    want=0; cond=Pass;
    run(Normal,0); // same notifier, no new LPM reservation
    assert(!gSleepStats.bus && !gSleepFatal && writeCount==old);
}
int main() {
    exercise(0,Pass);
    for (unsigned b : {1u,2u,3u}) {
        exercise(b,Pass); exercise(b,NewSleepBus); exercise(b,StaleMsi); exercise(b,ShortRetrain);
        for (auto c : {BadCaps,D3Reject,CancelD3,BadMask}) exercise(b,c,false,true);
        for (auto c : {BadDomain,BadDma,NoD0}) exercise(b,c,true);
    }
    for (unsigned b : {2u,3u}) {
        exercise(b,DetectOnly);
        for (auto c : {TimeoutPME,CancelPME}) exercise(b,c,false,true);
        for (auto c : {NoTrain,FlapLink,FailCfg,BadAddress,BadSid}) exercise(b,c,true);
    }
    for (auto c : {NoClock,CancelPipe,DropRef,MissedPipe}) exercise(3,c,false,true);
    for (auto c : {NoPhy,DeadRef}) exercise(3,c,true);
    puts("PL389 Wi-Fi: default, three tiers, cancellations, DMA fence and recovery failures passed");
}
"""

def host():
    driver = (BOARD / "Tb710fuWifiDriver.cpp").read_text()
    policy = driver[driver.index("static uint32_t gBootCheck"):driver.index("static int wifi_sleep_status(")]
    status = driver[driver.index("static bool wifiBusApplied"):driver.index("SYSCTL_PROC(_kern, OID_AUTO, tb710fu_wifi_sleep_status")]
    root_io = PL385["ROOT_IO"].replace("unsigned *dbi, *cfg, *bar; uint64_t bar0;",
        "unsigned *dbi,*cfg,*bar; uint64_t bar0; unsigned *gcc,*phy,*tcsr,*tlmm,*parf,*atu; "
        "unsigned memory_window,config_window,used_clkref;")
    root_io = root_io.replace("assert(ms==1);", "").replace("failRead=-1; cfgReads=0; edge=0;", "")
    glue = driver[driver.index("struct WifiBusIo"):driver.index("int pMsiTarget(")]
    glue = glue.replace("return base[b][r/4];", "return fakeRead(base[b],b,r);")
    glue = glue.replace("base[b][r/4]=value;", "fakeWrite(base[b],b,r,value);")
    glue = glue.replace('__asm__ volatile("dsb sy" ::: "memory");', '')
    notice = driver[driver.index("IOReturn wifiSleepNotice("):driver.index("static bool wifiRootRetained(")]
    worker = driver[driver.index("static bool wifiRootRetained("):driver.index("int stageAth12k(")]
    fake = OLD["WORKER"]
    fake = fake[fake.index("uint64_t pNow()"):].replace("inject==Canceled", "inject==::Canceled")
    fake = fake[:fake.index("void wifiParkUntilResume(")] + WAKE + fake[fake.index("int nw_wifi_step()"):]
    setup = OLD["CASES"].split("int main()")[0]
    setup = setup[:setup.index("    gSleepGeneration++;")] + """
    wifiSleepNotice(nullptr,nullptr,kIOMessageSystemWillSleep,nullptr,nullptr,0);
    assert(gSleepAck==1);
}
"""
    text = ('#include <initializer_list>\n#include "Tb710fuWifiPciePm.h"\n' +
            OLD["PREAMBLE"] + policy + status + root_io + IO + glue + notice + fake + worker + setup + CHECKS)
    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(tmp) / "wifi"
        cxx = shlex.split(os.getenv("CXX","c++")) + shlex.split(os.getenv("CXXFLAGS",""))
        subprocess.run([*cxx, "-std=c++17", "-O2", "-I", str(MOD / "src"), "-I", str(MOD / "include"),
                        "-I", str(BOARD), "-x", "c++", "-", "-o", str(exe)], input=text, text=True, check=True)
        subprocess.run([str(exe)], check=True, timeout=10, stdout=subprocess.DEVNULL)
    print("PASS PL389 Wi-Fi B1/B2/B3 and mode 0 (simulated MMIO)")

if __name__ == "__main__":
    host()
