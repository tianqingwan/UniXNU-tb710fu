"""PL381: execute the real worker, admission policy and endpoint transitions.
Linux calls, MMIO, time, XNU registration and radio operations are simulated.
"""
from pathlib import Path
import os
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / 'drivers/Ath12kWifi'

PREAMBLE = r"""
#include <cassert>
#include <cerrno>
#include <cstdint>
#include <cstdio>
#include "nw_abi.h"
using u32 = uint32_t;
uint64_t elapsed=5000000000ull;
uint64_t pBootNs() { return elapsed; }

enum { ATH12K_HW_STATE_OFF, ATH12K_HW_WCN7850_HW20, ATH12K_HW_STATE_ON };
enum { ATH12K_PCI_FLAG_INIT_DONE, ATH12K_MHI_INIT, ATH12K_MHI_POWER_ON,
       ATH12K_FLAG_RECOVERY, ATH12K_FLAG_CRASH_FLUSH, ATH12K_FLAG_QMI_FAIL,
       ATH12K_FLAG_CE_IRQ_ENABLED, ATH12K_FLAG_EXT_IRQ_ENABLED };
enum { PCI_COMMAND=4, PCI_MSI_FLAGS=2, PCI_MSI_FLAGS_ENABLE=1 };
struct ath12k_hw { int num_radio, state; } hw;
struct ath12k_base;
struct ath12k { ath12k_hw *ah; ath12k_base *ab; } ar;
struct controller { bool mhi_ctxt; int pm_state, pending_pkts; } ctrl;
struct ath12k_pci { u32 flags, mhi_state; controller *mhi_ctrl; } pci;
struct params { bool supports_suspend; } parameters;
struct ath12k_base {
    params *hw_params; int hw_rev, num_radios; struct { ath12k *ar; } pdevs[1];
    bool is_reset; u32 dev_flags;
} base;
struct Hardware { ath12k_hw *priv; } hwref, *g_hw=&hwref;
struct nw_board board, *nw_board=&board;
bool pci_started=true;
ath12k *ath12k_ah_to_ar(ath12k_hw*,int) { return &ar; }
ath12k_pci *ath12k_pci_priv(ath12k_base*) { return &pci; }
bool test_bit(unsigned i, u32 *v) { return *v & (1u << i); }
int atomic_read(int *v) { return *v; }
enum Fixture { Normal, Disabled, SkipOff, TxError, LostMsi, Pending, StuckMhi,
               RadioError, Canceled, TimedOut, NoRestart, NewSleep, MasterReappears,
               HostMappingLost, RestartLinkLost, BadBar, PauseFail, FailEarly, FailIPCR, LateError };
Fixture inject;
bool paused, up, fresh;
u32 clock_ms, msi, cmd, writes, late, resumed, stops, opens;
int readCfg(int off, int, u32 *v) {
    assert(!(inject==RestartLinkLost && resumed));
    switch (unsigned(off)) {
    case 0: *v=0x110717cb; break;
    case 4: *v=cmd; break;
    case 0x10: *v=0x41000004; break;
    case 0x14: *v=inject==BadBar; break;
    case 0x52: *v=msi; break;
    case 0x8000000a: *v=inject==Pending ? 32 : 0; break;
    default: assert(false);
    }
    return 0;
}
int writeCfg(int off, int n, u32 v) {
    assert(n==4 && off==PCI_COMMAND && (v==2 || v==6));
    // A failed firmware restart can still have live MSI and MHI context.
    if(msi || ctrl.mhi_ctxt) {
        assert(v==2 && (((inject==NoRestart || inject==FailIPCR) && writes==2) ||
                          (inject==LostMsi && writes==0)));
    }
    cmd=v; writes++; return 0;
}
void lx_idle(int n) { clock_ms+=n; }
bool nw_mainline_pending() { return false; }
int nw_wifi_radio_applied(int enabled) { return !enabled && !up; }
int nw_qrtr_mhi_pause() { if(inject==PauseFail)return -EBUSY; paused=true;return 0; }
int nw_qrtr_mhi_restart() {
    assert(paused && ctrl.mhi_ctxt); paused=false; return inject==FailIPCR ? -EIO : 0;
}
void nw_qrtr_endpoint_down() { assert(paused && !ctrl.mhi_ctxt); fresh=true; }
int ath12k_core_suspend(ath12k_base*) { assert(!up); return inject==TxError ? -EIO : 0; }
int ath12k_core_suspend_late(ath12k_base*) {
    assert(paused); late++;
    if(inject==LateError)return -EIO;
    if(inject==StuckMhi)return 0;
    pci.flags=pci.mhi_state=base.dev_flags=0; ctrl={false,1,0};
    if(inject!=LostMsi)msi=0;
    return 0;
}
void online() {
    pci={1u,6u,&ctrl}; ctrl={true,8,0};
    base.dev_flags=(1u<<ATH12K_FLAG_CE_IRQ_ENABLED)|(1u<<ATH12K_FLAG_EXT_IRQ_ENABLED);
    msi=1;
}
int ath12k_core_resume_early(ath12k_base*) {
    assert(cmd==6 && !msi && fresh); if(inject==FailEarly)return -EIO;
    online();return 0;
}
int ath12k_core_resume(ath12k_base*) {
    assert(!paused && cmd==6 && msi); resumed++;
    return inject==NoRestart || inject==RestartLinkLost ? -ETIMEDOUT : 0;
}
#include "nw_endpoint_pm.h"
struct sysctl_oid {};
struct sysctl_req { int *newptr; };
int reported;
int sysctl_handle_int(sysctl_oid*,int *v,int,sysctl_req *r) {
    if(r->newptr)*v=*r->newptr;else reported=*v;
    return 0;
}
"""

