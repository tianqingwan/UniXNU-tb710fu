# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Run the real dual-DSI adapter and Input PM callbacks with synthetic devices."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def input_source():
    s=(ROOT/'package/Tb710fuInput/Tb710fuInputProbe.cpp').read_text(encoding='utf-8')
    def part(a,b):
        start=s.index(a)
        return s[start:s.index(b,start)]
    src=r"""
    #include "Tb710fuInput/Tb710fuStandby.h"
    #include <cassert>
    #include <cstdio>
    #include <cstdint>
    #include <cstring>
    using natural_t=unsigned;
    using vm_size_t=unsigned long;
    using IOReturn=int;
    #define TB710FU_LOG(...) do {if (false) std::printf(__VA_ARGS__);} while(0)
    struct IOLock { bool held; } lock, fwLock;
    IOLock *gTouchFwLock=&fwLock;
    unsigned fwDrains;
    void IOLockLock(IOLock *p) {
        assert(p && !p->held && !lock.held && !fwLock.held);
        if (p==gTouchFwLock) ++fwDrains;
        p->held=true;
    }
    void IOLockUnlock(IOLock *p) { assert(p->held); p->held=false; }
    bool lit=true, closing=false, failed=false;
    unsigned hall=1, ready=1, resumes=0, lights=0, activity=0, goodAfter=1, finalReady=1;
    struct Region {uintptr_t va;} gCoverPin{1};
    uint32_t tb710fu_mmio_read32(const void *a, unsigned b) {assert(a && b==4); return hall;}
    int tb710fu_gop_sleep_ready() {return ready;}
    int gKeysDevice=1;
    bool tb710fu_backlight_is_off(){return !lit;}
    bool tb710fu_backlight_power(bool on) {
        if(on){ ++lights; if(closing)hall=0; }
        if(!failed)lit=on;
        return !failed;
    }
    unsigned powerGen;
    uint32_t tb710fu_backlight_power_gen() {return powerGen;}
    bool tb710fu_backlight_park(uint32_t *g) {
        if(!lit || !tb710fu_backlight_power(false))return false;
        *g=++powerGen;
        return true;
    }
    bool tb710fu_backlight_unpark(uint32_t g) {return !lit && g==powerGen && tb710fu_backlight_power(true);}
    bool (*tb710fu_gop_sleep_resume)()=[](){assert(lock.held); ++resumes; if(resumes>=goodAfter)ready=finalReady; return ready!=0;};
    struct IOService {
        static IOService *getPMRootDomain(){static IOService root;return &root;}
        void requestUserActive(int, const char *why){assert(!lock.held && why && hall==1); ++activity;}
        void claimSystemWakeEvent(IOService *, unsigned, const char*){}
    };
    enum {kIOMessageSystemWillSleep=1,kIOMessageSystemWillNotSleep,kIOMessageSystemWillPowerOn,
        kIOMessageSystemHasPoweredOn,ArmcpuWakeSource,ArmcpuWakeTimer,ArmcpuWakePowerdown,kIOReturnSuccess};
    unsigned gStandbyWill, gKeyResume, gWakeByCover, gWakeByPower, gPogoPadEpoch, gCdcKeepInSleep, gCoverClosed;
    unsigned gStandbyPowered, gStandbyCancelled, gPogoLedResyncPending;
    struct { unsigned entries, last_reason, last_intid, ticks, asleep_ticks, spurious, masked, cpu_off_failures; } armcpu_sleep_stats;
    struct { unsigned pending; } gSleepDrain;
    Tb710fuWakeCycle gWakeCycle;
    Tb710fuEntryKey gEntryKey;
    Tb710fuTouchResume gTouchResume;
    void (*tb710fu_gop_sleep_suspend)()=[](){
        assert(!fwLock.held && fwDrains==gStandbyWill);
        assert(Tb710fuTouchResume::parked(gTouchResume.ticket()));
        ready=0;resumes=0;
    };
    unsigned gStandbyRestored, gTouchCancelResume;
    using event_t = void *;
    void thread_wakeup(event_t t){assert(t==&gTouchResume && ready && !lock.held && !fwLock.held);}
    struct Tb710fuPenSleep {enum End {Waking,Cancelled};};
    void beginPenSleep(){} void endPenSleep(Tb710fuPenSleep::End){}
    void (*tb710fu_lpm_after_wake)();
    void (*tb710fu_lpm_devices_finish)();
    void reportStandbyResume(bool,bool){}
    void kbd_set_sleeping(bool){} void torchPark(bool){} void torchResume(){} void tb710fu_pen_pairing_set(int){}
    void tb710fu_pen_dock_suspend(int){} void sleepDrainCdc() {} void sleepDrainBegin(){} void sleepDrainEnd(){}
    unsigned completed;
    void tb710fu_cpu_sleep_cancel(){} void tb710fu_lpm_complete(bool cancelled){completed=cancelled?1:2;}
    unsigned (*tb710fu_cdc_usb_session)();
    void (*tb710fu_cdc_sleep_suspend)(), (*tb710fu_a750_sleep_prepare)(), (*tb710fu_audio_sleep_suspend)(),
         (*tb710fu_cpu_sleep_prepare)(), (*tb710fu_lpm_before_sleep)(), (*tb710fu_lpm_notice_done)(), (*tb710fu_cdc_sleep_resume)(),
         (*tb710fu_a750_sleep_resume)(), (*tb710fu_audio_sleep_resume)(), (*tb710fu_cpu_sleep_resume)();
    extern "C" int tb710fu_lpm_cover_open(void);
    """
    src+=part("uint32_t gDisplayFault;", "Region gFlashCh;")
    src+=part('extern "C" int tb710fu_lpm_cover_open(void)\n{','extern "C" int tb710fu_rtc_get_utctime')
    src+=part("IOLock *gSleepDisplayLock;", "int32_t gStandbyFail =").replace('__asm__ volatile("mrs %0, cntfrq_el0" : "=r"(hz));','hz=19200000;')
    src+="""
    void notice(unsigned event){
        completed=0;
        standbyNotice(nullptr,nullptr,event,nullptr,nullptr,0);
        assert(completed==(event==kIOMessageSystemWillNotSleep?1u:
                          event==kIOMessageSystemHasPoweredOn?2u:0u));
    }
    int main(){
        gSleepDisplayLock=&lock;
        assert(tb710fu_lpm_cover_open());
        hall=~0u; assert(!tb710fu_lpm_cover_open());
        hall=1; gCoverPin.va=0; assert(!tb710fu_lpm_cover_open()); gCoverPin.va=1;
        assert(!tb710fu_lpm_display_fault());
        notice(kIOMessageSystemWillNotSleep);
        assert(resumes==0 && lit && !lights);
        // Cancel from on. Exactly two attempts even if duplicate callbacks follow.
        goodAfter=2;
        notice(kIOMessageSystemWillSleep); assert(!lit && !panelCanLight());
        assert(!tb710fu_lpm_display_fault());
        lit=true; assert(tb710fu_lpm_display_fault());
        lit=false; assert(!tb710fu_lpm_display_fault());
        notice(kIOMessageSystemWillNotSleep);
        notice(kIOMessageSystemWillNotSleep);
        assert(resumes==2 && lit && lights==1 && !tb710fu_lpm_display_fault());
        // Cancel from dark does not promote.
        lit=false; notice(kIOMessageSystemWillSleep); notice(kIOMessageSystemWillNotSleep);
        assert(!lit && lights==1);
        // Cross-generation promotion and stale restore are both ignored.
        unsigned stale=gStandbyWill;
        notice(kIOMessageSystemWillSleep);
        assert(!promoteSleepDisplay(stale,"stale") && !resumeSleepDisplay(stale,false));
        assert(!resumes && !lit && !activity);
        ++gStandbyRestored;
        armcpu_sleep_stats.last_reason=ArmcpuWakeTimer;
        notice(kIOMessageSystemHasPoweredOn);
        assert(resumes==2 && lit && activity==1 && !promoteSleepDisplay(stale,"stale"));
        // Handle key worker first, check powerdown promotes from root PM too.
        notice(kIOMessageSystemWillSleep);
        ++gStandbyRestored;
        armcpu_sleep_stats.last_reason=ArmcpuWakePowerdown;
        assert(resumeSleepDisplay(gStandbyWill,false) && resumes==2);
        assert(promoteSleepDisplay(gStandbyWill,sleepWakeReason(false,false,ArmcpuWakePowerdown)));
        notice(kIOMessageSystemHasPoweredOn);
        assert(lit && resumes==2 && activity==3);
        // Closed before an ON attempt and during I2C.
        notice(kIOMessageSystemWillSleep); ++gStandbyRestored; hall=0; notice(kIOMessageSystemHasPoweredOn);
        assert(!lit && !promoteSleepDisplay(gStandbyWill,"retry") && activity==3);
        hall=1; lit=true; closing=true;
        notice(kIOMessageSystemWillSleep); notice(kIOMessageSystemWillNotSleep);
        assert(!lit && !hall); closing=false; hall=1;
        // Terminal failure permits rescue and is sticky for future deep sleeps.
        finalReady=2;
        notice(kIOMessageSystemWillSleep);++gStandbyRestored;notice(kIOMessageSystemHasPoweredOn);
        assert(lit && tb710fu_lpm_display_fault() && resumes==2);
        goodAfter=finalReady=1;
        notice(kIOMessageSystemWillSleep);++gStandbyRestored;notice(kIOMessageSystemHasPoweredOn);
        assert(lit && tb710fu_lpm_display_fault() && resumes==1);
        // Stale powerdown must not promote a failed or cancelled transaction.
        lit=false;
        const unsigned before=activity;
        notice(kIOMessageSystemWillSleep);notice(kIOMessageSystemHasPoweredOn);
        assert(!lit && activity==before);
        finalReady=0;
        notice(kIOMessageSystemWillSleep);++gStandbyRestored;notice(kIOMessageSystemHasPoweredOn);
        assert(!lit && activity==before && resumes==2 && !panelCanLight());
        assert(Tb710fuTouchResume::parked(gTouchResume.ticket()));
        assert(fwDrains && fwDrains==gStandbyWill && !fwLock.held);
        std::puts("PL378 InputProbe real PM handlers + promotion/cover tests passed");
    }
    """
    return src


