// SPDX-License-Identifier: BSD-2-Clause-Patent
// Included by CdcXnu.c. PL389 C is an opt-in, detached, USB2-only transaction.
// Linux references: phy-snps-eusb2.c (exit/init), phy-qcom-eusb2-repeater.c,
// gcc-sm8650.c, clk-branch.c. No GDSC, NOC vote, regulator, QMP or USB3
// wrapper reference changes. Only the always-on cable path may report events.
#ifndef TB710FU_CDC_PHY_PARK_H
#define TB710FU_CDC_PHY_PARK_H

extern int tb710fu_otg_usb2_idle(void) __attribute__((weak_import));

int tb710fu_cdc_phy_park(uint32_t seq);
int tb710fu_cdc_phy_ready(uint32_t seq);
int tb710fu_cdc_phy_restore(uint32_t seq);
int tb710fu_cdc_phy_status(char *dst, unsigned n);
int tb710fu_cdc_phy_busy(void);
int tb710fu_cdc_phy_restarted(uint32_t seq);

// Pending bits are set BEFORE a write. Failure to read back is not evidence
// that the write never landed (notably on SPMI).
enum {
    C_VBUS = 1u, C_REF = 2u, C_REP = 4u,
    C_UTMI = 8u, C_SLEEP = 16u, C_MASTER = 32u, C_ALL = 63u,
    C_DOMAIN = 64u, C_ROUTE = 128u, C_DWC = 256u,
    C_PHY = 512u, C_EDGE = 1024u, C_OWNER = 2048u
};
#define CDC_USB2_SESSION_MASK ((1u << 20) | (1u << 28))
static const uint8_t cdc_rep_offsets[] = {
    TB710FU_CDC_REPEATER_TUNE_CURRENT, TB710FU_CDC_REPEATER_TUNE_SQUELCH,
    TB710FU_CDC_REPEATER_TUNE_PREEMPHASIS, 0xe8, 0xed
};
struct cdc_phy_tx {
    uint32_t seq, cable, touched, down, up, failed, undo, parked, restored;
    uint32_t session, dsts, power[2], ref[2];
    uint8_t enable, tune[sizeof(cdc_rep_offsets)];
    struct tb710fu_cdc_identity_route route;
};
static struct cdc_phy_tx gPhyTx;
static IOLock *gPhyLock;
static uint32_t gPhyCommitted, gPhyFault;

