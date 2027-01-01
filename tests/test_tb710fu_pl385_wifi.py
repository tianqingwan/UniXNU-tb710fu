"""Exercise PL385 production root MMIO, endpoint gates and Wi-Fi worker together."""
import os
from pathlib import Path
import runpy
import shlex
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "drivers/Ath12kWifi"
OLD = runpy.run_path(str(Path(__file__).with_name("test_tb710fu_wifi_endpoint.py")))

ROOT_IO = r"""
#include <cstring>
#include "Tb710fuWifiRegs.h"
constexpr unsigned kDbiMsiAddrLo=0x820, kDbiMsiAddrHi=0x824,
                   kDbiMsiEnable0=0x828, kDbiMsiMask0=0x82c;
unsigned dbi[1024], cfg[1024], smmu[4096];
struct { struct { unsigned *dbi, *cfg, *bar; uint64_t bar0; } pci; } gWifi;
struct { void *smmu; unsigned group, bank, cb; uint64_t iova, table; } gArena;
unsigned smmuRead(void *p,unsigned offset) {
    assert(p==smmu && offset < sizeof(smmu));
    return smmu[offset/4];
}
void IOSleep(unsigned ms) { assert(ms==1); clock_ms+=ms; }
auto &linkState = dbi[TB710FU_WIFI_PCI_PORT_DEBUG1/4];
void initRoot() {
    gWifi.pci={dbi,cfg,cfg,0x41000000};
    gArena={smmu,5,9,0x2000,0x98000000,0x123455000ull};
    memset(smmu,0,sizeof(smmu));
    smmu[0x800/4+5]=(1u<<31)|TB710FU_WIFI_ENDPOINT_SID;
    smmu[0xc00/4+5]=9;
    smmu[0x2000/4]=0x61;
    smmu[0x2020/4]=uint32_t(gArena.table);
    smmu[0x2024/4]=uint32_t(gArena.table>>32);
    linkState=16;
    dbi[kDbiMsiAddrLo/4]=uint32_t(gArena.iova);
    dbi[kDbiMsiAddrHi/4]=0;
    dbi[kDbiMsiMask0/4]=0;
    dbi[kDbiMsiEnable0/4]=~0u;
    cfg[TB710FU_WIFI_PCI_BAR0/4]=0x41000004;
    failRead=-1; cfgReads=0; edge=0;
}
"""