def dsi_source():
    s=(ROOT/'package/GopDisplaySupport.cpp').read_text(encoding='utf-8')
    def part(a,b):
        start=s.index(a)
        return s[start:s.index(b,start)]
    src=r"""
    #include "GopSleepRecovery.h"
    #include "GopPanelPower.h"
    #include <cassert>
    #include <cstdio>
    #include <cstdint>
    #include <cstring>
    #include <cerrno>
    struct IOLock{ bool held; } lock;
    void IOLockLock(IOLock *p) { assert(p && !p->held); p->held=true; }
    void IOLockUnlock(IOLock *p) { assert(p->held); p->held=false; }
    static IOLock *tb710fuPanelLock(){return &lock;}
    struct sysctl_oid {};
    struct sysctl_req { char out[700]; };
    int SYSCTL_OUT(sysctl_req *req, const char *buf, size_t n){
        assert(n < sizeof(req->out)); memcpy(req->out,buf,n);return 0;
    }
    constexpr unsigned kDsiHostStride=0x2000u, str=kDsiHostStride/4;
    unsigned mmio[str*2], buf32, traceStep, scriptedMask=3, triggers, elapsed;
    unsigned dma=0x110/4u, trigger=0x90/4u;
    bool stale, triggered, suppressed;
    volatile uint32_t *dsiHostWindow(){ return mmio; }
    unsigned dsiCmdBuffer(volatile uint8_t **buf, unsigned *pa) {
        *buf=reinterpret_cast<volatile uint8_t*>(&buf32);*pa=0x2000;return 1;
    }
    void barrier(){
        for (unsigned i=0;i<2;++i) {
            unsigned &intr=mmio[str*i+dma];
            if (intr&1) intr=stale?3u:2u;
        }
        if (mmio[trigger] && mmio[str+trigger]) {
            ++triggers;
            mmio[trigger]=mmio[str+trigger]=0;
            if (scriptedMask&1) mmio[dma]|=1;
            triggered=true;
            traceStep=0;
        }
    }
    constexpr unsigned kIntfBlockBase[2]={0,16}, kIntfTeOffset=0, kIntfStatusOffset=4, kIntfFrameCounter[2]={8,24};
    unsigned scan[8]={5,1,0,0,9,1,0,0};
    volatile unsigned *scanoutCtl(){return scan;}
    unsigned scanoutWord(volatile unsigned *p, unsigned offset){return p[offset/4u];}
    void IOSleep(unsigned ms) {assert(ms==2 && lock.held);}
    void IODelay(unsigned n){
        elapsed+=n;
        if (triggered && n==10 && ++traceStep==3 && (scriptedMask&2))mmio[str+dma]|=1;
        for (unsigned i=0;i<8;i+=4){
            scan[i+1]=scan[i]&1;
            if(n==25000 && scan[i+1])scan[i+2]++;
        }
    }
    void tb710fu_vblank_switch_quiet(bool quiet){assert(suppressed!=quiet);suppressed=quiet;}
    bool (*tb710fu_touch_has_fw)()=[](){return true;};
    """
    src+=part('TbGopSleep::Cycle gDisplayCycle;', '/* Static linker-set')
    src+=part('static unsigned dsiSendShortDcsPair', 'static IOLock *tb710fuPanelLock()')
    src+=part('namespace {\nstruct SleepDisplayIo {','/* Lenovo TB710FU NT36532')
    src=src.replace('extern "C" bool tb710fu_touch_has_fw(void) __attribute__((weak_import));','')
    src=src.replace('__asm__ volatile("dsb sy" ::: "memory");','::barrier();')
    src+=r"""
    void sample(unsigned mask,unsigned expected,bool old=false){
        scriptedMask=mask; stale=old; elapsed=triggers=0;
        triggered=false;
        memset(mmio,0,sizeof(mmio));
        mmio[1]=mmio[str+1]=3;
        TbGopSleep::Dcs result{};
        result.rc=dsiSendShortDcsPair(0x29,result);
        assert(result.rc==expected && result.ack==(old?0:mask));
        assert(triggers==unsigned(!old) && mmio[1]==3 && mmio[str+1]==3);
        assert(expected!=5 || elapsed==50000);
    }
    int main(){
        sample(3,1);
        sample(1,5);
        sample(2,5);
        sample(0,5);
        sample(3,9,true);
        sample(3,1);
        triggers=0;
        assert(tb710fu_gop_sleep_ready()==1 && !tb710fu_gop_sleep_prepared());
        tb710fu_gop_sleep_suspend();
        assert(!tb710fu_gop_sleep_ready() && tb710fu_gop_sleep_prepared() && suppressed);
        scriptedMask=1;
        assert(!tb710fu_gop_sleep_resume());
        assert(!tb710fu_gop_sleep_ready() && !tb710fu_gop_sleep_prepared() && suppressed);
        scriptedMask=3;
        assert(tb710fu_gop_sleep_resume());
        assert(tb710fu_gop_sleep_ready()==1 && !suppressed && triggers==3);
        sysctl_req req{};
        assert(!sleepScanoutSysctl(nullptr,nullptr,0,&req));
        assert(strstr(req.out,"ready=1 faults=128 tries=2 ack28=3 ack29=3 first_sc=1 first_dcs=5 first_ack=1"));
        puts(req.out);
        scriptedMask=1;
        tb710fu_gop_sleep_suspend();
        assert(!tb710fu_gop_sleep_prepared());
        assert(!tb710fu_gop_sleep_resume());
        assert(!tb710fu_gop_sleep_resume());
        assert(!tb710fu_gop_sleep_ready() && !suppressed && triggers==6);
        assert(!tb710fu_gop_sleep_resume() && triggers==6); // duplicate callback
        bool ready = false;
        assert(tb710fu_gop_retry_on_power(&ready) && !ready && !suppressed && triggers==9);
        scriptedMask=3;
        assert(tb710fu_gop_retry_on_power(&ready) && ready && !suppressed && triggers==10);
        assert(!tb710fu_gop_retry_on_power(&ready));
        tb710fu_gop_sleep_suspend();
        assert(tb710fu_gop_sleep_resume());
        assert(tb710fu_gop_sleep_ready()==2 && !tb710fu_gop_sleep_prepared() && triggers==10);
        assert(!sleepScanoutSysctl(nullptr,nullptr,0,&req));
        assert(strstr(req.out,"ready=2 faults=136 tries=2 ack28=1 ack29=1"));
        puts(req.out);
        puts("PL378 actual sleep DMA/status wrappers + simulated MMIO passed");
    }
    """
    return src


