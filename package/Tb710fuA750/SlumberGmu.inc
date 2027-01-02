// SPDX-License-Identifier: BSD-2-Clause-Patent
// A750/Gen7.9, worker only. All register constants below are words except
// kGxCfgGdsc, which is a GPUCC byte offset. Never use from an IRQ callback.
struct SlGmu {
    unsigned step, hdr, err, hfi, ackMask, phase, tcs, busy, busy2;
    uint32_t gx_cfg, sptprac, rpmh_st, rscc_st0, wake_ack, wake_busy;
    uint32_t intr_mask, ao_mask, start_hdr, start_err, hfi_before;
    uint32_t ack1, ack2, ack0;
    bool committed, poison;
};

// The exact Gen7.9 perf payload used at initial boot is replayed from the
// post-bin, post-truncation table. No command-db read or allocation on wake.
static AdrenoHfiStatus slHfiStartup(const AdrenoHfiStartupConfig &cfg,
                                    uint32_t &hdr, uint32_t &err,
                                    unsigned &acks, unsigned timeoutMs)
{
    uint32_t payload[160] = {};
    size_t n = 0;
    acks = 0;
    if (cfg.gpu_count > sizeof(cfg.gpu) / sizeof(cfg.gpu[0]) ||
        cfg.gmu_count > sizeof(cfg.gmu) / sizeof(cfg.gmu[0]) ||
        6u + 3u * cfg.gpu_count + 2u * cfg.gmu_count > 160u)
        return AdrenoHfiInvalid;
    payload[n++] = 0u;
    payload[n++] = 1u;
    payload[n++] = cfg.gpu_count;
    payload[n++] = 3u;
    for (unsigned i = 0; i < cfg.gpu_count; ++i) {
        payload[n++] = cfg.gpu[i].vote;
        payload[n++] = UINT32_MAX;
        payload[n++] = static_cast<uint32_t>(cfg.gpu[i].hz / 1000u);
    }
    payload[n++] = cfg.gmu_count;
    payload[n++] = 2u;
    for (unsigned i = 0; i < cfg.gmu_count; ++i) {
        payload[n++] = cfg.gmu[i].vote;
        payload[n++] = static_cast<uint32_t>(cfg.gmu[i].hz / 1000u);
    }
    AdrenoHfiStatus st = hfiExchange(15u, payload, n, hdr, err, nullptr, timeoutMs);
    if (st != AdrenoHfiSuccess || err) return st != AdrenoHfiSuccess ? st : AdrenoHfiWaitError;
    acks |= 1u << 1;
    const AdrenoHfiStartupStage stages[] = {
        AdrenoHfiStageBandwidth, AdrenoHfiStageAcdEnable, AdrenoHfiStageAcdTable,
        AdrenoHfiStageCoreStart, AdrenoHfiStageStart
    };
    for (const auto stage : stages) {
        if ((stage == AdrenoHfiStageAcdEnable || stage == AdrenoHfiStageAcdTable) &&
            !cfg.acd_enable_mask) continue;
        uint32_t msg = 0;
        if (AdrenoHfiStartupEncode(&cfg, stage, &msg, payload, 160, &n) != AdrenoHfiStartupSuccess)
            return AdrenoHfiInvalid;
        st = hfiExchange(msg, payload, n, hdr, err, nullptr, timeoutMs);
        if (st != AdrenoHfiSuccess || err) return st != AdrenoHfiSuccess ? st : AdrenoHfiWaitError;
        acks |= 1u << static_cast<unsigned>(stage);
    }
    return hfiHealthy() ? AdrenoHfiSuccess : AdrenoHfiWaitError;
}