CASES = r"""
int main() {
    auto untouched=[](unsigned issue) {
        run(Normal);
        assert(gSleepStats.pre==2 && gSleepStats.enter_err==issue && gSleepStats.park);
        assert(!gSleepStats.steps && !gSleepStats.restore && !gSleepStats.exit_err);
        assert(!stops && !opens && !writes && !late && !resumed && !paused && up);
        assert(!gSleepStats.off && !gSleepStats.on && !gSleepFatal && gSleepOnline);
        assert(gSleepStats.phase==4 && !gSleepArmed);
        if(issue<=NW_PMI_ROOT_BAR) assert(!cfgReads);
    };
    initRoot(); gArena.smmu=nullptr; untouched(NW_PMI_MAP);
    initRoot(); linkState=0; untouched(NW_PMI_LINK); assert(clock_ms==20);
    initRoot(); linkState=~0u; untouched(NW_PMI_LINK); assert(!clock_ms);
    initRoot(); linkState|=1u<<29; untouched(NW_PMI_LINK);
    initRoot(); smmu[0]=1; untouched(NW_PMI_SCR);
    initRoot(); smmu[0x800/4+5]^=1; untouched(NW_PMI_SMR);
    initRoot(); smmu[0xc00/4+5]|=1u<<16; untouched(NW_PMI_S2CR);
    initRoot(); smmu[0x2000/4]=~0u; untouched(NW_PMI_SCTLR);
    initRoot(); smmu[0x2058/4]=4; untouched(NW_PMI_FSR);
    assert(gSleepStats.detail==4 && smmu[0x2058/4]==4);
    initRoot(); ++smmu[0x2020/4]; untouched(NW_PMI_TTBR_LO);
    initRoot(); ++smmu[0x2024/4]; untouched(NW_PMI_TTBR_HI);
    initRoot(); ++dbi[kDbiMsiAddrLo/4]; untouched(NW_PMI_IMSI_LO);
    initRoot(); ++dbi[kDbiMsiAddrHi/4]; untouched(NW_PMI_IMSI_HI);
    initRoot(); ++dbi[kDbiMsiMask0/4]; untouched(NW_PMI_IMSI_MASK);
    initRoot(); --dbi[kDbiMsiEnable0/4]; untouched(NW_PMI_IMSI_ENABLE);
    initRoot(); cfg[TB710FU_WIFI_PCI_BAR0/4]=0; untouched(NW_PMI_ROOT_BAR);
    initRoot(); failRead=0; untouched(NW_PMI_PCI_ID);
    initRoot(); failRead=0x10; untouched(NW_PMI_PCI_BAR);
    initRoot(); failRead=0x14; untouched(NW_PMI_PCI_HIGH);
    initRoot(); failRead=4; untouched(NW_PMI_CMD);
    initRoot(); failRead=0x52; untouched(NW_PMI_MSI);
    initRoot(); edge=1; untouched(NW_PMI_REQUEST);
    initRoot(); edge=2; untouched(NW_PMI_REQUEST);

    // PL385's connected station returned FORMAT=2 on a nonzero context bank.
    // Only the exact observed value and the existing zero baseline are clean.
    auto connected=[] {
        initRoot();
        assert(gArena.bank!=0);
        smmu[0x2058/4]=0x400u;
    };
    for(unsigned i=0;i<32;++i) {
        if(i==10)continue;
        for(unsigned format : {0u,0x400u}) {
            initRoot();
            const unsigned bad=format | (1u<<i);
            smmu[0x2058/4]=bad;
            untouched(NW_PMI_FSR);
            assert(gSleepStats.detail==bad && smmu[0x2058/4]==bad);
        }
    }
    initRoot(); smmu[0x2058/4]=~0u; untouched(NW_PMI_FSR);
    assert(gSleepStats.detail==~0u);
    connected(); gArena.bank=0; untouched(NW_PMI_MAP);
    connected(); ++smmu[0x2020/4]; untouched(NW_PMI_TTBR_LO);
    connected(); ++smmu[0x2024/4]; untouched(NW_PMI_TTBR_HI);
    connected(); ++dbi[kDbiMsiAddrLo/4]; untouched(NW_PMI_IMSI_LO);
    connected(); ++dbi[kDbiMsiAddrHi/4]; untouched(NW_PMI_IMSI_HI);
    connected(); ++dbi[kDbiMsiMask0/4]; untouched(NW_PMI_IMSI_MASK);
    connected(); --dbi[kDbiMsiEnable0/4]; untouched(NW_PMI_IMSI_ENABLE);
    connected(); cfg[TB710FU_WIFI_PCI_BAR0/4]=0; untouched(NW_PMI_ROOT_BAR);
    connected(); failRead=4; untouched(NW_PMI_CMD);
    connected(); failRead=0x52; untouched(NW_PMI_MSI);
    connected(); edge=5; run(Normal);
    assert(gSleepStats.pre==1 && gSleepStats.phase==4 && gSleepStats.steps==1023);
    assert(!gSleepStats.enter_err && !gSleepStats.exit_err && !gSleepFatal);
    assert(stops==1 && opens==1 && writes==2 && cmd==6 && smmu[0x2058/4]==0x400u);
    connected(); edge=6; run(Normal);
    assert(gSleepStats.steps==31 && gSleepFatal && !opens && writes==1 && cmd==2);
    assert(gSleepStats.exit_err==NW_PMI_FSR && gSleepStats.exit_detail==0x402u);

    // Same PL384 signature, but induced only *after* the successful preflight.
    // No reopen through a broken root, even when no TX step was completed.
    initRoot(); edge=3; run(Normal);
    assert(gSleepStats.pre==1 && stops==1 && !opens && !writes && !gSleepStats.steps);
    assert(gSleepStats.park==-EIO && gSleepStats.restore==-EIO && gSleepFatal);
    assert(gSleepStats.enter_err==NW_PMI_LINK && gSleepStats.exit_err==NW_PMI_FSR);
    assert(gSleepStats.exit_detail==2 && !gSleepStats.on);
    initRoot(); edge=4; run(Normal);
    assert(gSleepStats.enter_err==NW_PMI_MSI && gSleepStats.exit_err==NW_PMI_RADIO_ON);
    assert(gSleepStats.off && gSleepStats.on && !writes && gSleepFatal);
    initRoot(); edge=5; run(Normal);
    assert(!gSleepFatal && gSleepStats.steps==1023 && gSleepStats.on && gSleepStats.off);
    assert(!gSleepStats.enter_err && !gSleepStats.exit_err && writes==2);
    // The passive boot observation neither claims a sleep nor leaves a vote.
    initRoot();
    wifiBootCheck();
    assert(!gBootCheck && !cfgReads); // already slept
    gSleepGeneration=0;
    gSleepArmed=1;
    wifiBootCheck();
    assert(!gBootCheck && !cfgReads);
    gSleepArmed=0;
    wifiBootCheck();
    assert(gBootCheck==1 && !gBootIssue && cfgReads && !gSleepArmed && !gSleepGeneration);
    gBootCheck=0;
    smmu[0x2058/4]=8;
    wifiBootCheck();
    assert(gBootCheck==2 && gBootIssue==NW_PMI_FSR && gBootDetail==8);
    assert(writes==2 && stops==1 && opens==1 && !gSleepFatal && gSleepOnline);
    connected(); gBootCheck=0;
    wifiBootCheck();
    assert(gBootCheck==1 && !gBootIssue && !gBootDetail && cfgReads);
    assert(!gSleepArmed && !gSleepGeneration && smmu[0x2058/4]==0x400u);
    assert(writes==2 && stops==1 && opens==1 && !gSleepFatal && gSleepOnline);
}
"""