WORKER = r"""
using event_t = void *;
void thread_wakeup(event_t e) { assert(e==&gSleepAck && gSleepAck==gSleepStats.request); }
bool wifiRootRetained(nw_wifi_pm *pm) {
    if ((inject==HostMappingLost && writes && gSleepStats.phase==3) ||
        (inject==RestartLinkLost && resumed)) {
        nw_pm_note(pm, NW_PMI_LINK, 0); return false;
    }
    return true;
}
uint64_t pNow() { return clock_ms; }
int sheng_wifi_system_power(bool awake) {
    up=awake;
    hw.state=awake || inject==SkipOff ? ATH12K_HW_STATE_ON : ATH12K_HW_STATE_OFF;
    if(awake)opens++; else stops++;
    if(!awake && inject==Canceled)++gSleepGeneration;
    if(!awake && inject==TimedOut)gSleepTimeout=gSleepGeneration;
    return (!awake && inject==RadioError) ? -EIO : 0;
}
void wifiParkUntilResume(uint32_t req) {
    assert(gSleepAck==req);
    const bool accepted = inject==Normal || inject==NoRestart || inject==NewSleep ||
        inject==MasterReappears || inject==HostMappingLost || inject==RestartLinkLost || inject==FailEarly || inject==FailIPCR;
    assert(bool(tb710fu_wifi_sleep_ready())==accepted);
    if(inject==MasterReappears)cmd=6;
    if(inject!=Canceled)gSleepGeneration+=inject==NewSleep ? 2 : 1;
}
int nw_wifi_step() { return 0; }
uint64_t wifiIdleTicket() { return 0; }
void wifiIdleWait(int,uint64_t,bool,bool) { ++gSleepGeneration; }
"""

CASES = r"""
int arm(int mode) {
    sysctl_req req{&mode};return wifi_sleep_mode_sysctl(nullptr,nullptr,0,&req);
}
void run(Fixture f,int mode=2) {
    inject=f; cmd=6; up=true; paused=fresh=false;
    gSleepStats={};
    gSleepArmed=gSleepTimeout=gSleepFatal=gSleepAck=gSleepGeneration=0;
    gSleepOnline=1;
    writes=late=resumed=stops=opens=clock_ms=0;
    hw={1,ATH12K_HW_STATE_ON}; hwref.priv=&hw;parameters={f!=Disabled};
    base={&parameters,ATH12K_HW_WCN7850_HW20,1,{{&ar}},false,0};
    ar={&hw,&base};
    board.device_id=0x1107; board.msi_cap=0x50; board.cfg_read=readCfg; board.cfg_write=writeCfg;
    online();
    assert(tb710fu_wifi_sleep_ready() && !arm(mode));
    assert(bool(tb710fu_wifi_sleep_ready())==(mode!=2));
    gSleepGeneration++;
    assert(!tb710fu_wifi_sleep_ready() && arm(2)==EBUSY);
    wifiWorkerStandby(1);
    assert(!gSleepArmed && gSleepAck==1);
}
int main() {
    assert(arm(2)==ENXIO && arm(3)==EINVAL);
    run(Normal,0); assert(!late && !writes && stops && opens);
    assert(!arm(2) && !tb710fu_wifi_sleep_ready());
    assert(!arm(0) && tb710fu_wifi_sleep_ready());
    sysctl_req query{};
    auto checkTicket = [&](bool armed) {
        assert(!wifi_sleep_mode_sysctl(nullptr,nullptr,0,&query));
        assert(reported==(armed ? 2 : 0));
        assert(wifiTrialTicket(gSleepGeneration,false)==(armed ? gSleepGeneration+1 : 0));
        assert(bool(tb710fu_wifi_sleep_ready())!=armed);
    };
    elapsed=0;assert(arm(2)==EIO);checkTicket(false);
    elapsed=5000000000ull;assert(!arm(2));checkTicket(true);
    elapsed+=59999999999ull;checkTicket(true);++elapsed;checkTicket(false);
    assert(!arm(2));--elapsed;checkTicket(false);
    assert(!arm(2));elapsed=0;checkTicket(false);
    elapsed=5000000000ull;assert(!arm(2));elapsed+=60000000000ull; ++gSleepGeneration;
    wifiWorkerStandby(gSleepGeneration);
    assert(!late && gSleepStats.mode==0 && !gSleepArmed && !writes);
    run(Normal,1); assert(!late && !writes && !stops && !opens);
    run(Normal); assert(late==1 && resumed==1 && cmd==6 && writes==2 && opens==1);
    assert(gSleepStats.steps==1023 && gSleepStats.phase==4 && tb710fu_wifi_sleep_ready());
    run(NewSleep,0); assert(!opens && !tb710fu_wifi_sleep_ready());
    run(NewSleep); assert(!opens && resumed==1 && !tb710fu_wifi_sleep_ready());
    for(auto f : {Disabled, BadBar}) {
        run(f); assert(gSleepStats.park && !writes && !gSleepFatal && !opens && !stops && up);
        assert(gSleepStats.pre==2 && gSleepStats.enter_err && !gSleepStats.exit_err);
    }
    for(auto f : {SkipOff, TxError, PauseFail, LateError, RadioError, TimedOut, Canceled}) {
        run(f); assert(gSleepStats.park && !writes && !gSleepFatal && opens==1);
        if(f==PauseFail || f==LateError)assert(resumed==1);
    }
    for(auto f : {LostMsi, StuckMhi, Pending, MasterReappears, NoRestart, HostMappingLost, RestartLinkLost, FailEarly, FailIPCR}) {
        run(f); assert(gSleepFatal && !opens && !tb710fu_wifi_sleep_ready());
        if(f==Pending)assert(clock_ms==50 && cmd==2);
        if(f==MasterReappears || f==NoRestart || f==FailEarly || f==FailIPCR)
            assert(cmd==2 && (gSleepStats.steps & NW_PM_FENCED));
        if(f==HostMappingLost)assert(writes==1 && cmd==2);
        if(f==RestartLinkLost)assert(writes==2 && !(gSleepStats.steps & NW_PM_FENCED));
    }
}
"""