namespace SlGmuReg {
constexpr uint32_t counter = 0x1f840u, spt = 0x1f8d0u, rpmh = 0x1f8ecu;
constexpr uint32_t intrMask = 0x1f993u, aoMask = 0x23b06u, aoClear = 0x23b04u;
constexpr uint32_t req = 0x23b07u, ack = 0x23b08u, busy = 0x23b0cu, busy2 = 0x23b0du;
constexpr uint32_t oobSet = 1u << 30, oobClear = 1u << 31, oobAck = 1u << 31;
constexpr uint32_t tcs0 = 0x0346u + 4u;  // A740/A750 seqmem_off, in words
static_assert(tcs0 == 0x034au && (tcs0 + 9u * 0xa8u) * 4u < 0x10000u, "A750 TCS0..9");
}

// Single-writer proof that a complete SET -> fresh ACK -> CLEAR occurred
// since the previous PREPARE_SLUMBER. Neither a boot-time hold nor an A1
// receipt from a different transaction is taken as proof.
static bool gSlOobHeld, gSlOobReleased;

static int slOobClear()
{
    gSlOobReleased = false;
    if (hfiCoreWrite32(REG_GMU_HOST2GMU_INTR_SET, SlGmuReg::oobClear) || !hfiHealthy())
        return -101;
    gSlOobReleased = gSlOobHeld;
    gSlOobHeld = false;
    return 0;
}

static int slOobSet(uintptr_t cc)
{
    gSlOobHeld = gSlOobReleased = false;
    uint32_t intr = 0;
    if (!cc || !hfiHealthy(intr)) return -102;
    if ((intr & SlGmuReg::oobAck) &&
        (hfiCoreWrite32(REG_GMU_GMU2HOST_INTR_CLR, SlGmuReg::oobAck) ||
         !hfiHealthy(intr) || (intr & SlGmuReg::oobAck))) return -103;
    if (hfiCoreWrite32(REG_GMU_HOST2GMU_INTR_SET, SlGmuReg::oobSet)) return -104;
    uint64_t deadline = 0;
    clock_interval_to_deadline(20, NSEC_PER_MSEC, &deadline);
    for (unsigned i = 0; i < 200 && mach_absolute_time() < deadline; ++i) {
        uint32_t spt = 0, fence = 0;
        if (!hfiHealthy(intr) || hfiCoreRead32(SlGmuReg::spt, spt)) return -105;
        const uint32_t gx = mmioRead32(cc, kGxCfgGdsc);
        if (gx == UINT32_MAX || spt == UINT32_MAX) return -106;
        if ((intr & SlGmuReg::oobAck) && (gx & (1u << 16)) && !(spt & 3u) &&
            !hfiCoreRead32(REG_GMU_AO_AHB_FENCE_CTRL, fence) && !fence) {
            if (hfiCoreWrite32(REG_GMU_GMU2HOST_INTR_CLR, SlGmuReg::oobAck) ||
                !hfiHealthy(intr) || (intr & SlGmuReg::oobAck)) return -107;
            gSlOobHeld = true;
            return 0;
        }
        IODelay(100);
    }
    return -108;
}

static int slWindowRead(unsigned window, uint32_t reg, uint32_t &value)
{
    const auto &io = gGmuDevice.io;
    const int rc = window == ShengGmuCore ? hfiCoreRead32(reg, value) :
        io.read32(io.cookie, window, static_cast<size_t>(reg) * 4u, &value);
    return rc || value == UINT32_MAX;
}

static bool slWaitReg(unsigned window, uint32_t reg, uint32_t mask, uint32_t goal,
                      unsigned ms, uint32_t &sample)
{
    uint64_t deadline = 0;
    clock_interval_to_deadline(ms, NSEC_PER_MSEC, &deadline);
    for (unsigned n = 0; n < ms * 10u && mach_absolute_time() < deadline; ++n) {
        if (slWindowRead(window, reg, sample)) return false;
        if ((sample & mask) == goal) return true;
        IODelay(100);
    }
    return false;
}

static bool slGbif(uint32_t halt, uint32_t &ack)
{
    const auto &io = gGmuDevice.io;
    if (io.write32(io.cookie, ShengGmuGpu, REG_GBIF_HALT * 4u, halt) ||
        io.barrier(io.cookie)) return false;
    if (halt) return slWaitReg(ShengGmuGpu, REG_GBIF_HALT_ACK, halt, halt, 10u, ack);
    // Release is confirmed by HALT readback. ACK may retain the last request.
    uint32_t v = UINT32_MAX;
    const bool released = !slWindowRead(ShengGmuGpu, REG_GBIF_HALT, v) && !v;
    (void)slWindowRead(ShengGmuGpu, REG_GBIF_HALT_ACK, ack);
    return released;
}

