// SPDX-License-Identifier: BSD-2-Clause-Patent
// PL390. DCVS worker only, with submission and VM access held off. The boot
// mappings and all DRAM-resident page tables remain owned by the driver.
extern "C" NativeAdrenoSmmuContext *tb710fu_a750_cb0(void);

struct SlCx {
    uint32_t cx_off = 0, cx_hw = UINT32_MAX, cx_gdscr = UINT32_MAX;
    uint32_t tcm_ret_after = UINT32_MAX, warm = 0, smmu_restored = 0;
    uint32_t masked = 0, touched = 0, sctlr1 = UINT32_MAX, sctlr0 = UINT32_MAX, stage = 0;
    uint32_t clk_sub = 0, clk_val = 0;
    bool forced = false;
};

namespace SlCxHw {
constexpr unsigned kGmuRcg = 0x9318, kHubRcg = 0x93ec, kHubAon = 0x93e8;
constexpr unsigned kPll = 0x1000;
constexpr uint32_t kOn = 1u << 31;
constexpr unsigned kIrqs[] = { kGlobalSmmuSpi, kGpuSmmuSpi, kGmuSmmuSpi };
enum : unsigned { GmuPark = 1, HubPark = 2, Branches = 4, Pll = 8, Collapse = 16 };

bool irqMask(SlCx &s)
{
    for (unsigned i = 0; i != 3; ++i) {
        if (s.masked & (1u << i)) continue;
        if (armcpu_spi_mask(kIrqs[i], true)) return false;
        s.masked |= 1u << i;
    }
    return true;
}

bool update(uintptr_t base, unsigned reg, uint32_t mask, bool set, uint32_t &raw)
{
    raw = mmioRead32(base, reg);
    if (raw == UINT32_MAX) return false;
    const uint32_t next = set ? (raw | mask) : (raw & ~mask);
    if (next != raw) mmioWrite32(base, reg, next);
    __asm__ volatile("dsb sy" ::: "memory");
    raw = mmioRead32(base, reg);
    return raw != UINT32_MAX && ((raw ^ next) & mask) == 0;
}

// These votes need an unconditional write. Their status lives in other bits.
bool vote(uintptr_t base, unsigned reg, uint32_t mask, bool set, uint32_t &raw)
{
    raw = mmioRead32(base, reg);
    if (raw == UINT32_MAX) return false;
    mmioWrite32(base, reg, set ? (raw | mask) : (raw & ~mask));
    __asm__ volatile("dsb sy" ::: "memory");
    return true;
}

bool ahb(uintptr_t cc, bool enable, uint32_t &raw)
{
    if (!vote(cc, GPB_CC_AHB_CLK, GPB_CBCR_ENABLE, enable, raw)) return false;
    IODelay(10);
    if (!enable) return true;
    // Like stageSmmuClocks(), accept a running 0x911c even if bit 0 reads zero.
    raw = mmioRead32(cc, GPB_CC_AHB_CLK);
    return raw != UINT32_MAX && !(raw & GPB_CBCR_CLK_OFF);
}

enum class Halt { Poll, Delay, Memnoc };
bool branch(uintptr_t base, unsigned reg, bool enable, uint32_t &raw, Halt halt = Halt::Poll)
{
    if (!vote(base, reg, GPB_CBCR_ENABLE, enable, raw)) return false;
    // SM8650 gcc/gpucc: DDRSS skips HALT, AHB uses DELAY and MEMNOC can
    // idle via HWCG. Validate our vote even when CLK_OFF is not meaningful.
    // On disable, another voter can legitimately keep a clock running.
    if (!enable || halt == Halt::Delay) { IODelay(10); return true; }
    for (unsigned i = 0; i < 500; ++i) {
        raw = mmioRead32(base, reg);
        if (raw == UINT32_MAX) return false;
        const bool on = !(raw & GPB_CBCR_CLK_OFF) || ((raw >> 28) & 7u) == 2u;
        if (on || (halt == Halt::Memnoc && (raw & 2u))) return true;
        IODelay(1);
    }
    return false;
}

bool rcg(ClockWindows &cw, unsigned offset, unsigned sel, unsigned div, uint32_t &raw)
{
    const gpb_io io = makeClockIo(cw);
    gpb_result obs{};
    uint32_t cfg = 0;
    unsigned polls = 0;
    const int rc = gpb_rcg_set(&io, &obs, offset, sel, div, &cfg, &polls);
    raw = obs.last_read;
    return !rc && (cfg & GPB_RCG_CFG_CLEAR) == ((sel << 8) | div);
}

bool pllEnable(ClockWindows &cw, SlCx &s)
{
    s.clk_sub = 8;
    auto &mode = s.clk_val;
    const gpb_io io = makeClockIo(cw);
    gpb_result obs{};
    mode = mmioRead32(cw.cc, kPll + GPB_PLL_MODE);
    if (mode == UINT32_MAX) return false;
    const uint32_t op = mmioRead32(cw.cc, kPll + GPB_PLL_OPMODE);
    if (op == UINT32_MAX) { mode = op; return false; }
    if (!gpb_pll_running(mode, op)) {
        if (gpb_pll_configure(&io, &obs, kPll, 0x1bu, 0x1555u)) {
            mode = obs.last_read;
            return false;
        }
        mmioWrite32(cw.cc, kPll + GPB_PLL_OPMODE, GPB_PLL_RUN);
        for (unsigned i = 0; i < 1500; ++i) {
            mode = mmioRead32(cw.cc, kPll + GPB_PLL_MODE);
            if (mode == UINT32_MAX) return false;
            if (mode & GPB_PLL_LOCK_DET) break;
            IODelay(1);
        }
    }
    if (!(mode & GPB_PLL_LOCK_DET)) return false;
    s.clk_sub = 9;
    constexpr uint32_t ready = GPB_PLL_LOCK_DET | GPB_PLL_OUTCTRL;
    return vote(cw.cc, kPll + GPB_PLL_USER_CTL, GPB_PLL_OUT_MASK, true, mode) &&
           update(cw.cc, kPll + GPB_PLL_MODE, GPB_PLL_OUTCTRL, true, mode) &&
           (mode & ready) == ready;
}

bool sample(ClockWindows &cw, SlCx &s)
{
    s.cx_hw = mmioRead32(cw.cc, kCxHwCtrl);
    s.cx_gdscr = mmioRead32(cw.cc, kCxGdscr);
    if (s.cx_hw == UINT32_MAX || s.cx_gdscr == UINT32_MAX) return false;
    s.cx_off = (s.cx_gdscr & 1u) && !((s.cx_hw | s.cx_gdscr) & kOn);
    return true;
}

bool clocksOn(ClockWindows &cw, SlCx &s)
{
    s.clk_sub = s.clk_val = 0;
    if (!s.touched) return true;
    auto &raw = s.clk_val;
    auto fail = [&](uint32_t sub) { s.clk_sub = sub; return false; };
    // Never turn off CFG_AHB or SNOC_DVM_GFX. The former is required to
    // reach GPUCC and the latter was already on before stageCxActivate().
    if (!branch(cw.gcc, GPB_GCC_GPU_CFG_AHB, true, raw, Halt::Delay)) return fail(1);
    if (s.touched & Collapse) {
        // Final sample immediately before restoring power, including the
        // 500 ms awake dwell. An invalid sample cannot veto restoration.
        if (!sample(cw, s)) s.cx_off = 0;
        if (!update(cw.cc, kCxGdscr, 1u, false, raw)) return fail(2);
        bool on = false;
        for (unsigned i = 0; i < 2000; ++i) {
            raw = mmioRead32(cw.cc, kCxHwCtrl);
            if (raw != UINT32_MAX && (raw & kOn)) { on = true; break; }
            IODelay(1);
        }
        if (!on) return fail(3);
    }
    if ((s.touched & HubPark) && !rcg(cw, kHubRcg, 5, 5, raw)) return fail(4);
    if (s.touched & Branches) {
        if (!branch(cw.cc, kHubAon, true, raw)) return fail(5);
        if (!ahb(cw.cc, true, raw)) return fail(6);
        if (!branch(cw.cc, GPB_CC_SMMU_VOTE_CLK, true, raw)) return fail(7);
    }
    if ((s.touched & Pll) && !pllEnable(cw, s)) return false;
    if ((s.touched & GmuPark) && !rcg(cw, kGmuRcg, 3, 3, raw)) return fail(10);
    if (s.touched & Branches) {
        if (!branch(cw.cc, GPB_CC_CXO_CLK, true, raw)) return fail(11);
        if (!branch(cw.gcc, GPB_GCC_DDRSS_GPU_AXI, true, raw, Halt::Delay)) return fail(12);
        if (!branch(cw.gcc, GPB_GCC_GPU_MEMNOC_GFX, true, raw, Halt::Memnoc)) return fail(13);
        if (!branch(cw.cc, GPB_CC_CX_GMU_CLK, true, raw)) return fail(14);
    }
    s.clk_sub = s.clk_val = 0;
    s.touched = 0;
    return true;
}

// Read/clear any latched W1C faults using the board IRQ handler. Preserve
// evidence and fail the transaction even when clearing the latch succeeded.
bool faultsClean(uintptr_t base)
{
    recordSmmuFault(base, 0x48u, UINT32_MAX, &gSmmuGlobalFault, kGlobalSmmuSpi);
    recordSmmuFault(base, kGmuCbSctlr + 0x58u, 0xc00001feu, &gSmmuGmuFault, kGmuSmmuSpi);
    recordSmmuFault(base, kGpuCbSctlr + 0x58u, 0xc00001feu, &gSmmuGpuFault, kGpuSmmuSpi);
    return !__atomic_load_n(&gSmmuGlobalFault, __ATOMIC_ACQUIRE) &&
           !__atomic_load_n(&gSmmuGmuFault, __ATOMIC_ACQUIRE) &&
           !__atomic_load_n(&gSmmuGpuFault, __ATOMIC_ACQUIRE);
}

bool bankIds(uintptr_t base)
{
    return mmioRead32(base, 0x20u) == 0x4c017e18u && mmioRead32(base, 0x24u) == 0x40000016u &&
           mmioRead32(base, 0x28u) == 0x00005511u;
}

bool globalPolicy(uintptr_t base, const SlCx &s, const ArmSmmu4KStreamState &gpu)
{
    const uint32_t saved = gGmuSmmuRoute.scr0;
    const uint32_t live = mmioRead32(base, 0);
    if (saved != gpu.scr0 || (saved & 0x40fu) != 0x406u || live == UINT32_MAX) return false;
    if (live == saved) return true;
    // A complete reset may lose the firmware's fault-on-unmatched policy.
    // Never change the global policy of a live or partially retained SMMU.
    if (s.warm || (s.sctlr0 & 1u) || (s.sctlr1 & 1u) || (live && !(live & 1u))) return false;
    for (unsigned i = 0; i < 24; ++i)
        if (mmioRead32(base, 0x800u + i * 4u) & (1u << 31)) return false;
    if (gSmmuIo.write32(gSmmuIo.cookie, 0u, saved) || gSmmuIo.barrier(gSmmuIo.cookie)) return false;
    return mmioRead32(base, 0u) == saved;
}

bool exactLease(const ArmSmmu4KStreamState &r, unsigned bank)
{
    if (!r.attached || r.poisoned || r.bank != bank || r.id0 != 0x4c017e18u) return false;
    if (bank == kGmuBank) return r.count == 1u && r.streams[0].slot == 5u && r.streams[0].sid == 5u;
    return r.count == 2u && r.streams[0].slot == 0u && r.streams[0].sid == 0u &&
           r.streams[1].slot == 1u && r.streams[1].sid == 1u;
}

bool restoreBank(uintptr_t base, ArmSmmu4KStreamState &lease, const ArmSmmu4KContextConfig &cfg)
{
    // A fresh ArmSmmu4KStreamState is required for re-attach: the original
    // state is single use. Publish at the same address only after readback.
    constexpr uint32_t fault = 2u << 16;
    const unsigned bank = lease.bank;
    const unsigned cb = bank == kGmuBank ? kGmuCbSctlr : kGpuCbSctlr;
    for (unsigned i = 0; i < lease.count; ++i) {
        const unsigned delta = 4u * lease.streams[i].slot;
        const uint32_t smr = mmioRead32(base, 0x800u + delta);
        const uint32_t s2cr = mmioRead32(base, 0xc00u + delta);
        // ID0 fixes this board to legacy SMR.VALID (no EXIDS).
        if (smr & (1u << 31)) {
            if (smr != ((1u << 31) | lease.streams[i].sid) || (s2cr != bank && s2cr != fault))
                return false;
        } else if (s2cr != 0u && s2cr != (1u << 16) && s2cr != fault && s2cr != bank) return false;
        if (s2cr != fault && (gSmmuIo.write32(gSmmuIo.cookie, 0xc00u + delta, fault) ||
            gSmmuIo.barrier(gSmmuIo.cookie) || mmioRead32(base, 0xc00u + delta) != fault))
            return false;
    }
    ArmSmmu4KStreamResult route{};
    if (ArmSmmu4KCheckFaultedStreams(&gSmmuIo, lease.streams, lease.count, bank, &route)) return false;
    ArmSmmu4KProgramResult result{};
    if ((mmioRead32(base, cb) & 1u) &&
        ArmSmmu4KDisableOwnedContext(&gSmmuIo, bank, &cfg, 1000u, &result)) return false;
    auto strict = cfg;
    strict.ttbr0_switched = 0;
    if (ArmSmmu4KProgramDisabledContext(&gSmmuIo, bank, &strict, 1000u, &result) ||
        result.context_offset != cb || !result.enabled || !result.readback_valid) return false;
    mmioWrite32(base, cb + 4u, kStockActlr);
    if (gSmmuIo.barrier(gSmmuIo.cookie) || mmioRead32(base, cb + 4u) != kStockActlr ||
        ArmSmmu4KInvalidateAllOwnedContext(&gSmmuIo, bank, &strict, 1000u, &result)) return false;
    ArmSmmu4KStreamState next{};
    if (ArmSmmu4KAttachStreams(&gSmmuIo, &next, lease.streams, lease.count, bank, &strict, &route) ||
        !next.attached || next.scr0 != lease.scr0 || route.streams_verified != lease.count)
        return false;
    lease = next;
    return true;
}
} // namespace SlCxHw

