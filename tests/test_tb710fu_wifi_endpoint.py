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

enum { ATH12K_HW_STATE_OFF, ATH12K_HW_WCN7850_HW20 };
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
               HostMappingLost, BadBar, PauseFail, FailEarly, FailIPCR, LateError };
Fixture inject;
bool paused, up, fresh;
u32 clock_ms, msi, cmd, writes, late, resumed, stops, opens;
int readCfg(int off, int, u32 *v) {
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
    assert(n==4 && off==PCI_COMMAND && (v==2 || v==6) && !msi && !ctrl.mhi_ctxt);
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
    return inject==NoRestart ? -ETIMEDOUT : 0;
}
#include "nw_endpoint_pm.h"
struct sysctl_oid {};
struct sysctl_req { int *newptr; };
int sysctl_handle_int(sysctl_oid*,int *v,int,sysctl_req *r) { *v=*r->newptr;return 0; }
"""

WORKER = r"""
bool wifiRootRetained() { return !(inject==HostMappingLost && writes); }
uint64_t pNow() { return clock_ms; }
int sheng_wifi_system_power(bool awake) {
    up=awake;
    if(awake)opens++; else stops++;
    if(!awake && inject==Canceled)++gSleepGeneration;
    if(!awake && inject==TimedOut)gSleepTimeout=gSleepGeneration;
    return (!awake && inject==RadioError) ? -EIO : 0;
}
void wifiParkUntilResume(uint32_t req) {
    assert(gSleepAck==req);
    const bool accepted = inject==Normal || inject==NoRestart || inject==NewSleep ||
        inject==MasterReappears || inject==HostMappingLost || inject==FailEarly || inject==FailIPCR;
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
    hw={1,0}; hwref.priv=&hw;parameters={f!=Disabled};
    base={&parameters,ATH12K_HW_WCN7850_HW20,1,{{&ar}},false,0};
    ar={&hw,&base};
    board.device_id=0x1107; board.msi_cap=0x50; board.cfg_read=readCfg; board.cfg_write=writeCfg;
    online();
    if(f==SkipOff)hw.state=1;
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
    run(Normal,1); assert(!late && !writes && !stops && !opens);
    run(Normal); assert(late==1 && resumed==1 && cmd==6 && writes==2 && opens==1);
    assert(gSleepStats.steps==1023 && gSleepStats.phase==4 && tb710fu_wifi_sleep_ready());
    run(NewSleep,0); assert(!opens && !tb710fu_wifi_sleep_ready());
    run(NewSleep); assert(!opens && resumed==1 && !tb710fu_wifi_sleep_ready());
    for(auto f : {Disabled, SkipOff, TxError, PauseFail, LateError, BadBar, RadioError, TimedOut, Canceled}) {
        run(f); assert(gSleepStats.park && !writes && !gSleepFatal && opens==1);
        if(f==PauseFail || f==LateError)assert(resumed==1);
    }
    for(auto f : {LostMsi, StuckMhi, Pending, MasterReappears, NoRestart, HostMappingLost, FailEarly, FailIPCR}) {
        run(f); assert(gSleepFatal && !opens && !tb710fu_wifi_sleep_ready());
        if(f==Pending)assert(clock_ms==50 && cmd==2);
        if(f==HostMappingLost)assert(writes==1 && cmd==2);
    }
}
"""


class EndpointSleep(unittest.TestCase):
    def test_retained_root_and_failure_isolation(self):
        board = (ROOT / 'package/Tb710fuWifi/Tb710fuWifiDriver.cpp').read_text()
        policy = board[board.index('static uint32_t gSleepGeneration;'):
                       board.index('static int wifi_sleep_status(')]
        worker = board[board.index('static void wifiWorkerStandby('):
                       board.index('int stageAth12k(')]
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'fixture.cpp'
            p.write_text('#include <initializer_list>\n' + PREAMBLE + policy + WORKER + worker + CASES)
            exe = p.with_suffix('.out')
            subprocess.run([os.getenv('CXX', 'c++'), '-std=c++17', '-O2',
                            '-I', str(MODULE/'src'), '-I', str(MODULE/'include'),
                            str(p), '-o', str(exe)], check=True)
            subprocess.run([str(exe)], timeout=10, check=True)


if __name__ == '__main__':
    unittest.main()