static int slGmuDown(uintptr_t cc, SlGmu &r)
{
    using namespace SlGmuReg;
    r = {};
    r.ack1 = r.ack2 = r.ack0 = UINT32_MAX;
    r.step = 2;
    if (!cc || !gSlOobReleased || gSlOobHeld || gGmuDevice.restart_armed ||
        gGmuDevice.hfi.pending_header || gGmuDevice.hfi.poisoned || gGmuDevice.poisoned ||
        !hfiHealthy()) return -201;
    gSlOobReleased = false;
    uint32_t v = 0;
    for (; r.tcs < 10; ++r.tcs)
        if (!slWaitReg(ShengGmuRscc, tcs0 + r.tcs * 0xa8u, 1u, 1u, 10u, v)) return -202;

    r.step = 3;
    if (slWindowRead(ShengGmuGpu, REG_GBIF_HALT, v) || v) return -301;
    const bool halted = slGbif(1u, r.ack1) && slGbif(2u, r.ack2);
    // Even a timed-out request may have reached GBIF. Always release it.
    if (!slGbif(0u, r.ack0)) { r.poison = true; return -302; }
    if (!halted) return -303;

    r.step = 4;
    if (hfiCoreRead32(intrMask, r.intr_mask) || hfiCoreRead32(aoMask, r.ao_mask) ||
        !hfiHealthy()) return -401;
    if (hfiCoreWrite32(counter, 0)) { r.poison = true; return -402; }
    r.committed = true;
    const uint32_t slumber[2] = {0, 0};
    r.hfi = hfiExchange(33u, slumber, 2u, r.hdr, r.err, nullptr, 100u);
    // Neither failure nor timeout may skip ALLOW or the GEMNoC workaround.
    const int allow = hfiCoreWrite32(REG_GMU_AO_AHB_FENCE_CTRL, 0);
    const int fal = hfiCoreWrite32(REG_GPU_GMU_CX_GMU_CX_FALNEXT_INTF, 1u);
    if (r.hfi != AdrenoHfiSuccess || r.err || allow || fal ||
        hfiCoreRead32(REG_GMU_AO_AHB_FENCE_CTRL, v) || v) return -403;

    r.step = 5;
    if (!slWaitReg(ShengGmuCore, busy, 1u << 30, 0, 100u, r.busy)) {
        (void)hfiCoreRead32(busy2, r.busy2);
        (void)hfiCoreRead32(rpmh, r.rpmh_st);
        return -501;
    }
    r.step = 6;
    // Check unacknowledged commands and fatal sources before clearing them.
    if (gGmuDevice.hfi.pending_header || gGmuDevice.hfi.poisoned ||
        hfiCoreRead32(REG_GMU_AO_HOST_INTERRUPT_STATUS, v) || (v & SHENG_GMU_AO_FATAL_MASK) ||
        hfiCoreRead32(REG_GMU_GMU2HOST_INTR_INFO, v) || (v & SHENG_GMU_CM3_FATAL_MASK))
        return -601;
    if (hfiCoreWrite32(intrMask, UINT32_MAX) || hfiCoreWrite32(aoMask, UINT32_MAX) ||
        hfiCoreWrite32(REG_GMU_GMU2HOST_INTR_CLR, UINT32_MAX) ||
        hfiCoreWrite32(aoClear, UINT32_MAX)) return -602;

    r.step = 7;
    if (hfiCoreWrite32(REG_GMU_CM3_SYSRESET, 1u) ||
        ShengGmuPrepareWarmResume(&gGmuDevice, &gSavedGmuCfg) != ShengGmuSuccess) return -701;
    const bool asleep = !hfiCoreWrite32(req, 1u) &&
        slWaitReg(ShengGmuRscc, REG_GPU_RSCC_RSC_STATUS0_DRV0, 1u << 16, 1u << 16, 10u, r.rscc_st0);
    const int clear = hfiCoreWrite32(req, 0);
    if (clear || !asleep) {
        // Preserve the RSCC failure even if a diagnostic read also fails.
        r.gx_cfg = mmioRead32(cc, kGxCfgGdsc);
        if (slWindowRead(ShengGmuCore, spt, r.sptprac)) r.sptprac = UINT32_MAX;
        if (slWindowRead(ShengGmuCore, rpmh, r.rpmh_st)) r.rpmh_st = UINT32_MAX;
        return clear ? -703 : -702;
    }
    r.step = 8;
    r.gx_cfg = mmioRead32(cc, kGxCfgGdsc);
    if (r.gx_cfg == UINT32_MAX || slWindowRead(ShengGmuCore, spt, r.sptprac) ||
        slWindowRead(ShengGmuCore, rpmh, r.rpmh_st)) return -801;
    return 0;
}