int slumberCxDown(ClockWindows &cw, SlCx &s)
{
    using namespace SlCxHw;
    s.stage = 1;
    if (!cw.cc || !cw.gcc || !gSmmuMap || !irqMask(s)) return -1;
    const uintptr_t base = gSmmuMap->getVirtualAddress();
    auto *bank0 = tb710fu_a750_cb0();
    ArmSmmu4KStreamResult validated{};
    if (!bank0 || bank0->poisoned() || !bank0->attached() || !bankIds(base) || !faultsClean(base) ||
        !exactLease(gGmuSmmuRoute, kGmuBank) || !exactLease(*bank0->streamsHandle(), 0) ||
        ArmSmmu4KObserveStreams(&gSmmuIo, &gGmuSmmuRoute, &gGmuSmmuCfg, &validated) ||
        ArmSmmu4KObserveStreams(&gSmmuIo, bank0->streamsHandle(), bank0->configHandle(), &validated))
        return -1;
    s.stage = 2;
    uint32_t raw = 0;
    s.touched |= GmuPark;
    if (!rcg(cw, kGmuRcg, 0, 1, raw)) return -2;
    s.touched |= HubPark;
    if (!rcg(cw, kHubRcg, 0, 1, raw)) return -2;
    s.stage = 3;
    s.touched |= Branches;
    if (!branch(cw.cc, GPB_CC_CX_GMU_CLK, false, raw) || !branch(cw.cc, GPB_CC_CXO_CLK, false, raw) ||
        !branch(cw.cc, GPB_CC_SMMU_VOTE_CLK, false, raw) || !ahb(cw.cc, false, raw) ||
        !branch(cw.cc, kHubAon, false, raw) || !branch(cw.gcc, GPB_GCC_GPU_MEMNOC_GFX, false, raw) ||
        !branch(cw.gcc, GPB_GCC_DDRSS_GPU_AXI, false, raw)) return -3;
    s.stage = 4;
    s.touched |= Pll;
    if (!update(cw.cc, kPll + GPB_PLL_MODE, GPB_PLL_OUTCTRL, false, raw) ||
        !vote(cw.cc, kPll + GPB_PLL_USER_CTL, GPB_PLL_OUT_MASK, false, raw)) return -4;
    mmioWrite32(cw.cc, kPll + GPB_PLL_OPMODE, 0);
    if (mmioRead32(cw.cc, kPll + GPB_PLL_OPMODE) ||
        !update(cw.cc, kPll + GPB_PLL_MODE, GPB_PLL_RESET_N, false, raw)) return -4;
    s.stage = 5;
    s.touched |= Collapse;
    if (!update(cw.cc, kCxGdscr, 1u, true, raw)) return -5;
    for (unsigned i = 0; i < 2000; ++i) {
        if (!sample(cw, s)) return -5;
        if (s.cx_off) break;
        IODelay(1);
    }
    // An independently held CX is not a hardware access failure. Complete
    // the unwind normally; A3 still requires evidence that CX went off.
    return 0;
}