static IOLock *cdc_phy_lock(void)
{
    IOLock *lock = __atomic_load_n(&gPhyLock, __ATOMIC_ACQUIRE);
    if (!lock) {
        IOLock *fresh = IOLockAlloc();
        if (!fresh) return NULL;
        if (__atomic_compare_exchange_n(&gPhyLock, &lock, fresh, 0,
                                        __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
            lock = fresh;
        else IOLockFree(fresh);
    }
    IOLockLock(lock);
    return lock;
}

// Do not sample a child when a prerequisite clock is not available.
static int cdc_phy_wrapper(struct cdc_phy_tx *t, unsigned wake)
{
    for (unsigned i = 0; i < 100; ++i) {
        uint32_t power = t->power[wake] = cdc_read(gCdc.gcc, CDC_GCC_GDSCR_STATUS);
        if (power != UINT32_MAX && (power & (1u << 16)) &&
            !(cdc_read(gCdc.gcc, CDC_GCC_BCR) & 1u)) {
            uint32_t xo = cdc_read(gCdc.reference, TB710FU_USB_WRAPPER_XO);
            if (xo != UINT32_MAX && (xo & 1u)) return 1;
        }
        cdc_delay(NULL, 10);
    }
    return 0;
}

static int cdc_phy_branches(void)
{
    uint32_t cfg = cdc_read(gCdc.gcc, CDC_GCC_CFG_NOC);
    uint32_t agg = cdc_read(gCdc.gcc, CDC_GCC_AGGRE_NOC);
    return cfg != UINT32_MAX && agg != UINT32_MAX &&
        tb710fu_cdc_branch_active(cfg, 1) && tb710fu_cdc_branch_active(agg, 1) &&
        tb710fu_cdc_branch_active(cdc_read(gCdc.gcc, CDC_GCC_MASTER), 0) &&
        tb710fu_cdc_branch_active(cdc_read(gCdc.gcc, CDC_GCC_SLEEP), 0) &&
        tb710fu_cdc_branch_active(cdc_read(gCdc.gcc, CDC_GCC_MOCK_UTMI), 0);
}

static int cdc_phy_branch(uint32_t off, unsigned on)
{
    uint32_t v = cdc_read(gCdc.gcc, off);
    if (v == UINT32_MAX) return 0;
    cdc_write(gCdc.gcc, off, (v & ~1u) | on);
    for (unsigned i = 0; i < 100; ++i) {
        v = cdc_read(gCdc.gcc, off);
        if (v != UINT32_MAX && (v & 0x80000001u) == (on ? 1u : 0x80000000u))
            return 1;
        cdc_delay(NULL, 10u);
    }
    return 0;
}

static int cdc_phy_reference(struct cdc_phy_tx *t, unsigned on)
{
    uint32_t v = cdc_read(gCdc.reference, TB710FU_USB_PHY_XO);
    if (v == UINT32_MAX) return 0;
    cdc_write(gCdc.reference, TB710FU_USB_PHY_XO, (v & ~1u) | on);
    cdc_delay(NULL, 10);
    v = t->ref[on] = cdc_read(gCdc.reference, TB710FU_USB_PHY_XO);
    return v != UINT32_MAX && (v & 1u) == on;
}

static int cdc_phy_session(uint32_t saved)
{
    uint32_t v = cdc_read(gCdc.qscratch, 0x10);
    if (v == UINT32_MAX) return 0;
    cdc_write(gCdc.qscratch, 0x10, (v & ~CDC_USB2_SESSION_MASK) | (saved & CDC_USB2_SESSION_MASK));
    v = cdc_read(gCdc.qscratch, 0x10);
    return v != UINT32_MAX && !((v ^ saved) & CDC_USB2_SESSION_MASK);
}

static int cdc_phy_rep_read(uint8_t offset, uint8_t *value)
{
    return cdc_spmi_read(gRepeaterObservers, gReport.spmi_apid, offset, value);
}

static int cdc_phy_rep_write(uint8_t offset, uint8_t value)
{
    uint8_t actual = 0;
    return cdc_spmi_write(gRepeaterChannels, gReport.spmi_apid, offset, value) &&
           cdc_phy_rep_read(offset, &actual) && actual == value;
}

static int cdc_phy_rep_start(struct cdc_phy_tx *t)
{
    if (!cdc_phy_rep_write(TB710FU_CDC_REPEATER_ENABLE, t->enable)) return 0;
    for (unsigned i = 0; i < sizeof(cdc_rep_offsets); ++i)
        if (!cdc_phy_rep_write(cdc_rep_offsets[i], t->tune[i])) return 0;
    for (unsigned i = 0; i < 100; ++i) {
        uint8_t status = 0;
        if (!cdc_phy_rep_read(TB710FU_CDC_REPEATER_STATUS, &status)) return 0;
        if (status & TB710FU_CDC_REPEATER_READY) return 1;
        cdc_delay(NULL, 100);
    }
    return 0;
}

static int cdc_phy_route(struct cdc_phy_tx *t, int wake)
{
    struct tb710fu_cdc_identity_route route;
    if (!tb710fu_cdc_identity_route_read(cdc_smmu_read, &gCdc, &route)) return 0;
    if (!wake) {
        t->route = route;
        return 1;
    }
    // Other subsystems may have changed their own slots. Compare only ours.
    return route.slot == t->route.slot && route.smr == t->route.smr &&
           route.s2cr == t->route.s2cr && route.bank == t->route.bank &&
           route.cbar == t->route.cbar && route.cba2r == t->route.cba2r &&
           route.sctlr == t->route.sctlr;
}

static int cdc_phy_halted(struct cdc_phy_tx *t)
{
    uint32_t id = cdc_read(gCdc.dwc, 0xc120);
    uint32_t state = cdc_read(gCdc.dwc, 0xc70c);
    t->dsts = state;
    return gCdc.controller.yielded && !gCdc.controller.running && !gCdc.controller.failed &&
           id != UINT32_MAX && id && id == gReport.id &&
           ((cdc_read(gCdc.dwc, 0xc110) >> 12) & 3u) == 2u &&
           !(cdc_read(gCdc.dwc, 0xc704) & (3u << 30)) &&
           !cdc_read(gCdc.dwc, 0xc708) && state != UINT32_MAX && (state & (1u << 22));
}

// No dependence on the advisory UCSI ACK/freshness latch. The coordinator
// checks the independent battery sample both here and at masked admission.
static int cdc_phy_owned(const struct cdc_phy_tx *t)
{
    return t->cable && (cdc_park_state() == (kCdcSleep | kCdcParked | kCdcPhyLease)) &&
           tb710fu_cdc_detached_park() && tb710fu_cdc_cable_generation() == t->cable;
}

static unsigned cdc_phy_snapshot(struct cdc_phy_tx *t)
{
    if (!cdc_phy_owned(t) || (tb710fu_otg_usb2_idle && !tb710fu_otg_usb2_idle()))
        return C_OWNER;
    if (!gCdc.gcc || !gCdc.reference || !gCdc.phy_reset || !gCdc.phy ||
        !gCdc.dwc || !gCdc.qscratch || !gCdc.smmu || !gRepeaterChannels ||
        !gRepeaterObservers || !cdc_phy_wrapper(t, 0) || !cdc_phy_branches()) return C_DOMAIN;
    if (!cdc_phy_route(t, 0)) return C_ROUTE;
    if (!cdc_phy_halted(t)) return C_DWC;
    uint32_t ref = cdc_read(gCdc.reference, TB710FU_USB_PHY_XO);
    if (ref == UINT32_MAX || !tb710fu_cdc_phy_clocked(cdc_read(gCdc.phy_reset, 0), ref))
        return C_PHY;
    t->session = cdc_read(gCdc.qscratch, 0x10);
    if (t->session == UINT32_MAX) return C_VBUS;
    if (!cdc_phy_rep_read(TB710FU_CDC_REPEATER_ENABLE, &t->enable) ||
        !(t->enable & 0x80u) || t->enable == 0xffu) return C_REP;
    for (unsigned i = 0; i < sizeof(cdc_rep_offsets); ++i)
        if (!cdc_phy_rep_read(cdc_rep_offsets[i], &t->tune[i])) return C_REP;
    return 0;
}

static int cdc_phy_one(struct cdc_phy_tx *t, unsigned step, unsigned wake)
{
    switch (step) {
    case C_VBUS: return cdc_phy_session(wake ? t->session : 0);
    case C_REF: return cdc_phy_reference(t, wake);
    case C_REP: return wake ? cdc_phy_rep_start(t) :
        cdc_phy_rep_write(TB710FU_CDC_REPEATER_ENABLE, (uint8_t)(t->enable & 0x7fu));
    case C_UTMI: return cdc_phy_branch(CDC_GCC_MOCK_UTMI, wake);
    case C_SLEEP: return cdc_phy_branch(CDC_GCC_SLEEP, wake);
    case C_MASTER: return cdc_phy_branch(CDC_GCC_MASTER, wake);
    default: return 0;
    }
}

static unsigned cdc_phy_down(struct cdc_phy_tx *t)
{
    // USB2-only wrapper. Disable the PHY reference, then the PMIC repeater.
    // Retain the shared LDOs. Drop UTMI, sleep and master last, exactly
    // after DWC3 HALT. Do not set SUSPHY/SLPM (board erratum).
    for (unsigned step = C_VBUS; step <= C_MASTER; step <<= 1) {
        if (!cdc_phy_owned(t)) return C_EDGE;
        t->touched |= step;
        if (!cdc_phy_one(t, step, 0)) return step;
        t->down |= step;
    }
    return cdc_phy_owned(t) ? 0u : C_EDGE;
}

static int cdc_phy_reinit(void)
{
    if (cdc_read(gCdc.phy_reset, 0) == UINT32_MAX || !cdc_phy_initialize(&gCdc)) return 0;
    struct tb710fu_cdc_phy_state phy;
    phy.reset = cdc_read(gCdc.phy_reset, 0);
    phy.reference = cdc_read(gCdc.reference, TB710FU_USB_PHY_XO);
    if (phy.reference == UINT32_MAX || !tb710fu_cdc_phy_clocked(phy.reset, phy.reference))
        return 0;
    phy.control0 = cdc_read(gCdc.phy, 0x3c);
    phy.control5 = cdc_read(gCdc.phy, 0x50);
    phy.common0 = cdc_read(gCdc.phy, 0x54);
    phy.control2 = cdc_read(gCdc.phy, 0x64);
    return tb710fu_cdc_phy_adoptable(&phy);
}

static unsigned cdc_phy_up(struct cdc_phy_tx *t)
{
    if (!t->touched) return 0;
    if (!cdc_phy_wrapper(t, 1)) return C_DOMAIN;
    for (unsigned step = C_MASTER; step >= C_REF; step >>= 1) {
        if (!(t->touched & step)) continue;
        if (!cdc_phy_one(t, step, 1)) return step;
        t->up |= step;
    }
    if (!cdc_phy_branches()) return C_DOMAIN;
    // Reuse the board's dedicated eUSB2 reset + 38.4 MHz table. USB30_BCR
    // would destroy unrelated controller state and is never asserted.
    if ((t->touched & C_REF) && !cdc_phy_reinit()) return C_PHY;
    if (!cdc_phy_route(t, 1)) return C_ROUTE;
    if (!cdc_phy_halted(t)) return C_DWC;
    const uint32_t cfg = cdc_read(gCdc.dwc, 0xc200);
    const uint32_t suspend = (1u << 6) | (1u << 8);
    if (cfg == UINT32_MAX) return C_DWC;
    if (cfg & suspend) {
        cdc_write(gCdc.dwc, 0xc200, cfg & ~suspend);
        if (cdc_read(gCdc.dwc, 0xc200) & suspend) return C_DWC;
    }
    if (!cdc_phy_one(t, C_VBUS, 1)) return C_VBUS;
    t->up |= C_VBUS;
    return 0;
}

// Must hold gPhyLock. Even cancellations replay every potentially issued
// write. A failed dependency leaves the worker and any new host isolated.
static int cdc_phy_finish(struct cdc_phy_tx *t)
{
    __atomic_store_n(&gPhyCommitted, 0u, __ATOMIC_RELEASE);
    t->undo = cdc_phy_up(t);
    if (t->undo) {
        __atomic_store_n(&gPhyFault, t->undo, __ATOMIC_RELEASE);
        thread_wakeup((event_t)&gCdcPark);
        return -1;
    }
    t->restored = 1u;
    if (t->touched) __atomic_store_n(&gPhyRestartPending, t->seq, __ATOMIC_RELEASE);
    cdc_release_park(kCdcPhyLease);
    return 1;
}

int tb710fu_cdc_phy_busy(void)
{
    if (__atomic_load_n(&gPhyFault, __ATOMIC_ACQUIRE)) return -1;
    return !!(cdc_park_state() & kCdcPhyLease);
}

int tb710fu_cdc_phy_restarted(uint32_t seq)
{
    if (__atomic_load_n(&gPhyFault, __ATOMIC_ACQUIRE) ||
        __atomic_load_n(&gCdcWorkerStopped, __ATOMIC_ACQUIRE)) return -1;
    return seq && __atomic_load_n(&gPhyRestarted, __ATOMIC_ACQUIRE) == seq;
}

static int cdc_phy_restore_sequence(uint32_t seq)
{
    IOLock *lock = __atomic_load_n(&gPhyLock, __ATOMIC_ACQUIRE);
    if (!lock) return 1;
    IOLockLock(lock);
    int rc = 1;
    if (gPhyTx.undo) rc = -1;
    else if (cdc_park_state() & kCdcPhyLease) {
        if (seq && seq != gPhyTx.seq) rc = 0;
        else rc = cdc_phy_finish(&gPhyTx);
    }
    IOLockUnlock(lock);
    return rc;
}

static int cdc_phy_cancel(void)
{
    return cdc_phy_restore_sequence(0);
}

int tb710fu_cdc_phy_restore(uint32_t seq)
{
    return seq ? cdc_phy_restore_sequence(seq) : 0;
}

// Masked-safe. The gate never attempts PMIC or controller I/O.
int tb710fu_cdc_phy_ready(uint32_t seq)
{
    return seq && __atomic_load_n(&gPhyCommitted, __ATOMIC_ACQUIRE) == seq &&
           (cdc_park_state() == (kCdcSleep | kCdcParked | kCdcPhyLease)) &&
           tb710fu_cdc_detached_park() &&
           __atomic_load_n(&gPhyCommitted, __ATOMIC_ACQUIRE) == seq;
}

int tb710fu_cdc_phy_park(uint32_t seq)
{
    if (!seq) return 0;
    IOLock *lock = cdc_phy_lock();
    if (!lock) return 0;
    struct cdc_phy_tx *t = &gPhyTx;
    int rc = 0;
    if (t->undo) rc = -1;
    else if (t->seq == seq || (cdc_park_state() & kCdcPhyLease))
        rc = tb710fu_cdc_phy_ready(seq);
    else {
        *t = (struct cdc_phy_tx){ .seq = seq, .cable = tb710fu_cdc_cable_generation() };
        uint32_t expected = kCdcSleep | kCdcParked;
        __atomic_store_n(&gCdcLeaseUndo, cdc_phy_cancel, __ATOMIC_RELEASE);
        if (!tb710fu_cdc_detached_park() ||
            !__atomic_compare_exchange_n(&gCdcPark, &expected, expected | kCdcPhyLease, 0,
                                         __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            t->failed = C_OWNER;
        } else {
            t->failed = cdc_phy_snapshot(t);
            if (!t->failed) t->failed = cdc_phy_down(t);
            if (t->failed) rc = cdc_phy_finish(t) < 0 ? -1 : 0;
            else {
                t->parked = 1;
                __atomic_store_n(&gPhyCommitted, seq, __ATOMIC_RELEASE);
                rc = 1;
            }
        }
    }
    IOLockUnlock(lock);
    return rc;
}

static int cdc_phy_format(char *dst, unsigned n, const char *fmt, ...) __printflike(3, 4);
static int cdc_phy_format(char *dst, unsigned n, const char *fmt, ...)
{
    va_list args;
    va_start(args, fmt);
    int length = vsnprintf(dst, n, fmt, args);
    va_end(args);
    return length;
}

int tb710fu_cdc_phy_status(char *dst, unsigned n)
{
    if (!dst || !n) return 0;
    IOLock *lock = __atomic_load_n(&gPhyLock, __ATOMIC_ACQUIRE);
    struct cdc_phy_tx t = {0};
    if (lock) {
        IOLockLock(lock);
        t = gPhyTx;
        IOLockUnlock(lock);
    }
    return cdc_phy_format(dst, n,
        "c_seq=%u c_gen=%u c_park=%u c_restore=%u c_dirty=%x c_down=%x c_up=%x "
        "c_err=%x c_undo=%x c_halt=%x c_gdsc=%x,%x c_ref=%x,%x c_worker=%u c_stopped=%u",
        t.seq, t.cable, t.parked, t.restored, t.touched, t.down, t.up,
        t.failed, t.undo, t.dsts, t.power[0], t.power[1], t.ref[0], t.ref[1],
        __atomic_load_n(&gPhyRestarted, __ATOMIC_ACQUIRE),
        __atomic_load_n(&gCdcWorkerStopped, __ATOMIC_ACQUIRE));
}
#endif