static int slGmuUp(uintptr_t cc, bool cold, SlGmu &r)
{
    using namespace SlGmuReg;
    r.step = 11;
    if (!cc || !r.committed || !gGmuDevice.restart_armed ||
        hfiCoreWrite32(REG_GPU_GMU_CX_GMU_CX_FALNEXT_INTF, 1u) ||
        hfiCoreWrite32(REG_GPU_GMU_CX_GMU_CX_FAL_INTF, 1u)) return -1101;
    uint32_t ret = 0;
    if (slWindowRead(ShengGmuCxMisc, REG_CX_MISC_TCM_RET_CNTL, ret) ||
        ret > 1u || (!ret && !cold)) return -1102;
    r.step = 12;
    const bool awake = !hfiCoreWrite32(req, 2u) &&
        slWaitReg(ShengGmuCore, ack, 2u, 2u, 10u, r.wake_ack) &&
        slWaitReg(ShengGmuRscc, REG_RSCC_SEQ_BUSY_DRV0, UINT32_MAX, 0, 10u, r.wake_busy);
    if (hfiCoreWrite32(req, 0) || !awake) return -1201;
    if (hfiCoreWrite32(intrMask, r.intr_mask) || hfiCoreWrite32(aoMask, r.ao_mask))
        return -1202;

    r.step = 13;
    ShengGmuConfig cfg = gSavedGmuCfg;
    cfg.poll_budget = 150u; // 15 ms per readiness edge inside the recovery budget.
    ShengGmuResult result{};
    const auto rc = ShengGmuRestartHfi(&gGmuDevice, &cfg, cold, &result);
    r.phase = result.phase;
    r.hfi_before = result.hfi_status_before;
    if (rc != ShengGmuSuccess) return -1300 - static_cast<int>(rc);
    // Do not demand a low edge on a retained HFI ready register. Drop
    // any old notification before sending the first fresh command. Each
    // reply must match its pending command on the new queue.
    uint32_t ver = 0, intr = 0;
    if (gGmuDevice.hfi.pending_header || gGmuDevice.hfi.poisoned || !hfiHealthy(intr) ||
        ((intr & 1u) && (hfiCoreWrite32(REG_GMU_GMU2HOST_INTR_CLR, 1u) ||
                         !hfiHealthy(intr) || (intr & 1u))) ||
        hfiCoreRead32(REG_GMU_CM3_DTCM_START + 0xffcu, ver) ||
        ver != 0x20060001u) return -1311;
    if (slHfiStartup(gSavedHfiCfg, r.start_hdr, r.start_err, r.ackMask, 50u) != AdrenoHfiSuccess ||
        gGmuDevice.hfi.pending_header || gGmuDevice.hfi.poisoned)
        return -1312;

    r.step = 14;
    if (!sendDcvsVote(1u, nullptr, 50u)) return -1401;
    return slOobSet(cc); // Caller holds this through CP/ZAP and the internal fence.
}