int slumberCxUp(ClockWindows &cw, SlCx &s, bool a3, bool forceCold=false)
{
    using namespace SlCxHw;
    s.stage = 6;
    if (a3 && !clocksOn(cw, s)) return -6;
    // No GMU/SMMU access until the CX domain and every clock are live.
    s.stage = 7;
    auto &io = gGmuDevice.io;
    static_assert(REG_CX_MISC_TCM_RET_CNTL * 4u == 0xe4u, "TCM retention byte offset");
    if (io.read32(io.cookie, ShengGmuCxMisc, REG_CX_MISC_TCM_RET_CNTL * 4u, &s.tcm_ret_after) ||
        s.tcm_ret_after > 1u || !gSmmuMap) return -7;
    uint32_t reset = UINT32_MAX;
    if (hfiCoreRead32(REG_GMU_CM3_SYSRESET, reset) || reset > 1u) return -7;
    if (!reset && (s.tcm_ret_after || hfiCoreWrite32(REG_GMU_CM3_SYSRESET, 1u) ||
                   hfiCoreRead32(REG_GMU_CM3_SYSRESET, reset) || reset != 1u)) return -7;
    const uintptr_t base = gSmmuMap->getVirtualAddress();
    auto *bank0 = tb710fu_a750_cb0();
    auto *ctx = NativeAdrenoGpuContextObject();
    if (!ctx || !ctx->vm() || !bank0 || bank0->poisoned() || !bank0->attached() ||
        !bankIds(base) || !faultsClean(base) || !exactLease(gGmuSmmuRoute, kGmuBank) ||
        !exactLease(*bank0->streamsHandle(), 0)) return -7;
    s.sctlr1 = mmioRead32(base, kGmuCbSctlr);
    s.sctlr0 = mmioRead32(base, kGpuCbSctlr);
    const uint32_t act1 = mmioRead32(base, kGmuCbSctlr + 4u);
    const uint32_t act0 = mmioRead32(base, kGpuCbSctlr + 4u);
    if (s.sctlr1 == UINT32_MAX || s.sctlr0 == UINT32_MAX ||
        act1 == UINT32_MAX || act0 == UINT32_MAX) return -7;
    s.warm = s.tcm_ret_after && (s.sctlr1 & s.sctlr0 & 1u) &&
             act1 == kStockActlr && act0 == kStockActlr;
    // Only override an intact retained state. Keep the actual TCM readback.
    s.forced = forceCold && a3 && s.cx_off && s.warm;
    if (s.forced) s.warm = 0;
    if (!s.warm) {
        s.stage = 8;
        if (!irqMask(s) || !globalPolicy(base, s, *bank0->streamsHandle()) ||
            !restoreBank(base, gGmuSmmuRoute, gGmuSmmuCfg)) return -8;
        s.stage = 9;
        if (!restoreBank(base, *bank0->streamsHandle(), *bank0->configHandle())) return -9;
    }
    s.stage = 10;
    ArmSmmu4KStreamResult route{};
    uint64_t ttbr = 0;
    if (ArmSmmu4KObserveStreams(&gSmmuIo, &gGmuSmmuRoute, &gGmuSmmuCfg, &route) ||
        ArmSmmu4KObserveStreams(&gSmmuIo, bank0->streamsHandle(), bank0->configHandle(), &route) ||
        ctx->enableSwitching() || !ctx->vm()->ttbr0() || ctx->writeTtbr0(ctx->vm()->ttbr0()) ||
        ctx->readTtbr0(&ttbr) || ttbr != ctx->vm()->ttbr0() || !faultsClean(base)) return -10;
    s.smmu_restored = !s.warm;
    return 0;
}

// Call after the CP ring reset. A stale table_vm_ would skip the CPU TTBR0
// update on the first submission from the previously active process.
int slumberCxBindTable()
{
    auto *ctx = NativeAdrenoGpuContextObject();
    if (!ctx || !gSubmit.tableMode() || gSubmit.defaultVm() != ctx->vm()) return -11;
    return gSubmit.setTableSwitching(gSubmit.tableMode(), [](void *cookie, uint64_t table) -> IOReturn {
        return static_cast<NativeAdrenoGpuContext *>(cookie)->writeTtbr0(table);
    }, ctx) ? -11 : 0;
}

int slumberCxFinish(SlCx &s)
{
    using namespace SlCxHw;
    s.stage = 12;
    if (s.touched || !gSmmuMap || !faultsClean(gSmmuMap->getVirtualAddress())) return -12;
    for (unsigned n = 3; n; --n) {
        if (!(s.masked & (1u << (n - 1)))) continue;
        if (armcpu_spi_mask(kIrqs[n - 1], false)) return -12;
        s.masked &= ~(1u << (n - 1));
    }
    s.stage = 0;
    return 0;
}
