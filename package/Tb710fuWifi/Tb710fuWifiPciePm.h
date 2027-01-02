/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Optional TB710FU PCIe0 state transitions.  Only the WLAN worker may run
 * these, after the PL385 MHI stop, MSI disable, BME clear and pending drain.
 * No BAR access while parked. Keep PERST under this driver's ownership,
 * keep BT_EN, WLAN_EN, regulators, root AXI/CFG clocks and RET_ON untouched.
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
    Restored = 2048u, Detect = 4096u
};
enum Error : unsigned {
    None, Canceled, Domain, Identity, Capability, Endpoint, Root, Pins,
    Clocks, MsiFence, PowerState, TurnOff, Perst, StopPipe, StopPhy, StopRef,
    StartRef, StartPhy, Route, Train, WakeD0, Config, Interrupts, Ownership
};
constexpr unsigned perst = TB710FU_WIFI_GPIO_PERST * TB710FU_WIFI_TLMM_STRIDE;
constexpr unsigned gpio = perst + TB710FU_WIFI_TLMM_IO_OFFSET;
constexpr unsigned pipe = 1u << 4;
constexpr unsigned msiLo = 0x820, msiHi = 0x824, msiEn = 0x828, msiMask = 0x82c, msiStatus = 0x830;
constexpr unsigned elbi = unsigned(TB710FU_WIFI_PCIE_ELBI_BASE - TB710FU_WIFI_PCIE_DBI_BASE) + 4;
static_assert(elbi + 4 <= TB710FU_WIFI_PCIE_DBI_BYTES, "ELBI_SYS_CTRL must be mapped");

struct Image {
    unsigned steps, error, undo, pmcsr, slept, ltssm, phyStatus, stale, request;
    unsigned pm, pcie, msi, command, bar, devCtl, linkCtl, devCtl2, msiCtl;
    unsigned address, upper, data, vectorMask;
    unsigned atu[2][7], ctrl2[2], sidOffset, sid, sidCtl, bus, rootCmd, imsi[3];
    bool dirty, pmeSent, phyTouched;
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
        unsigned v = rd(Dbi,TB710FU_WIFI_PCI_PORT_DEBUG1);
        return (v & ((1u<<29)|16u)) == 16u;
    }
    bool domains() {
        for (unsigned i = 0; i != 101; ++i) {
            unsigned a = rd(Gcc,TB710FU_WIFI_GCC_PCIE0_GDSC + 4);
            unsigned b = rd(Gcc,TB710FU_WIFI_GCC_PCIE0_PHY_GDSC + 4);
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
        if (level >= 2 && ((rd(Tlmm,perst) & 0x23cu) != 0x200u ||
            !(rd(Tlmm,gpio) & 2u) || !(rd(Parf,TB710FU_WIFI_PARF_LTSSM) & 256u))) return Pins;
        if (level == 3 && (!(rd(Gcc,TB710FU_WIFI_GCC_VOTE8) & pipe) ||
            !(rd(Tcsr,TB710FU_WIFI_TCSR_CLKREF_OFF) & 1u) ||
            (rd(Gcc,TB710FU_WIFI_GCC_PIPE_MUX) & 3u) ||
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
        s.steps |= Pme;
        for (unsigned count=0; count<=1000; ++count) {
            unsigned l=rd(Parf,TB710FU_WIFI_PARF_LTSSM);
            if (l == ~0u) return TurnOff;
            s.ltssm=l & 63u;
            if (s.ltssm == 0x15u) { s.steps |= L2; break; }
            if (!valid()) return Canceled;
            io.delay(10);
        }
        // A link that has already progressed into Detect can miss L2 in a
        // sample. Report separately. Never accept polling or a live link.
        if (!(s.steps & L2)) {
            if ((s.ltssm != 0 && s.ltssm != 1 && s.ltssm != 5 && s.ltssm != 6) ||
                link() || rd(Dbi,TB710FU_WIFI_PCI_PORT_DEBUG1) == ~0u) return TurnOff;
            s.steps |= Detect;
        }
        io.delay(1);
        if (!valid()) return Canceled;
        if (!hold()) return Perst;
        s.steps |= Reset;
        if (level == 2) return None;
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
        return valid() ? None : Canceled;
    }
    bool hold() {
        return bits(Tlmm,gpio,2u,0u) &&
               bits(Parf,TB710FU_WIFI_PARF_LTSSM,256u,0u);
    }
    template<unsigned N>
    void table(const Tb710fuWifiPhyInit (&a)[N], unsigned delta=0) {
        for (unsigned i=0; i<N; ++i) {
            wr(Phy,a[i].offset,a[i].value);
            if (delta) wr(Phy,a[i].offset+delta,a[i].value);
        }
    }
    unsigned restartPhy() {
        if (!bits(Tcsr,TB710FU_WIFI_TCSR_CLKREF_OFF,1,1)) return StartRef;
        io.delay(200);
        if (!bits(Gcc,TB710FU_WIFI_GCC_PIPE_MUX,3,2) ||
            !bits(Gcc,TB710FU_WIFI_GCC_VOTE8,pipe,pipe) ||
            !bits(Phy,TB710FU_WIFI_PHY_SW_RESET,1,1) ||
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
        for (unsigned i=0; i<1000; ++i) {
            s.phyStatus=rd(Phy,TB710FU_WIFI_PHY_PCS_STATUS1);
            if (!(s.phyStatus & TB710FU_WIFI_PHY_STATUS_BIT)) {
                s.steps |= PhyUp;
                return None;
            }
            io.delay(10);
        }
        return StartPhy;
    }
    // RC domains retain their state. Restore the two owned iATUs and our
    // own SID route if lost. Never clear the rest of the requester table.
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
        io.sleep(100);
        if (!bits(Tlmm,gpio,2,2)) return false;
        io.delay(1000);
        if (!bits(Parf,TB710FU_WIFI_PARF_LTSSM,256,256)) return false;
        // Debit the mandatory 100 ms configuration quiet period from the
        // same one-second training budget, even on a flapping link.
        unsigned remaining=1000;
        while (remaining) {
            if (link()) {
                if (remaining<100) return false;
                io.sleep(100);  // no config requests until the device is ready
                remaining-=100;
                if (link()) return true;
            } else {
                io.sleep(1);
                --remaining;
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
        if (rd(Cfg,4) & 4u) {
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
            if (!hold()) return Perst;
            if (s.phyTouched) {
                unsigned rc=restartPhy();
                if (rc) return rc;
            }
        }
        if (!restoreRoute(s.pmeSent)) return Route;
        if (s.pmeSent) {
            if (!train()) return Train;
            s.steps |= Trained;
        } else {
            for (unsigned i=0; i<20 && !link(); ++i) io.sleep(1);
        }
        if (!restoreEndpoint()) return (s.steps & D0) ? Config : WakeD0;
        s.stale=rd(Dbi,msiStatus);
        if (s.stale) wr(Dbi,msiStatus,s.stale);
        if (rd(Dbi,msiStatus)) return Interrupts;
        wr(Dbi,msiMask,0);
        if (rd(Dbi,msiMask)) return Interrupts;
        s.steps |= Restored;
        s.dirty=false;
        return None;
    }
};
} // namespace TbWifiBus
#endif