class Adapter(unittest.TestCase):
    def check(self, source):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp)/"adapter"
            subprocess.run([os.getenv("CXX","c++"), "-std=c++17", "-O1", "-I", str(ROOT/"package"),
                            "-Wall", "-Wextra", "-Werror", *shlex.split(os.getenv("CXXFLAGS","")),
                            "-x", "c++", "-", "-o", str(exe)],
                           input=source, text=True, timeout=60, check=True)
            subprocess.run([str(exe)], check=True, timeout=10)

    def test_display_pair(self):
        self.check(dsi_source())

    def test_input_recovery(self):
        self.check(input_source())

    def test_invalid_wake_samples(self):
        s=(ROOT/'package/Tb710fuInput/Tb710fuInputProbe.cpp').read_text(encoding='utf-8')
        callback=s[s.index('int checkStandbyPower(uint32_t intid)\n{'):s.index('void restoreStandby()\n{')]
        self.check(r"""
        #include <cassert>
        #include <cstdint>
        unsigned gWakeByPower,gWakeByCover,gStandbyCoverOpenCnt;
        bool gStandbyCoverClosed=true, open=false;
        struct {unsigned va;} gCoverPin{1};
        struct {int pon_apid;} gKeys;
        int gSpmi;
        uint8_t sample=255;
        enum {TB710FU_PON_RT_STS=16,TB710FU_PON_GEN3_KPDPWR=128};
        int tb710fu_spmi_read8(int *,int,int,uint8_t *p){*p=sample;return 0;}
        int (*tb710fu_lpm_pmic_should_wake)()=[]{return 0;};
        bool tb710fu_lpm_cover_open(){return open;}
        namespace BoardTrace {
        enum {Key=1,Alarm,Cover,PollKey,PollCover};
        unsigned mode=7;
        struct {unsigned rejected;} live;
        void candidate(unsigned){}
        int confirm(unsigned,int code){return code;}
        }
        """ + callback + r"""
        int main(){
            assert(!checkStandbyPower(513) && !checkStandbyPower(27) && !checkStandbyPower(240));
            assert(!gWakeByPower && !gWakeByCover && BoardTrace::live.rejected==1);
            sample=128;
            assert(checkStandbyPower(513)==BoardTrace::Key);
            assert(checkStandbyPower(27)==BoardTrace::PollKey);
            open=true; sample=0;
            assert(!checkStandbyPower(27) && checkStandbyPower(27)==BoardTrace::PollCover);
            assert(checkStandbyPower(240)==BoardTrace::Cover);
        }
        """)


if __name__ == "__main__":
    unittest.main()
