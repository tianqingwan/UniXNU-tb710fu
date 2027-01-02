/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Optional TB710FU PCIe0 state transitions.  Only the WLAN worker may run
 * these, after the PL385 MHI stop, MSI disable, BME clear and pending drain.
 * No BAR access while parked. Keep PERST under this driver's ownership,
 * reset only WLAN_EN, leave BT_EN, shared NoC votes, rails and RET_ON alone.
 *
 * References: Linux pcie-qcom.c qcom_pcie_host_pme_turn_off and
 * qcom_pcie_get_ltssm, pcie-designware-host.c dw_pcie_suspend_noirq,
 * phy-qcom-qmp-pcie.c qmp_pcie_power_off/on and gcc-sm8650.c.
 */
#ifndef TB710FU_WIFI_PCIE_PM_H
#define TB710FU_WIFI_PCIE_PM_H
#include "Tb710fuWifiRegs.h"
#include "Tb710fuWifiPcieTables.h"

namespace TbWifiBus {
enum Space { Gcc, Phy, Tcsr, Tlmm, Parf, Dbi, Atu, Cfg };
enum Step : unsigned {
    Mask = 1u, D3 = 2u, Pme = 4u, L2 = 8u, Reset = 16u, Pipe = 32u,
    Qmp = 64u, Ref = 128u, PhyUp = 256u, Trained = 512u, D0 = 1024u,
    Restored = 2048u, Detect = 4096u, L2Timeout = 8192u, WlanOff = 16384u,
    RcReset = 32768u, PhyReset = 65536u, ClockOff = 131072u,
    ClockOn = 262144u, ParfUp = 524288u, WlanOn = 1048576u
};
enum Error : unsigned {
    None, Canceled, Domain, Identity, Capability, Endpoint, Root, Pins,
    Clocks, MsiFence, PowerState, TurnOff, Perst, StopPipe, StopPhy, StopRef,
    StartRef, StartPhy, Route, Train, WakeD0, Config, Interrupts, Ownership,
    WlanStop, WlanStart, StopClocks, StartClocks, RcBcr, PhyBcr, ParfSetup, DmaGuard
};
constexpr unsigned perst = TB710FU_WIFI_GPIO_PERST * TB710FU_WIFI_TLMM_STRIDE;
constexpr unsigned gpio = perst + TB710FU_WIFI_TLMM_IO_OFFSET;
constexpr unsigned wlan = TB710FU_WIFI_GPIO_WLAN_EN * TB710FU_WIFI_TLMM_STRIDE;
constexpr unsigned wlanIo = wlan + TB710FU_WIFI_TLMM_IO_OFFSET;
constexpr unsigned pipe = 1u << 4;
// Only the PCIe0 bits from tb710fu_wifi_gcc_plan. Neither the HLOS
// SN4/CN0/SH1 votes nor the common PCIe/Aggregator branches have a
// Wi-Fi-exclusive owner on TB710FU. Do not collapse either RET_ON GDSC.
constexpr unsigned portClocks = 0x2fu, rateClock = 1u << 22;
constexpr unsigned msiLo = 0x820, msiHi = 0x824, msiEn = 0x828, msiMask = 0x82c, msiStatus = 0x830;
constexpr unsigned elbi = unsigned(TB710FU_WIFI_PCIE_ELBI_BASE - TB710FU_WIFI_PCIE_DBI_BASE) + 4;
static_assert(elbi + 4 <= TB710FU_WIFI_PCIE_DBI_BYTES, "ELBI_SYS_CTRL must be mapped");

struct Image {
    unsigned steps, error, undo, pmcsr, slept, ltssm, phyStatus, stale, request;
    unsigned pm, pcie, msi, command, bar, devCtl, linkCtl, devCtl2, msiCtl;
    unsigned address, upper, data, vectorMask;
    unsigned atu[2][7], ctrl2[2], sidOffset, sid, sidCtl, bus, rootCmd, imsi[3];
    unsigned pmeUs, substep, dbg0, dbg1, trainMs, trainChanges, halt, quiet;
    unsigned gdsc, phyGdsc, phyCfg, rcCfg, auxCfg, rateCfg;
    bool dirty, pmeSent, phyTouched, wlanTouched;
};

template<class IO> struct Transition {
    IO &io;
    Image &s;

    unsigned rd(Space block, unsigned reg) { return io.read(block, reg); }
    void wr(Space block, unsigned reg, unsigned value) { io.write(block, reg, value); }
    bool bits(Space b, unsigned reg, unsigned mask, unsigned value) {
        unsigned old = rd(b,reg);
        if (old == ~0u) return false;
        wr(b,reg,(old & ~mask) | (value & mask));
        unsigned now = rd(b,reg);
        return now != ~0u && (now & mask) == (value & mask);
    }
    bool valid() { return io.live(s.request); }
    bool link() {
        s.dbg1 = rd(Dbi,TB710FU_WIFI_PCI_PORT_DEBUG1);
        return (s.dbg1 & ((1u<<29)|16u)) == 16u;
    }
    bool domains() {
        for (unsigned i = 0; i != 101; ++i) {
            unsigned a = s.gdsc = rd(Gcc,TB710FU_WIFI_GCC_PCIE0_GDSC + 4);
            unsigned b = s.phyGdsc = rd(Gcc,TB710FU_WIFI_GCC_PCIE0_PHY_GDSC + 4);
            if (a != ~0u && b != ~0u && (a & b & (1u << 16))) return true;
            io.delay(10);
        }
        return false;
    }
    // Only inspect the standard capability list. MSI and PCIe offsets must
    // agree with the attached ath12k device. Cyclic or truncated lists fail.
    bool caps(unsigned pcieCap, unsigned msiCap) {
        unsigned cap = rd(Cfg,0x34) & 255u;
        for (unsigned i = 0; i < 48 && cap; ++i) {
            if (cap < 0x40 || cap > 0xfc || (cap & 3)) return false;
            unsigned v = rd(Cfg,cap);
            if (v == ~0u) return false;
            switch (v & 255u) {
                case 1: if (s.pm || cap > 0xf8) return false; s.pm=cap; break;
                case 5: if (s.msi || cap > 0xe8) return false; s.msi=cap; break;
                case 16: if (s.pcie || cap > 0xd4) return false; s.pcie=cap; break;
            }
            cap = (v >> 8) & 255u;
        }
        return !cap && s.pm && s.pcie && s.msi && s.pcie == pcieCap && s.msi == msiCap;
    }
    unsigned atuReg(unsigned j) { return j == 6 ? 0x20u : (j + 1u) * 4u; }
    static unsigned sidReg() {
        // CRC-8 over BDF 01:00.0, matching the boot table in Tb710fuWifiPcie.
        unsigned v = 1;
        for (unsigned n=0; n<16; ++n) v = ((v<<1) ^ ((v & 128u) ? 7u : 0u)) & 255u;
        return TB710FU_WIFI_PARF_BDF_TO_SID + 4*v;
    }
    bool snapshotRoute() {
        s.sidOffset=sidReg();
        s.sid=rd(Parf,s.sidOffset);
        s.sidCtl=rd(Parf,TB710FU_WIFI_PARF_BDF_TO_SID_CFG);
        s.bus=rd(Dbi,TB710FU_WIFI_PCI_BUS_NUMBERS);
        s.rootCmd=rd(Dbi,4) & 0xffffu;
        if (s.sid != 0x01000100u || (s.sidCtl & 1u) || (s.bus & 0xffffffu) != 0x010100u ||
            s.rootCmd == 0xffffu || (s.rootCmd & 6u) != 6u) return false;
        for (unsigned i=0; i<3; ++i) s.imsi[i]=rd(Dbi,msiLo + 4*i);
        if (s.imsi[2] != ~0u || rd(Dbi,msiMask)) return false;
        for (unsigned n=0; n<2; ++n) {
            unsigned base=n*TB710FU_WIFI_ATU_REGION_STRIDE;
            unsigned *a=s.atu[n];
            a[0]=rd(Atu,base);
            for (unsigned j=1; j<7; ++j) a[j]=rd(Atu,base + atuReg(j));
            s.ctrl2[n]=rd(Atu,base+4);
            if (s.ctrl2[n] == ~0u || !(s.ctrl2[n] & (1u<<31)) || (a[0]&31u) != (n ? 0u : 4u) ||
                a[1] != (n ? TB710FU_WIFI_PCIE_MMIO_BASE : TB710FU_WIFI_PCIE_CFG_BASE) ||
                a[2] || a[4] != (n ? a[1] : 0x01000000u) || a[5]) return false;
        }
        return true;
    }
    bool snapshotEndpoint(unsigned pcieCap, unsigned msiCap, unsigned expectedBar) {
        if (!caps(pcieCap,msiCap)) return false;
        s.pmcsr=rd(Cfg,s.pm+4);
        s.command=rd(Cfg,4) & 0xffffu;
        s.bar=rd(Cfg,0x10);
        s.devCtl=rd(Cfg,s.pcie+8);
        s.linkCtl=rd(Cfg,s.pcie+16);
        s.devCtl2=rd(Cfg,s.pcie+40);
        s.msiCtl=rd(Cfg,s.msi);
        const bool wide=s.msiCtl & (1u<<23);
        s.address=rd(Cfg,s.msi+4);
        if (wide) s.upper=rd(Cfg,s.msi+8);
        s.data=rd(Cfg,s.msi+(wide ? 12u : 8u));
        if (s.msiCtl & (1u<<24)) s.vectorMask=rd(Cfg,s.msi+(wide ? 16u : 12u));
        return !(s.pmcsr & 3u) && (s.command & 6u) == 2u &&
               (s.bar & ~15u) == expectedBar && (!(s.bar & 4u) || !rd(Cfg,0x14)) &&
               !(s.devCtl & (1u<<21)) && s.linkCtl != ~0u && s.devCtl2 != ~0u &&
               !(s.msiCtl & (1u<<16)) && s.address != ~0u && s.data != ~0u;
    }
    unsigned enter(unsigned level, unsigned pcieCap, unsigned msiCap, unsigned bar) {
        if (!valid()) return Canceled;
        if (level < 1 || level > 3 || !domains()) return Domain;
        // Recheck local DBI through short retraining, just as PL385
        // does. Never access CFG0 until the link is stably addressable.
        for (unsigned ms=0; !link(); ++ms) {
            if (ms>=20) return Identity;
            if (!valid()) return Canceled;
            io.sleep(1);
        }
        if (!valid()) return Canceled;
        if (rd(Cfg,0) != 0x110717cbu) return Identity;
        if (!snapshotEndpoint(pcieCap,msiCap,bar)) return Capability;
        if (!snapshotRoute()) return Root;
        if (level >= 2 && (!ownedOutput(perst,true) || !ownedOutput(wlan,true) ||
            !enabled(Parf,TB710FU_WIFI_PARF_LTSSM,256u))) return Pins;
        if (level >= 2) {
            s.auxCfg=rd(Gcc,TB710FU_WIFI_GCC_RCG_AUX+4);
            s.rateCfg=rd(Gcc,TB710FU_WIFI_GCC_RCG_RCHNG+4);
            if (s.auxCfg==~0u || s.rateCfg==~0u || !ownedVotes() ||
                !enabled(Tcsr,TB710FU_WIFI_TCSR_CLKREF_OFF,1u)) return Clocks;
        }
        if (level == 3 && ((rd(Gcc,TB710FU_WIFI_GCC_PIPE_MUX) & 3u) ||
            (rd(Phy,TB710FU_WIFI_PHY_SW_RESET) & 1u) ||
            (rd(Phy,TB710FU_WIFI_PHY_POWER_DOWN) & 3u) != 3u ||
            (rd(Phy,TB710FU_WIFI_PHY_START_CONTROL) & 3u) != 3u)) return Clocks;
        if (!valid()) return Canceled;
        s.dirty=true;
        wr(Dbi,msiMask,~0u);
        if (rd(Dbi,msiMask) != ~0u) return MsiFence;
        s.steps |= Mask;
        // PMCSR.PME_Status is W1C. Temporarily disable PME for RTC-only sleep.
        wr(Cfg,s.pm+4,(s.pmcsr & ~0x8103u) | 3u);
        io.sleep(10);
        s.slept=rd(Cfg,s.pm+4);
        if (s.slept == ~0u || (s.slept & 3u) != 3u) return PowerState;
        s.steps |= D3;
        if (!valid()) return Canceled;
        if (level == 1) return None;

        // qcom_pcie_dw_ops supplies this dedicated PME path instead of
        // DesignWare's generic outbound MSG iATU window. Do not steal CFG0.
        s.pmeSent=true;
        wr(Dbi,elbi,1u<<4);
        // Read the local bridge, never remote CFG0 after this point.
        if (rd(Dbi,elbi)==~0u) return TurnOff;
        s.steps |= Pme;
        for (;;) {
            unsigned l=rd(Parf,TB710FU_WIFI_PARF_LTSSM);
            if (l == ~0u) return TurnOff;
            s.ltssm=l & 63u;
            const bool linked=link();
            if (s.dbg1==~0u) return TurnOff;
            if (s.ltssm == 0x15u) { s.steps |= L2; break; }
            if (!linked && (s.ltssm==0 || s.ltssm==1 || s.ltssm==5 || s.ltssm==6)) {
                s.steps |= Detect;
                break;
            }
            if (!valid()) return Canceled;
            if (s.pmeUs>=10000u) break;
            io.delay(1000);
            s.pmeUs+=1000;
        }
        io.delay(1);
        if (!valid()) return Canceled;
        if (!hold()) return Perst;
        s.steps |= Reset;
        // A timeout is only a warning after the now inert endpoint is
        // physically isolated. Never turn L0 into a synthetic L2 receipt.
        if (!(s.steps&(L2|Detect))) s.steps |= L2Timeout;
        io.delay(1000);
        if (!valid()) return Canceled;
        if (!ownedOutput(wlan,true)) return Pins;
        s.wlanTouched=true;
        if (!bits(Tlmm,wlanIo,2u,0u)) return WlanStop;
        s.steps |= WlanOff;
        if (level == 2) return valid() ? None : Canceled;
        if (!valid()) return Canceled;
        s.phyTouched=true;
        // gcc_pcie_0_pipe_clk uses BRANCH_HALT_SKIP. Drop our vote only.
        if (!bits(Gcc,TB710FU_WIFI_GCC_VOTE8,pipe,0) ||
            !bits(Gcc,TB710FU_WIFI_GCC_PIPE_MUX,3u,2u)) return StopPipe;
        s.steps |= Pipe;
        if (!bits(Phy,TB710FU_WIFI_PHY_SW_RESET,1,1) ||
            !bits(Phy,TB710FU_WIFI_PHY_START_CONTROL,3,0) ||
            !bits(Phy,TB710FU_WIFI_PHY_POWER_DOWN,3,0)) return StopPhy;
        s.steps |= Qmp;
        if (!valid()) return Canceled;
        if (!bits(Tcsr,TB710FU_WIFI_TCSR_CLKREF_OFF,1,0)) return StopRef;
        s.steps |= Ref;
        if (!valid()) return Canceled;
        if (!bits(Gcc,TB710FU_WIFI_GCC_VOTE0,rateClock,0) ||
            !bits(Gcc,TB710FU_WIFI_GCC_VOTE8,portClocks,0)) return StopClocks;
        s.steps |= ClockOff;
        return valid() ? None : Canceled;
    }
    bool enabled(Space block,unsigned reg,unsigned mask) {
        const unsigned word=rd(block,reg);
        return word!=~0u && (word&mask)==mask;
    }
    bool ownedOutput(unsigned pin, bool high) {
        const unsigned ctl=rd(Tlmm,pin), value=rd(Tlmm,pin+TB710FU_WIFI_TLMM_IO_OFFSET);
        return (ctl&0x23cu)==0x200u && value!=~0u && ((value&2u)!=0)==high;
    }
    bool hold() {
        return bits(Tlmm,gpio,2u,0u) &&
               bits(Parf,TB710FU_WIFI_PARF_LTSSM,256u,0u) && ownedOutput(perst,false);
    }
    template<unsigned N>
    void table(const Tb710fuWifiPhyInit (&a)[N], unsigned delta=0) {
        for (unsigned i=0; i<N; ++i) {
            wr(Phy,a[i].offset,a[i].value);
            if (delta) wr(Phy,a[i].offset+delta,a[i].value);
        }
    }
    bool restoreParent(unsigned reg,unsigned saved) {
        const unsigned cmd=rd(Gcc,reg);
        if (cmd==~0u || (cmd&1u)) return false;
        if (rd(Gcc,reg+4)==saved) return true;
        wr(Gcc,reg+4,saved);
        wr(Gcc,reg,cmd | 1u);
        for (unsigned i=0;i<100;++i) {
            if (!(rd(Gcc,reg)&1u)) return rd(Gcc,reg+4)==saved;
            io.delay(1);
        }
        return false;
    }
    bool running(unsigned reg) {
        for (unsigned us=0;us<200;++us) {
            s.halt=rd(Gcc,reg);
            if (s.halt==~0u) return false;
            if (!(s.halt&(1u<<31)) || ((s.halt>>28)&7u)==2u) return true;
            io.delay(1);
        }
        return false;
    }
    bool ownedVotes() {
        return enabled(Gcc,TB710FU_WIFI_GCC_VOTE8,portClocks|pipe) &&
               enabled(Gcc,TB710FU_WIFI_GCC_VOTE0,rateClock);
    }
    bool restartClocks() {
        if (!restoreParent(TB710FU_WIFI_GCC_RCG_AUX,s.auxCfg) ||
            !restoreParent(TB710FU_WIFI_GCC_RCG_RCHNG,s.rateCfg)) return false;
        // Retained B2: leave the live PHY's PIPE mux alone. Reassert only
        // missing controller votes, before reading the first PARF register.
        if (s.phyTouched && !bits(Gcc,TB710FU_WIFI_GCC_PIPE_MUX,3,2)) return false;
        if (s.phyTouched || !ownedVotes()) {
            if (!bits(Gcc,TB710FU_WIFI_GCC_VOTE8,portClocks|pipe,portClocks|pipe) ||
                !bits(Gcc,TB710FU_WIFI_GCC_VOTE0,rateClock,rateClock)) return false;
            io.delay(200);
        }
        // PIPE and MSTR are HALT_SKIP on SM8650.
        return running(TB710FU_WIFI_GCC_HALT_SLV) &&
               running(TB710FU_WIFI_GCC_HALT_CFG) &&
               running(TB710FU_WIFI_GCC_HALT_AUX) &&
               running(TB710FU_WIFI_GCC_HALT_RCHNG) &&
               running(TB710FU_WIFI_GCC_HALT_Q2A);
    }
    bool pulse(unsigned reg,unsigned &word) {
        if (!bits(Gcc,reg,1,1)) return false;
        io.delay(1000);
        if (!bits(Gcc,reg,1,0)) return false;
        io.delay(1000);
        word=rd(Gcc,reg);
        return !(word&1);
    }
    bool fullParf() {
        // Board boot recipe, with PERST held. Restore the local apertures
        // before touching DBI/iATU, never the other 255 SID entries.
        wr(Parf,TB710FU_WIFI_PARF_DEVICE_TYPE,TB710FU_WIFI_PARF_DEVICE_TYPE_RC);
        if (!bits(Parf,TB710FU_WIFI_PARF_PHY_CTRL,TB710FU_WIFI_PARF_PHY_TEST_PWR_DOWN,0)) return false;
        wr(Parf,TB710FU_WIFI_PARF_DBI_BASE_V2,unsigned(TB710FU_WIFI_PCIE_DBI_BASE));
        wr(Parf,TB710FU_WIFI_PARF_DBI_BASE_V2_HI,0);
        wr(Parf,TB710FU_WIFI_PARF_ATU_BASE,unsigned(TB710FU_WIFI_PCIE_ATU_BASE));
        wr(Parf,TB710FU_WIFI_PARF_ATU_BASE_HI,0);
        wr(Parf,TB710FU_WIFI_PARF_SLV_SPACE_V2,0);
        wr(Parf,TB710FU_WIFI_PARF_SLV_SPACE_V2_HI,0x80000000u);
        return bits(Parf,TB710FU_WIFI_PARF_SYS_CTRL,1u<<29,0) &&
            bits(Parf,TB710FU_WIFI_PARF_MHI_CLOCK_RESET_CTRL,1u,1u) &&
            bits(Parf,TB710FU_WIFI_PARF_PM_CTRL,1u<<5,0) &&
            bits(Parf,TB710FU_WIFI_PARF_AXI_MSTR_WR_ADDR_HALT_V2,1u<<31,1u<<31) &&
            bits(Parf,TB710FU_WIFI_PARF_LTSSM,256u,0u) &&
            (rd(Parf,TB710FU_WIFI_PARF_DEVICE_TYPE)&0xfu)==TB710FU_WIFI_PARF_DEVICE_TYPE_RC &&
            rd(Parf,TB710FU_WIFI_PARF_DBI_BASE_V2)==unsigned(TB710FU_WIFI_PCIE_DBI_BASE) &&
            rd(Parf,TB710FU_WIFI_PARF_ATU_BASE)==unsigned(TB710FU_WIFI_PCIE_ATU_BASE) &&
            !rd(Parf,TB710FU_WIFI_PARF_DBI_BASE_V2_HI) &&
            !rd(Parf,TB710FU_WIFI_PARF_ATU_BASE_HI);
    }
    unsigned restartPhy() {
        if (!bits(Phy,TB710FU_WIFI_PHY_SW_RESET,1,1) ||
            !bits(Phy,TB710FU_WIFI_PHY_START_CONTROL,3,0) ||
            !bits(Phy,TB710FU_WIFI_PHY_POWER_DOWN,3,3)) return StartPhy;
        table(tb710fu_wifi_phy_serdes);
        table(tb710fu_wifi_phy_tx,TB710FU_WIFI_PHY_TX2_DELTA);
        table(tb710fu_wifi_phy_rx,TB710FU_WIFI_PHY_RX2_DELTA);
        table(tb710fu_wifi_phy_pcs);
        table(tb710fu_wifi_phy_pcs_misc);
        if (!bits(Gcc,TB710FU_WIFI_GCC_PIPE_MUX,3,0) ||
            !bits(Phy,TB710FU_WIFI_PHY_SW_RESET,1,0) ||
            !bits(Phy,TB710FU_WIFI_PHY_START_CONTROL,3,3)) return StartPhy;
        io.sleep(1);
        const unsigned rc=waitPhy();
        if (!rc) s.steps |= PhyUp;
        return rc;
    }
    unsigned waitPhy() {
        for (unsigned i=0; i<1000; ++i) {
            s.phyStatus=rd(Phy,TB710FU_WIFI_PHY_PCS_STATUS1);
            if (s.phyStatus==~0u) return StartPhy;
            if (!(s.phyStatus & TB710FU_WIFI_PHY_STATUS_BIT)) return None;
            io.delay(10);
        }
        return StartPhy;
    }
    // Called after a PME write even on cancellation or partial shutdown.
    // No DBI/PARF read while local controller votes are down.
    unsigned restartRc() {
        s.substep=1;
        if (!restartClocks()) return StartClocks;
        if (s.phyTouched || !enabled(Tcsr,TB710FU_WIFI_TCSR_CLKREF_OFF,1u)) {
            if (!bits(Tcsr,TB710FU_WIFI_TCSR_CLKREF_OFF,1,1)) return StartRef;
            io.delay(200);
        }
        s.steps|=ClockOn;
        s.substep=2;
        if (!hold()) return Perst;
        if (s.wlanTouched) {
            io.sleep(100); // cancellation may follow WLAN_EN low immediately
            if ((rd(Tlmm,wlan)&0x23cu)!=0x200u || !bits(Tlmm,wlanIo,2,2)) return WlanStart;
            io.sleep(150);
            s.steps|=WlanOn;
        }
        s.substep=3;
        if (!pulse(TB710FU_WIFI_GCC_PCIE0_BCR,s.rcCfg)) return RcBcr;
        s.steps|=RcReset;
        if (s.phyTouched) {
            s.substep=4;
            if (!pulse(TB710FU_WIFI_GCC_PCIE0_PHY_BCR,s.phyCfg)) return PhyBcr;
            s.steps|=PhyReset;
        }
        s.substep=5;
        if (!fullParf()) return ParfSetup;
        s.steps|=ParfUp;
        s.substep=6;
        // RC reset can transiently report PCS busy even on a retained PHY.
        return s.phyTouched ? restartPhy() : waitPhy();
    }
    bool restoreRoute(bool held) {
        if (held) {
            wr(Dbi,msiMask,~0u);
            wr(Parf,s.sidOffset,s.sid);
            if (!bits(Parf,TB710FU_WIFI_PARF_BDF_TO_SID_CFG,1u,0u)) return false;
            wr(Dbi,TB710FU_WIFI_PCI_BUS_NUMBERS,s.bus);
            wr(Dbi,4,s.rootCmd);
            for (unsigned i=0; i<3; ++i) wr(Dbi,msiLo + 4*i,s.imsi[i]);
        }
        if (rd(Parf,s.sidOffset) != s.sid || (rd(Parf,TB710FU_WIFI_PARF_BDF_TO_SID_CFG) & 1u) ||
            rd(Dbi,TB710FU_WIFI_PCI_BUS_NUMBERS) != s.bus ||
            (rd(Dbi,4) & 0xffffu) != s.rootCmd || rd(Dbi,msiMask) != ~0u) return false;
        for (unsigned i=0; i<3; ++i) if (rd(Dbi,msiLo+4*i) != s.imsi[i]) return false;
        for (unsigned n=0; n<2; ++n) {
            unsigned base=n*TB710FU_WIFI_ATU_REGION_STRIDE;
            unsigned *a=s.atu[n];
            if (held) {
                wr(Atu,base+4,0);
                wr(Atu,base,a[0]);
                for (unsigned j=1; j<7; ++j) wr(Atu,base+atuReg(j),a[j]);
                wr(Atu,base+4,s.ctrl2[n]);
                for (unsigned j=0; j<100 && !(rd(Atu,base+4) & (1u<<31)); ++j) io.delay(1);
            }
            if (rd(Atu,base+4)!=s.ctrl2[n] || rd(Atu,base)!=a[0]) return false;
            for (unsigned j=1; j<7; ++j) if (rd(Atu,base+atuReg(j)) != a[j]) return false;
        }
        return true;
    }
    bool train() {
        // Also covers cancellation immediately after PERST assertion.
        s.substep=8;
        if (!(s.steps&WlanOn)) io.sleep(100);
        if (!bits(Tlmm,gpio,2,2)) return false;
        io.delay(1000);
        s.substep=9;
        if (!bits(Parf,TB710FU_WIFI_PARF_LTSSM,256,256)) return false;
        // Debit the mandatory 100 ms configuration quiet period from the
        // same one-second training budget, even on a flapping link.
        unsigned remaining=1000;
        while (remaining) {
            s.substep=10;
            const unsigned debug=rd(Dbi,TB710FU_WIFI_PCI_PORT_DEBUG0);
            if (debug==~0u) return false;
            if (debug!=s.dbg0) ++s.trainChanges;
            s.dbg0=debug;
            if (link()) {
                s.substep=11;
                if (remaining<100) return false;
                io.sleep(100);  // no config requests until the device is ready
                remaining-=100;
                s.trainMs+=100;
                if (link()) { s.quiet=1; return true; }
                if (s.dbg1==~0u) return false;
            } else {
                if (s.dbg1==~0u) return false;
                io.sleep(1);
                --remaining;
                ++s.trainMs;
            }
        }
        return false;
    }
    bool restoreEndpoint() {
        // Vendor/device + original offsets before any endpoint write. Do
        // not carry the previous capability chain across a different EP.
        if (!link() || rd(Cfg,0) != 0x110717cbu ||
            (rd(Cfg,s.pm) & 255u) != 1 || (rd(Cfg,s.pcie) & 255u) != 16 ||
            (rd(Cfg,s.msi) & 255u) != 5) return false;
        const unsigned command=rd(Cfg,4);
        if (command==~0u) return false;
        if (command & 4u) {
            wr(Cfg,4,0);
            return false;
        }
        wr(Cfg,s.pm+4,s.pmcsr & ~0x8003u);
        io.sleep(10);
        if (!link() || (rd(Cfg,s.pm+4) & 0x103u) != (s.pmcsr & 0x100u)) return false;
        s.steps |= D0;
        // D3hot can lose configuration even without PERST. Keep MSI
        // disabled and BME clear through this entire reconstruction.
        wr(Cfg,4,s.command & ~7u);
        wr(Cfg,0x10,s.bar);
        if (s.bar & 4u) wr(Cfg,0x14,0);
        wr(Cfg,s.pcie+8,s.devCtl & 0x7fffu);    // exclude FLR / W1C status
        wr(Cfg,s.pcie+16,s.linkCtl & 0xffdfu); // exclude retrain / W1C status
        wr(Cfg,s.pcie+40,s.devCtl2 & 0xffffu);
        const bool wide = s.msiCtl & (1u<<23);
        wr(Cfg,s.msi,s.msiCtl & ~(1u<<16));
        wr(Cfg,s.msi+4,s.address);
        if (wide) wr(Cfg,s.msi+8,s.upper);
        unsigned dataReg=s.msi + (wide ? 12u : 8u);
        wr(Cfg,dataReg,s.data);
        if (s.msiCtl & (1u<<24)) wr(Cfg,dataReg+4,s.vectorMask);
        wr(Cfg,4,s.command);
        return link() && rd(Cfg,0x10)==s.bar && (!(s.bar&4u)||!rd(Cfg,0x14)) &&
               (rd(Cfg,4)&0xffffu)==s.command && !(rd(Cfg,s.msi)&(1u<<16)) &&
               rd(Cfg,s.msi+4)==s.address && (!wide || rd(Cfg,s.msi+8)==s.upper) &&
               rd(Cfg,dataReg)==s.data &&
               (!(s.msiCtl&(1u<<24)) || rd(Cfg,dataReg+4)==s.vectorMask);
    }
    unsigned leave() {
        if (!s.dirty && s.error!=Domain) return None;
        if (!domains()) return Domain;
        if (!(s.steps & Mask)) {
            if (s.dirty) {
                wr(Dbi,msiMask,0);
                if (rd(Dbi,msiMask)) return MsiFence;
            }
            s.dirty=false;
            return None;
        }
        if (s.pmeSent) {
            // PME may have completed between a timeout and cancellation.
            // Never issue CFG0 on a link in an ambiguous L2 state.
            const unsigned rc=restartRc();
            if (rc) return rc;
        }
        s.substep=7;
        if (!restoreRoute(s.pmeSent)) return Route;
        if (s.pmeSent) {
            if (!train()) return Train;
            s.steps |= Trained;
        } else {
            for (unsigned i=0; i<20 && !link(); ++i) io.sleep(1);
        }
        s.substep=12;
        if (!restoreEndpoint()) return (s.steps & D0) ? Config : WakeD0;
        s.substep=13;
        s.stale=rd(Dbi,msiStatus);
        if (s.stale) wr(Dbi,msiStatus,s.stale);
        if (rd(Dbi,msiStatus)) return Interrupts;
        // Worker verifies the retained SMMU mapping before unmasking.
        s.substep=14;
        return None;
    }
    unsigned unmask() {
        wr(Dbi,msiMask,0);
        if (rd(Dbi,msiMask)) return Interrupts;
        s.steps |= Restored;
        s.substep=0;
        s.dirty=false;
        return None;
    }
};
} // namespace TbWifiBus
#endif