class WifiPreflight(unittest.TestCase):
    def test_worker_and_mmio(self):
        board = (ROOT / "package/Tb710fuWifi/Tb710fuWifiDriver.cpp").read_text()
        policy = board[board.index("static uint32_t gBootCheck"):
                       board.index("static int wifi_sleep_status(")]
        worker = board[board.index("static bool wifiRootRetained("):board.index("int stageAth12k(")]
        check = board.index("static int wifiBootLive(")
        worker += board[check:board.index("} /* namespace */", check)]
        pre = OLD["PREAMBLE"].replace("int readCfg(", "int failRead, cfgReads, edge;\nint readCfg(")
        pre = pre.replace("switch (unsigned(off))", "++cfgReads; if(off==failRead)return -EIO; switch (unsigned(off))")
        fake = OLD["WORKER"]
        fake = fake[:fake.index("bool wifiRootRetained(")] + fake[fake.index("uint64_t pNow()"):]
        fake = fake.replace("    up=awake;", """
    assert(edge>=3);
    if(!awake && edge==3)linkState=0;
    if(!awake && edge==4)msi=0;
    if(awake && edge==4){++opens;return -EIO;}
    up=awake;""")
        fake = fake[:fake.index("    const bool accepted")] + """
    const bool accepted = edge==5 || edge==6;
    if(edge==6)smmu[0x2058/4]|=2;
    if(edge==3){linkState=16; smmu[0x2058/4]=2;}
""" + fake[fake.index("    assert(bool(tb710fu_wifi_sleep_ready())"):]
        # Simulate a notifier timeout or early wake during a read-only pass.
        root_io = ROOT_IO.replace("return smmu[offset/4];", """
    if(!offset && edge==1)gSleepTimeout=gSleepGeneration;
    if(!offset && edge==2)++gSleepGeneration;
    return smmu[offset/4];""")
        setup = OLD["CASES"].split("int main()")[0]
        src = "#include <initializer_list>\n" + pre + policy + root_io + fake + worker + setup + CASES
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "wifi"
            cxx = shlex.split(os.getenv("CXX", "c++")) + shlex.split(os.getenv("CXXFLAGS", ""))
            subprocess.run([*cxx, "-std=c++17", "-I", str(MODULE / "src"), "-I", str(MODULE / "include"),
                            "-I", str(ROOT / "package/Tb710fuWifi"), "-x", "c++", "-", "-o", str(exe)],
                           input=src, text=True, check=True)
            subprocess.run([str(exe)], check=True, timeout=10, stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    unittest.main()