class EndpointSleep(unittest.TestCase):
    def test_ipcr_ownership(self):
        # A failed Linux prepare has already undone partial channel creation.
        # Only a later failure while posting DL buffers owns live channels.
        source = (MODULE / 'src/nw_qrtr_mhi.c').read_text()
        actual = source[source.index('static int probe('):source.index('static void removed(')]
        before = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
typedef unsigned long u64;
struct controller { int buffer_len; };
struct mhi_device { struct controller *mhi_cntrl; };
struct mhi_device_id;
static struct { struct mhi_device *dev; bool paused; } g_ep;
static int fail, clean, queued;
enum { DMA_FROM_DEVICE, MHI_EOT, MHI_STATE_M0 };
static int mhi_prepare_for_transfer(struct mhi_device *d) { return fail==1 ? -EIO : 0; }
static void mhi_unprepare_from_transfer(struct mhi_device *d) { clean++; }
static int mhi_get_free_desc_count(struct mhi_device *d,int dir) { return 2; }
static int mhi_get_mhi_state(struct controller *c) { return MHI_STATE_M0; }
static void *take(int size,u64 *bus) { return fail==2 ? NULL : &queued; }
static void drop(int size,void *p,int x) { assert(p==&queued); }
static struct { void *(*dma_alloc)(int,u64 *); void (*dma_free)(int,void *,int); } plat={take,drop},*lx_plat=&plat;
#define lx_log(...) ((void)0)
#define nw_qrtr_set_endpoint(...) ((void)0)
#define mhi_queue_buf(...) (fail==3 && ++queued==2 ? -EIO : 0)
"""
        after = r"""
int main(void) {
    struct controller c={8192};struct mhi_device d={&c};
    g_ep.dev=&d; g_ep.paused=true;
    for(fail=1;fail<=3;fail++){
        clean=0;assert(nw_qrtr_mhi_restart()!=0 && g_ep.paused);
        assert(clean==(fail==1 ? 0 : 1));
    }
    fail=clean=0;
    assert(!nw_qrtr_mhi_restart() && !g_ep.paused && !clean);
    assert(!nw_qrtr_mhi_pause() && g_ep.paused && clean==1);
    assert(nw_qrtr_mhi_pause()!=0 && clean==1);
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'ipcr.c'
            p.write_text(before + actual + after)
            exe = p.with_suffix('.out')
            subprocess.run([os.getenv('CC', 'cc'), '-std=c11', '-O2', str(p), '-o', str(exe)], check=True)
            subprocess.run([str(exe)], check=True, timeout=10)

    def test_retained_root_and_failure_isolation(self):
        board = (ROOT / 'package/Tb710fuWifi/Tb710fuWifiDriver.cpp').read_text()
        policy = board[board.index('static uint32_t gSleepGeneration;'):
                       board.index('static int wifi_sleep_status(')]
        worker = board[board.index('static int wifiDmaRetained('):
                       board.index('int stageAth12k(')]
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'fixture.cpp'
            p.write_text('#include <initializer_list>\n' + PREAMBLE + policy + WORKER +
                         'void IOSleep(unsigned) { assert(false); }\n' + worker + CASES)
            exe = p.with_suffix('.out')
            subprocess.run([os.getenv('CXX', 'c++'), '-std=c++17', '-O2',
                            '-I', str(MODULE/'src'), '-I', str(MODULE/'include'),
                            str(p), '-o', str(exe)], check=True)
            subprocess.run([str(exe)], timeout=10, check=True)


if __name__ == '__main__':
    unittest.main()
