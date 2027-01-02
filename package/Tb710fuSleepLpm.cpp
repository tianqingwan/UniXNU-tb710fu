// SPDX-License-Identifier: BSD-2-Clause-Patent
// TB710FU / SM8650Q-AB Hardware Deep Sleep Telemetry (rpmh-stats@0x0c3f0000),
// PSCI Depth Control (C4 / Cluster-D4 / Cluster-E3), and RPMh Sleep/Wake TCS
// Voter (apps_rsc drv-2 @ 0x17a20000, TCS 3..4 sleep-set, TCS 5..6 wake-set).
//
// Modelled on GuangYiDing/OPPO-Pad-Mini-macOS-Release Opd2515Lpm.cpp &
// Opd2515SleepVotes.h, adapted for SM8650Q-AB (qcom,rpmh-stats-v4 & cmd-db).
#include <IOKit/IODeviceMemory.h>
#include <kern/debug.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <IOKit/IOMessage.h>
#include <IOKit/pwr_mgt/RootDomain.h>
#define TB710FU_LPM_PRIORITY_HOOK 1
#include "Tb710fuWakeRoutes.h"
#include <libkern/libkern.h>
#include <pexpert/pexpert.h>
#include <stdint.h>
#include <string.h>
#include <sys/errno.h>
#include <sys/sysctl.h>
#include "Tb710fuA750/QcomRpmh.h"
#include "Tb710fuSleepResidency.h"
#include "Tb710fuRpmhTrace.h"
#include <sys/random.h>
#define TB710FU_LPM_BOOT_RANDOM 1

extern "C" {
int armcpu_sleep_psci_control(int set, uint32_t value);
uint32_t armcpu_sleep_wake_after(int set, uint32_t seconds);
int32_t armcpu_sleep_set_osi(uint32_t mode);
uint32_t armcpu_sleep_force_wake_spi(int set, uint32_t intid);
uint32_t armcpu_gic_spi_status(uint32_t intid);
IOReturn armcpu_spi_attach(uint32_t intid, bool edge, void (*handler)(void *), void *context,
                           uint32_t *readback, uint64_t *router);
IOReturn armcpu_spi_mask(uint32_t intid, bool masked);
int tb710fu_battery_usb_probe(uint32_t op, uint32_t prop, uint32_t val) __attribute__((weak_import));
size_t tb710fu_battery_usb_probe_status(char *buf, size_t cap) __attribute__((weak_import));
int tb710fu_adsp_smem_peek(uint16_t remote, uint16_t item, uint32_t *words, uint32_t count) __attribute__((weak_import));
extern volatile uint32_t armcpu_sleep_deep[8];
int tb710fu_cpu_sleep_votes_ready(void);
int tb710fu_lpm_cpu_safe(void);
int tb710fu_gop_sleep_prepared(void);
int tb710fu_lpm_cover_open(void);
int tb710fu_lpm_display_fault(void);
int tb710fu_a750_sleep_prepared(void);
int tb710fu_a750_sleep_ready(void);
int tb710fu_a750_boot_rails(unsigned *,unsigned *);
int tb710fu_a750_exp_seal(unsigned);
int tb710fu_a750_exp_ready(unsigned,unsigned *,unsigned *);
int tb710fu_a750_exp_release(unsigned);
int tb710fu_a750_oob_prepare(unsigned) __attribute__((weak_import));
int tb710fu_a750_oob_ready(unsigned) __attribute__((weak_import));
int tb710fu_a750_oob_finish(unsigned) __attribute__((weak_import));
int tb710fu_a750_oob_status(char *,unsigned) __attribute__((weak_import));
int tb710fu_a750_slumber_test(unsigned) __attribute__((weak_import));
int tb710fu_a750_slumber_status(char *,unsigned) __attribute__((weak_import));
int tb710fu_a750_slumber_qualified(unsigned) __attribute__((weak_import));
int tb710fu_a750_slumber_prepare(unsigned,unsigned) __attribute__((weak_import));
int tb710fu_a750_slumber_ready(unsigned,unsigned) __attribute__((weak_import));
int tb710fu_a750_slumber_restored(unsigned,unsigned) __attribute__((weak_import));
int tb710fu_a750_slumber_poisoned(void) __attribute__((weak_import));
int tb710fu_cdc_phy_park(uint32_t) __attribute__((weak_import));
int tb710fu_cdc_phy_ready(uint32_t) __attribute__((weak_import));
int tb710fu_cdc_phy_restore(uint32_t) __attribute__((weak_import));
int tb710fu_cdc_phy_restarted(uint32_t) __attribute__((weak_import));
int tb710fu_cdc_phy_status(char *,unsigned) __attribute__((weak_import));
int tb710fu_wifi_b_ready(unsigned,unsigned) __attribute__((weak_import));
int tb710fu_wifi_b_result(unsigned,unsigned) __attribute__((weak_import));
int tb710fu_wifi_b_status(char *,unsigned) __attribute__((weak_import));
int tb710fu_lpm_unplugged(void);
int tb710fu_lpm_mm_hold(void) __attribute__((weak_import));
int tb710fu_lpm_mm_idle(void) __attribute__((weak_import));
void tb710fu_lpm_mm_release(void) __attribute__((weak_import));
int tb710fu_lpm_iris_hold(unsigned) __attribute__((weak_import));
int tb710fu_lpm_iris_idle(void) __attribute__((weak_import));
void tb710fu_lpm_iris_release(void) __attribute__((weak_import));
unsigned tb710fu_lpm_iris_status(void) __attribute__((weak_import));
int tb710fu_wifi_b_test(unsigned) __attribute__((weak_import));
int tb710fu_wifi_b_busy(void) __attribute__((weak_import));
int tb710fu_wifi_b_qualified(unsigned) __attribute__((weak_import));
int tb710fu_a750_slumber_busy(void) __attribute__((weak_import));
int tb710fu_audio_sleep_ready(void);
int tb710fu_audio_sleep_fault(void);
int tb710fu_wifi_sleep_ready(void) __attribute__((weak_import));
int tb710fu_wifi_sleep_fault(void) __attribute__((weak_import));
void tb710fu_cdc_log_tap_append(const char *, size_t) __attribute__((weak_import));
}

#include "Tb710fuLpmExperiment.h"
#include "Tb710fuWakeProof.h"
extern "C" int tb710fu_rpmh_exp_votes(unsigned,unsigned,TbExp::Votes *);
#include "Tb710fuSleepWire.h"
#include "Tb710fuSleepUfsWire.h"
#include "Tb710fuSleepStats.h"

namespace {

constexpr uint64_t kStatsPhys = 0x0c3f0000ULL;
constexpr uint32_t kStatsSize = 0x400u;
constexpr uint64_t kRscBase = 0x17a20000ULL;
constexpr uint64_t kRscSize = 0x10000ULL;
constexpr uint32_t kRscTcs = 0xd00u;
constexpr uint32_t kRscCtlDataHi = 0x38u; // RSC_DRV_CTL_TCS_DATA_HI (bit 31 = valid)
constexpr uint32_t kRscCtlDataLo = 0x40u; // RSC_DRV_CTL_TCS_DATA_LO
constexpr uint64_t kCmdDbBase = 0x81c60000ULL;
constexpr uint32_t kCmdDbSize = 0x20000u;
constexpr uint64_t kUfsHcPhys = 0x01d84000ULL;
constexpr uint64_t kUfsGccPhys = 0x00177000ULL;

// SM8650 SPMI PMIC Arbiter v7 (live.dts spmi@c42d000) + PDC (pdc@b220000)
constexpr uint64_t kSpmiCore = 0x0c400000ULL;
constexpr uint64_t kSpmiCnfg = 0x0c42d000ULL;
constexpr uint64_t kSpmiObs  = 0x0c440000ULL;
constexpr uint64_t kSpmiChn  = 0x0c500000ULL;
constexpr uint64_t kSpmiIntr = 0x0c4c0000ULL;
constexpr uint64_t kPdcBase  = 0x0b220000ULL;
constexpr uint32_t kSpmiObsStride = 0x20u;
constexpr uint32_t kSpmiChnStride = 0x1000u;
constexpr uint32_t kSpmiAccEnable = 0x100u;
constexpr uint32_t kSpmiIrqStatus = 0x104u;
constexpr uint32_t kSpmiIrqClear  = 0x108u;
constexpr uint32_t kPdcVersion = 0x1000u;
constexpr uint32_t kPdcCfg1    = 0x114u;
constexpr uint32_t kPdcBank0   = 0x10u;
constexpr uint32_t kPdcLevelHigh = 4u;
constexpr uint32_t kPdcEnableInConfig = 0x30200u;

// SM8650 Gunyah inline PSCI CPU_SUSPEND states (bit 30 = 0 keeps vCPU context
// across sleep while allowing Gunyah/TZ core & cluster collapse, matching
// Opd2515Sleep.cpp and hardware-verified on TB710FU with err=0 rc=0):
//   0 = WFI (fallback, 10 Hz poll)
//   1 = Core C4               (0x00000004)
//   2 = Cluster-D4 L3-off     (0x01000044 + OSI)
//   3 = Cluster-E3 LLCC-off   (0x0100c344 + OSI, default)
constexpr uint32_t kSleepStates[4] = {0u, 0x00000004u, 0x01000044u, 0x0100c344u};
constexpr uint32_t kWakeSpiPmic = 513u; // PDC pin 1 -> GIC SPI 481 -> INTID 513
constexpr uint32_t kWakeSpiTlmm = 240u; // TLMM summary -> GIC SPI 208 -> INTID 240

// RPMh TCS layout (SM8650 apps_rsc drv@2 qcom,tcs-config: active 0..2, sleep 3..4, wake 5..6).
constexpr uint32_t kActiveSets = 3u;
constexpr uint32_t kSleepSet = 3u;
constexpr uint32_t kWakeSet = 5u;
constexpr uint32_t kSetsEach = 2u;
constexpr uint32_t kPerSet = 16u;
constexpr uint32_t kMsgWrite = 8u | (1u << 16);
constexpr uint32_t kMsgAnswer = 1u << 8;
constexpr uint32_t kVoteNone = 0x40000000u;
constexpr uint32_t kVoteLow = 0x60004001u;
constexpr uint32_t kVoteHigh = 0x675edd7bu;

struct SocMode {
    uint32_t count;
    uint64_t accum;
};

struct RpmhVote {
    uint32_t addr;
    uint32_t sleepVal;
    uint32_t wakeVal;
};

struct SleepVoteTable {
    static constexpr uint32_t kCap = kSetsEach * kPerSet;
    RpmhVote v[kCap];
    uint32_t count;
    bool invalid;

    void clear() { count = 0u; invalid = false; }
    int add(uint32_t addr, uint32_t s, uint32_t w) {
        if (!addr || addr == UINT32_MAX) { invalid = true; return -1; }
        for (uint32_t i = 0u; i < count; ++i) {
            if (v[i].addr == addr) {
                if (v[i].sleepVal != s || v[i].wakeVal != w) { invalid = true; return -1; }
                return static_cast<int>(i);
            }
        }
        if (count >= kCap) { invalid = true; return -28; }
        v[count] = {addr, s, w};
        return static_cast<int>(count++);
    }
};

// Per-attempt overlay. Never cache a sampled active command in a boot template.
struct WakeVotes {
    uint32_t value[SleepVoteTable::kCap];
    uint32_t known, seq, mask;
};

IOMemoryMap *gStatsMap = nullptr;
volatile uint8_t *gStatsVa = nullptr;
IOMemoryMap *gRscMap = nullptr;
volatile uint8_t *gRscVa = nullptr;
QcomRscLayout gRscLayout = {};
bool gRpmhInited = false;
bool gRpmhReady = false;
uint32_t gCmdDbFoundBus = 0u;
uint32_t gCmdDbFoundRail = 0u;
SleepVoteTable gDdrTable = {};
SleepVoteTable gBusTable = {};
SleepVoteTable gFullTable = {};
// Only the masked PM owner touches this overlay. Each attempt replaces all
// used entries from the selected immutable template before applying samples.
WakeVotes gArmedWake = {};
uint32_t gWakeKnownCount = 0u;
uint32_t gWakeTemplateCount = 0u;

volatile int gSleepDepth = 0;       // actual setting while the PM transaction is active
volatile int gSleepWakeIrq = 0;     // 0=off, 1=INTID 513 (PMIC0), 2=INTID 240 (TLMM)
volatile int gSleepRpmhMode = 1;    // 0=off, 1=DDR (MC0/SH0/ACV, verified), 2=all buses, 3=buses+rails
volatile int gSleepUfsMode = 2;     // 0=off, 1=Hibern8, 2=Hibern8 + SM8650 GCC UFS clock gate, retaining AHB
volatile int32_t gLastOsiRc = 0;
volatile int32_t gLastVotesRc = 0;
volatile uint32_t gVotesActive = 0u;
volatile uint32_t gAdspWaitMs = 0u;
volatile uint32_t gAdspAwakeMask = 0u;
volatile int32_t gUfsParkRc = 1;
volatile int32_t gUfsUnparkRc = 1;
volatile uint32_t gUfsLinkAfter = 0u;

// SM8650 UFS Hibern8 + GCC UFS clock park state (verified from Linux gcc-sm8650.c & ufshcd.c)
struct UfsBranch { uint16_t cbcr; uint16_t mux; };
constexpr UfsBranch kSm8650UfsBranches[] = {
    {0x068u, 0u},      // gcc_ufs_phy_unipro_core_clk
    {0x02cu, 0x064u},  // gcc_ufs_phy_rx_symbol_0_clk (+ mux)
    {0x0ccu, 0x0e0u},  // gcc_ufs_phy_rx_symbol_1_clk (+ mux)
    {0x028u, 0x054u},  // gcc_ufs_phy_tx_symbol_0_clk (+ mux)
    {0x074u, 0u},      // gcc_ufs_phy_ice_core_clk
    {0x018u, 0u},      // gcc_ufs_phy_axi_clk
    {0x0e4u, 0u},      // gcc_aggre_ufs_phy_axi_clk
    {0x024u, 0u},      // gcc_ufs_phy_ahb_clk (shared, read-only)
};
constexpr uint32_t kUfsBranchCount = sizeof(kSm8650UfsBranches) / sizeof(kSm8650UfsBranches[0]);

constexpr unsigned kUfsAxi=5u, kUfsAggre=6u, kUfsAhb=7u;
static_assert(kUfsBranchCount==8u && kSm8650UfsBranches[kUfsAxi].cbcr==0x018u &&
    kSm8650UfsBranches[kUfsAggre].cbcr==0x0e4u && kSm8650UfsBranches[kUfsAhb].cbcr==0x024u,
    "SM8650 UFS interconnect order");

IOMemoryMap *gUfsHcMap = nullptr;
volatile uint8_t *gUfsHcVa = nullptr;
IOMemoryMap *gUfsGccMap = nullptr;
volatile uint8_t *gUfsGccVa = nullptr;
struct UfsParkState {
    uint32_t ie, ahit, cfg;
    uint32_t cbcr[kUfsBranchCount];
    uint32_t mux[kUfsBranchCount];
    uint32_t touchedCbcr, touchedMux;  // only registers actually issued writes
    uint32_t listLow, listHigh;  // never export DMA addresses
    bool parked;
    bool clksGated;
} gUfsState = {};

// Frozen by the LPM journal owner. No MMIO from readers. See docs/PL382_UFS.md.
struct UfsEvidence {
    uint32_t step, lane, reg, value, expected, mask, exits, state;
};
static_assert(sizeof(UfsEvidence)==32, "UFS first failure format");
UfsEvidence gUfsEvidence{};
// Separate from the fixed-size PL382 wire frame. Last pass, never a permission cache.
struct AhbSample { uint32_t before, resume, checks; } gAhb{};
enum UfsStep : unsigned {
    UfsNone, UfsPrecheck, UfsQueue, UfsHcsBefore, UfsSave, UfsDisable,
    UfsUcrdy, UfsStaleIs, UfsUccs, UfsResult, UfsDone, UfsUpmcrs,
    UfsRefOff, UfsGateMux, UfsGateCbcr, UfsRestoreCbcr, UfsRestoreMux,
    UfsBranchReady, UfsAhbReady, UfsRefOn, UfsAhit, UfsIe, UfsHcsAfter, UfsFatal
};
enum UfsFlag : uint32_t {
    UfsSent=1u<<16, UfsEntered=1u<<17, UfsRefDropped=1u<<18, UfsGated=1u<<19,
    UfsAhbOk=1u<<20, UfsRefBack=1u<<21, UfsExited=1u<<22, UfsControls=1u<<23,
    UfsHcsOk=1u<<24, UfsUncertain=1u<<25, UfsRollback=1u<<26, UfsRetry=1u<<27,
    UfsHwcg=1u<<28, UfsFsmOn=1u<<29, UfsFatalSeen=1u<<30
};

// PMK8550 PON (0x013 bit 7) + RTC (0x061) + ALARM (0x062 bit 1) hardware wake IRQ state
struct PmicSrc {
    uint32_t ppid;
    uint8_t bit;
    int32_t apid;
    uint32_t owner;
    IOMemoryMap *obsMap;
    IOMemoryMap *chnMap;
    volatile uint8_t *obs;
    volatile uint8_t *chn;
    int32_t rc;
};

PmicSrc gPmicKey   = {0x013u, 0x80u, -1, 7u, nullptr, nullptr, nullptr, nullptr, 1};
PmicSrc gPmicClock = {0x061u, 0x00u, -1, 7u, nullptr, nullptr, nullptr, nullptr, 1};
PmicSrc gPmicAlarm = {0x062u, 0x02u, -1, 7u, nullptr, nullptr, nullptr, nullptr, 1};
IOMemoryMap *gIntrMap = nullptr;
volatile uint8_t *gIntrVa = nullptr;
IOMemoryMap *gPdcMap = nullptr;
volatile uint8_t *gPdcVa = nullptr;
uint32_t gPdcVer = 0u;
uint32_t gSpmiApids = 0u;
bool gPmicInited = false;
volatile bool gPmicArmed = false;
IOReturn gPmicAttachRc = kIOReturnNotReady;
uint32_t gPmicSpiRb = 0u;
uint64_t gPmicSpiRouter = 0u;
volatile uint32_t gPmicIrqs = 0u;
volatile uint32_t gPmicKeyHits = 0u;
volatile uint32_t gPmicAlarmHits = 0u;
volatile uint32_t gPmicForeign = 0u;
volatile uint32_t gPmicForeignLast = 0u;
volatile uint32_t gPmicIdleRun = 0u;
volatile uint32_t gPmicStorm = 0u;
volatile uint32_t gPmicWakeReason = 0u; // 1=power key, 2=rtc alarm
volatile int32_t gAlarmRc = 1;
volatile int32_t gAlarmTestRc = 1;

SocMode gBefore[3] = {};
SocMode gAfter[3] = {};
bool gHaveDelta = false;

// PL377. The blocking PM owner freezes all settings before IRQ masking.
// The masked owner retains exclusive access until device restoration.
enum Phase : unsigned { LpmIdle, LpmEditing, LpmPrepared, LpmMasked, LpmExited };
unsigned gPhase;
struct LpmExclusive {
    bool owns;
    explicit LpmExclusive(unsigned from=LpmIdle) :
        owns(__atomic_compare_exchange_n(&gPhase,&from,LpmEditing,false,__ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE)) {}
    void hand(unsigned next) { owns=false; __atomic_store_n(&gPhase,next,__ATOMIC_RELEASE); }
    ~LpmExclusive() { if (owns) hand(LpmIdle); }
};
enum Veto : unsigned { LpmNone, LpmRoute, LpmAlarm, LpmCpuVote, LpmMapping, LpmPark, LpmOsi, LpmTcs, LpmCpuFallback, LpmCancelled, LpmPoison, LpmCpuOff,
                       LpmDisplay, LpmLid, LpmContext, LpmExpired, LpmGpu, LpmAudio, LpmAdsp, LpmCohort, LpmWifi };
enum Rollback : unsigned { LpmVotes=1, LpmCoord=2, LpmLink=4, LpmRtc=8, LpmDeadline=16, LpmKey=32,
                           LpmUsbRestore=64, LpmGpuRestore=128 };
struct SubSample {
    uint64_t enter, leave, ticks;
    uint32_t count, type;
    bool valid;
    const char *failure;
    bool empty() const { return !count && !enter && !leave && !ticks; }
};
struct Cycle {
    unsigned seq, requested, depth, tier, ufs, seconds, entered, veto, undo, wake;
    unsigned prepared, required, ready, known, awake;
    unsigned experiment, expError;
    bool skipMm1;
    unsigned devices, deviceError, deviceDone;
    unsigned gpuMode;
    bool gpuAttempt, gpuRestored;
    bool phyHeld, oobBound;
    bool mmHeld, gpuHeld, applied;
    bool irisHeld;
    unsigned irisState;
    uint64_t noticeStart, noticeDone;
    TbRscWake::Proof wakeProof;
    TbExp::Votes expVotes;
    unsigned rtcStart, rtcNow, rtcGoal, checks, reject, irqBits;
    int armRc;
    bool armDone;
    uint64_t armTicks;
    uint64_t mapsAt, armedAt, handoffAt, maskedAt;
    uint64_t dispatch, inlineAt, resetAt;
    unsigned calls;
    bool ok, osi, deadline, tables, armed;
    uint32_t lo, hi;
    uint64_t begin, end;
    // Observe existing checks only. A verified command is not proof of
    // firmware execution, aggregate votes, or physical residency.
    unsigned rscSnap, rscActive[3], rscSeen, rscClear;
    unsigned rscEn[4], rscWait[4], rscPayload, rscArmed, rscUnwind, rscRestored;
    SubSample first[2], last[2];
} gCycle{};
unsigned gPoison;
// Owned by the existing PM phase machine, never changed from a reader.
TbExp::Progress history{};
SleepVoteTable experimentTable{};
constexpr unsigned kMm1Preview=6; // Private wire id. Public selectors are MM1 once or grades 1..5.
static bool extended(unsigned grade) { return grade>=4 && grade<=kMm1Preview; }
enum ExperimentError : unsigned {
    WrongPolicy=1, Cable, Multimedia, Provenance, GpuSeal, ActiveConflict, TicketExpired, Hardware, WakeProof, ActiveProof
};
void stop(unsigned why) {
    if (!gCycle.veto) gCycle.veto=why;
    gCycle.ok=false;
}
void sample(SubSample (&dst)[2]) {
    for (unsigned i=0;i<2;++i) {
        auto &row=dst[i];
        row={};
        if (!tb710fu_adsp_smem_peek) { row.failure="no_source"; continue; }
        const uint16_t host=i?2:0xffff, item=i?606:631;
        uint32_t a[8]={}, b[8]={};
        const int first=tb710fu_adsp_smem_peek(host,item,a,8);
        const int second=first==8 ? tb710fu_adsp_smem_peek(host,item,b,8) : first;
        if (second!=8) {
            row.failure=second==-2 ? "partition" : second==-3 ? "not_found" :
                        second==-22 ? "size_or_map" : "read_error";
            continue;
        }
        if (memcmp(a,b,sizeof(a))) { row.failure="unstable"; continue; }
        if (a[0]==UINT32_MAX || a[1]==UINT32_MAX) { row.failure="sentinel"; continue; }
        auto join=[&](unsigned n){return a[n] | (uint64_t(a[n+1])<<32);};
        // A complete, stable all-zero initial row can precede the first
        // actual APSS/ADSP exit. Two empty rows are still inconclusive.
        row={join(2),join(4),join(6),a[1],a[0],true,nullptr};
    }
}
struct Change {
    unsigned valid, count;
    uint64_t ticks;
};
const char *subFailure(unsigned n,uint64_t span) {
    const auto &a=gCycle.first[n], &b=gCycle.last[n];
    if (!span) return "clock";
    if (!a.valid || !b.valid) return "read";
    if (b.empty()) return "empty";
    if (a.type!=b.type && (!a.empty() || a.type)) return "type";
    if (a.enter>a.leave || b.enter>b.leave) return "active_boundary";
    if (b.enter<a.enter || b.leave<a.leave || b.count<a.count || b.ticks<a.ticks) return "regressed";
    if (b.ticks-a.ticks>span) return "out_of_range";
    if (b.count==a.count && (b.ticks!=a.ticks || a.enter!=b.enter || a.leave!=b.leave)) return "stale";
    if (b.count!=a.count && (!b.enter || b.enter<a.leave || b.leave<=b.enter ||
                            b.leave-b.enter>b.ticks-a.ticks)) return "interval";
    return nullptr;
}
Change delta(unsigned n,uint64_t span) {
    if (subFailure(n,span)) return {};
    const auto &a=gCycle.first[n], &b=gCycle.last[n];
    return {1,b.count-a.count,b.ticks-a.ticks};
}


inline uint32_t rd32(volatile uint8_t *base, uint32_t off) {
    uint32_t v = 0u;
    __asm__ volatile("ldr %w0, [%1]\n\tdsb ld" : "=r"(v) : "r"(base + off) : "memory");
    return v;
}

inline void wr32(volatile uint8_t *base, uint32_t off, uint32_t v) {
    __asm__ volatile("str %w0, [%1]\n\tdsb sy" :: "r"(v), "r"(base + off) : "memory");
}

inline uint16_t le16p(const uint8_t *p) {
    return static_cast<uint16_t>(p[0] | (static_cast<uint16_t>(p[1]) << 8));
}

inline uint32_t le32p(const uint8_t *p) {
    return static_cast<uint32_t>(le16p(p)) | (static_cast<uint32_t>(le16p(p + 2)) << 16);
}

bool ensureStatsMapped() {
    if (gStatsMap && gStatsVa) return true;
    IODeviceMemory *mem = IODeviceMemory::withRange(kStatsPhys, kStatsSize);
    if (!mem) return false;
    IOMemoryMap *m = mem->map(kIOMapAnywhere | kIOMapReadOnly | kIOMapInhibitCache);
    mem->release();
    if (!m) return false;
    gStatsMap = m;
    gStatsVa = reinterpret_cast<volatile uint8_t *>(m->getVirtualAddress());
    return gStatsVa != nullptr;
}

void readSocModes(SocMode out[3]) {
    if (!gStatsVa) return;
    for (uint32_t i = 0u; i < 3u; ++i) {
        const uint32_t at = 0x48u + 0x20u * i;
        out[i].count = rd32(gStatsVa, at + 4u);
        out[i].accum = static_cast<uint64_t>(rd32(gStatsVa, at + 0x18u)) |
                       (static_cast<uint64_t>(rd32(gStatsVa, at + 0x1cu)) << 32);
    }
}

volatile uint8_t *mapPageSlice(uint64_t phys, uint64_t size, bool write, IOMemoryMap **keep) {
    const uint64_t page = phys & ~0xfffULL;
    const uint64_t span = ((phys - page) + size + 0xfffULL) & ~0xfffULL;
    IODeviceMemory *mem = IODeviceMemory::withRange(page, span);
    IOMemoryMap *m = mem ? mem->map(kIOMapAnywhere | kIOMapInhibitCache | (write ? 0u : kIOMapReadOnly)) : nullptr;
    if (mem) mem->release();
    if (!m) return nullptr;
    if (keep) *keep = m;
    return reinterpret_cast<volatile uint8_t *>(m->getVirtualAddress()) + (phys - page);
}

int spmiWait(volatile uint8_t *base) {
    for (uint32_t i = 0u; i < 20000u; ++i) {
        const uint32_t st = rd32(base, 0x08u);
        if (st & 1u) return (st == 1u) ? 0 : -3;
    }
    return -4;
}

int spmiRead8(volatile uint8_t *obs, uint8_t reg, uint8_t *val) {
    if (!obs || !val) return -1;
    wr32(obs, 0x00u, (1u << 27) | (static_cast<uint32_t>(reg) << 4));
    const int rc = spmiWait(obs);
    if (rc == 0) *val = static_cast<uint8_t>(rd32(obs, 0x18u));
    return rc;
}

int spmiWrite8(volatile uint8_t *chn, uint8_t reg, uint8_t val) {
    if (!chn) return -1;
    wr32(chn, 0x10u, val);
    wr32(chn, 0x00u, static_cast<uint32_t>(reg) << 4);
    return spmiWait(chn);
}

bool clockRead(uint32_t &now);
void spmiArmSrc(PmicSrc &s) {
    if (s.apid < 0) { s.rc = -2; return; }
    if (s.owner != 0u) { s.rc = -13; return; }
    if (!s.obs) s.obs = mapPageSlice(kSpmiObs + kSpmiObsStride * static_cast<uint32_t>(s.apid), kSpmiObsStride, true, &s.obsMap);
    if (!s.chn) s.chn = mapPageSlice(kSpmiChn + kSpmiChnStride * static_cast<uint32_t>(s.apid), 0x200u, true, &s.chnMap);
    if (!s.obs || !s.chn) { s.rc = -12; return; }
    uint8_t ctrl=0,trigger=0,latch=0,en=0;
    // Never claim a future foreign comparator, but clear an already-expired
    // residual alarm (e.g. left latched across a panic reboot).
    if (&s==&gPmicAlarm) {
        if (spmiRead8(s.obs,0x46u,&ctrl) || spmiRead8(s.obs,0x48u,&trigger) ||
            spmiRead8(s.obs,0x15u,&en) || spmiRead8(s.obs,0x18u,&latch)) { s.rc=-16; return; }
        uint32_t st=rd32(s.chn,kSpmiIrqStatus), acc=rd32(s.chn,kSpmiAccEnable);
        if ((ctrl&0x80u) || (trigger&1u) || en || latch || st || acc) {
            uint32_t now=0, target=0;
            bool okT=true;
            for (unsigned i=0;i<4;++i) {
                uint8_t b=0;
                if (spmiRead8(s.obs,uint8_t(0x40+i),&b)) { okT=false; break; }
                target |= uint32_t(b)<<(8*i);
            }
            const bool expired = !(ctrl&0x80u) || (okT && gPmicClock.obs && clockRead(now) && now && target<=now);
            if (!expired) { s.rc=-16; return; }
            if (ctrl&0x80u) (void)spmiWrite8(s.chn,0x46u,uint8_t(ctrl&~0x80u));
            if (trigger&1u) (void)spmiWrite8(s.chn,0x48u,uint8_t(trigger&~1u));
            if (en) (void)spmiWrite8(s.chn,0x16u,en);
            (void)spmiWrite8(s.chn,0x14u,uint8_t(latch | s.bit));
            wr32(s.chn,kSpmiIrqClear,st | s.bit);
            wr32(s.chn,kSpmiAccEnable,0u);
            if (spmiRead8(s.obs,0x46u,&ctrl) || (ctrl&0x80u) ||
                spmiRead8(s.obs,0x48u,&trigger) || (trigger&1u) ||
                spmiRead8(s.obs,0x15u,&en) || en || spmiRead8(s.obs,0x18u,&latch) || latch ||
                rd32(s.chn,kSpmiIrqStatus) || rd32(s.chn,kSpmiAccEnable)) { s.rc=-16; return; }
        }
    }
    uint8_t ty = 0, hi = 0, lo = 0;
    int rc = spmiRead8(s.obs, 0x11u, &ty);
    if (!rc) rc = spmiRead8(s.obs, 0x12u, &hi);
    if (!rc) rc = spmiRead8(s.obs, 0x13u, &lo);
    if (!rc) rc = spmiWrite8(s.chn, 0x11u, static_cast<uint8_t>(ty | s.bit));          // edge
    if (!rc) rc = spmiWrite8(s.chn, 0x12u, static_cast<uint8_t>(hi | s.bit));          // rising
    if (!rc) rc = spmiWrite8(s.chn, 0x13u, static_cast<uint8_t>(lo & ~s.bit));         // not falling
    if (!rc) rc = spmiWrite8(s.chn, 0x14u, s.bit);                                     // clear latched
    if (!rc) rc = spmiWrite8(s.chn, 0x15u, s.bit);                                     // enable
    s.rc = rc;
    if (!rc) {
        wr32(s.chn, kSpmiIrqClear, s.bit);
        wr32(s.chn, kSpmiAccEnable, 1u);
    }
}

// One owner for awake tests and PM alarms. A foreign comparator is never
// stopped, including after a timeout or a partial programming operation.
enum { FreeAlarm, EditingAlarm, OwnAlarm, LostAlarm };
unsigned gAlarmState;
struct Comparator { uint32_t start, target; uint8_t ctrl, data[4]; } gCmp{};
bool alarmMatches() {
    for (unsigned i=0;i<4;++i) {
        uint8_t v=0;
        if (spmiRead8(gPmicAlarm.obs,uint8_t(0x40+i),&v) || v!=uint8_t(gCmp.target>>(8*i))) return false;
    }
    return true;
}
bool clockRead(uint32_t &now) {
    for (unsigned n=0;n<3;++n) {
        now=0;
        for (unsigned i=0;i<4;++i) {
            uint8_t v=0;
            if (spmiRead8(gPmicClock.obs,uint8_t(0x48+i),&v)) return false;
            now|=uint32_t(v)<<(8*i);
        }
        uint8_t low=0;
        if (!spmiRead8(gPmicClock.obs,0x48u,&low) && low==uint8_t(now) && now!=UINT32_MAX) return true;
    }
    return false;
}
bool clearChild(const PmicSrc &s) {
    wr32(s.chn,kSpmiIrqClear,s.bit);
    uint8_t latch=0;
    if (spmiWrite8(s.chn,0x14u,s.bit) || spmiRead8(s.obs,0x18u,&latch) || (latch&s.bit))
        return false;
    const uint32_t status=rd32(s.chn,kSpmiIrqStatus);
    return status<0xffu && !(status&s.bit);
}
bool releaseAlarm(unsigned changed,bool started) {
    auto &a=gPmicAlarm;
    uint8_t v=0;
    if (spmiRead8(a.obs,0x46u,&v) || v==255 || (v&0x7fu)!=gCmp.ctrl || (!started && (v&0x80u))) return false;
    for (unsigned i=0;i<4;++i) {
        uint8_t byte=0;
        if (spmiRead8(a.obs,uint8_t(0x40+i),&byte)) return false;
        if (i<changed && byte==uint8_t(gCmp.target>>(8*i))) continue;
        if ((started || i+1<changed) || byte!=gCmp.data[i]) return false;
    }
    if (started) {
        if ((v&0x80u) && spmiWrite8(a.chn,0x46u,gCmp.ctrl)) return false;
        if (spmiRead8(a.obs,0x46u,&v) || v!=gCmp.ctrl || spmiRead8(a.obs,0x48u,&v) || v==255) return false;
        if ((v&1u) && spmiWrite8(a.chn,0x48u,uint8_t(v&~1u))) return false;
        if (spmiRead8(a.obs,0x48u,&v) || (v&1u) || !clearChild(a)) return false;
    }
    for (unsigned i=0;i<changed;++i) {
        if (spmiRead8(a.obs,0x46u,&v) || v!=gCmp.ctrl ||
            spmiWrite8(a.chn,uint8_t(0x40+i),gCmp.data[i]) ||
            spmiRead8(a.obs,uint8_t(0x40+i),&v) || v!=gCmp.data[i]) return false;
    }
    return true;
}
bool spmiAlarmOff() {
    unsigned expected=OwnAlarm;
    if (!__atomic_compare_exchange_n(&gAlarmState,&expected,EditingAlarm,false,
                                     __ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE)) return expected==FreeAlarm;
    const bool ok=releaseAlarm(4,true);
    __atomic_store_n(&gAlarmState,ok?FreeAlarm:LostAlarm,__ATOMIC_RELEASE);
    return ok;
}
int spmiAlarmSet(uint32_t seconds) {
    if (!seconds) return spmiAlarmOff()?0:-1;
    auto &a=gPmicAlarm;
    if (a.rc || !a.chn || !a.obs || !gPmicClock.obs) return -2;
    unsigned expected=FreeAlarm;
    if (!__atomic_compare_exchange_n(&gAlarmState,&expected,EditingAlarm,false,
                                     __ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE)) return -16;
    auto fail=[](unsigned changed,bool started=false) {
        bool safe=!changed || releaseAlarm(changed,started);
        __atomic_store_n(&gAlarmState,safe?FreeAlarm:LostAlarm,__ATOMIC_RELEASE);
        return safe?-16:-5;
    };
    uint8_t v=0;
    uint32_t now=0;
    if (spmiRead8(a.obs,0x46u,&gCmp.ctrl) || (gCmp.ctrl&0x80u) ||
        spmiRead8(a.obs,0x48u,&v) || (v&1u) || spmiRead8(a.obs,0x18u,&v) || v ||
        spmiRead8(a.obs,0x15u,&v) || v!=a.bit || rd32(a.chn,kSpmiIrqStatus) ||
        rd32(a.chn,kSpmiAccEnable)!=1u || spmiRead8(gPmicClock.obs,0x46u,&v) || !(v&0x80u) ||
        v==255 || gCmp.ctrl==0x7fu || !clockRead(now) || !now || UINT32_MAX-now<=seconds) return fail(0);
    gCmp.start=now;
    gCmp.target=now+seconds;
    for (unsigned i=0;i<4;++i)
        if (spmiRead8(a.obs,uint8_t(0x40+i),gCmp.data+i)) return fail(0);
    for (unsigned i=0;i<4;++i) {
        const uint8_t reg=uint8_t(0x40+i);
        if (spmiRead8(a.obs,0x46u,&v) || v!=gCmp.ctrl ||
            spmiRead8(a.obs,reg,&v) || v!=gCmp.data[i]) return fail(i);
        if (spmiWrite8(a.chn,reg,uint8_t(gCmp.target>>(8*i)))) return fail(i+1);
    }
    if (!alarmMatches() || spmiRead8(a.obs,0x46u,&v) || v!=gCmp.ctrl) return fail(4);
    const uint8_t active=uint8_t(gCmp.ctrl|0x80u);
    if (spmiWrite8(a.chn,0x46u,active) || spmiRead8(a.obs,0x46u,&v) || v!=active)
        return fail(4,true);
    __atomic_store_n(&gAlarmState,OwnAlarm,__ATOMIC_RELEASE);
    return 0;
}
bool alarmFired() {
    uint32_t now=0;
    uint8_t latch=0;
    return __atomic_load_n(&gAlarmState,__ATOMIC_ACQUIRE)==OwnAlarm &&
        !spmiRead8(gPmicAlarm.obs,0x18u,&latch) && latch!=255 && (latch&gPmicAlarm.bit) &&
        clockRead(now) && now>=gCmp.target && alarmMatches();
}

bool foreignPending() {
    // The summary is read-only. Never acknowledge another APID on shared 513.
    if (!gIntrVa || gSpmiApids==0u) return true;
    const uint32_t words = (gSpmiApids + 31u) / 32u;
    for (uint32_t w = 0u; w < words; ++w) {
        uint32_t pend = rd32(gIntrVa, 4u * w);
        while (pend) {
            const uint32_t bit = static_cast<uint32_t>(__builtin_ctz(pend));
            pend &= pend - 1u;
            const uint32_t apid = w * 32u + bit;
            if (apid >= gSpmiApids) break;
            if (static_cast<int32_t>(apid)==gPmicKey.apid && gPmicKey.rc==0 &&
                rd32(gPmicKey.chn,kSpmiIrqStatus)==gPmicKey.bit) continue;
            if (static_cast<int32_t>(apid)==gPmicAlarm.apid && gPmicAlarm.rc==0 &&
                __atomic_load_n(&gAlarmState,__ATOMIC_ACQUIRE)==OwnAlarm &&
                rd32(gPmicAlarm.chn,kSpmiIrqStatus)==gPmicAlarm.bit) continue;
            gPmicForeign = gPmicForeign + 1u;
            gPmicForeignLast = apid;
            return true;
        }
    }
    return false;
}

// Reject bus-fill patterns before masking. A sibling can share an APID,
// but only the owned child may ever be acknowledged.
uint32_t ownedPending(const PmicSrc &source) {
    const uint32_t status=rd32(source.chn,kSpmiIrqStatus);
    return status>=0xffu ? 0u : status & source.bit;
}

void onPmicIrq(void *) {
    gPmicIrqs = gPmicIrqs + 1u;
    uint32_t k = 0u, a = 0u;
    if (gPmicKey.rc == 0 && gPmicKey.chn) {
        k = ownedPending(gPmicKey);
        if (k) {
            wr32(gPmicKey.chn, kSpmiIrqClear, k);
            (void)spmiWrite8(gPmicKey.chn, 0x14u, static_cast<uint8_t>(k));
            if (k & gPmicKey.bit) gPmicKeyHits = gPmicKeyHits + 1u;
        }
    }
    if (gPmicAlarm.rc == 0 && gPmicAlarm.chn) {
        if (ownedPending(gPmicAlarm) && alarmFired() && spmiAlarmOff()) {
            a=gPmicAlarm.bit;
            gPmicAlarmHits=gPmicAlarmHits+1u;
        }
    }
    if (!k && !a) (void)foreignPending();
    if (k != 0u || a != 0u) {
        gPmicIdleRun = 0u;
    } else {
        const uint32_t run = gPmicIdleRun + 1u;
        gPmicIdleRun = run;
        if (run >= 32u) {
            __atomic_store_n(&gPmicStorm,1u,__ATOMIC_RELEASE);
            gPmicArmed = false;
            (void)armcpu_spi_mask(kWakeSpiPmic, true);
        }
    }
}

// Only masked callers issue these observer reads. Do not touch the alarm
// channel to decide whether an untimed power-key wake is possible.
bool ponRouted() {
    if (!gPdcVa || !gPmicKey.obs || gPmicKey.owner!=0 || !gPdcVer || gPdcVer==UINT32_MAX)
        return false;
    const uint32_t cfg=rd32(gPdcVa,kPdcCfg1);
    if (gPdcVer>=kPdcEnableInConfig) {
        if ((cfg&15u)!=(8u|kPdcLevelHigh)) return false;
    } else {
        const uint32_t bank=rd32(gPdcVa,kPdcBank0);
        if ((cfg&7u)!=kPdcLevelHigh || bank==UINT32_MAX || !(bank&2u)) return false;
    }
    uint8_t enabled=0, latched=0, rt=0;
    const auto &key=gPmicKey;
    return !spmiRead8(key.obs,0x15,&enabled) && enabled!=255 && (enabled&key.bit) &&
           !spmiRead8(key.obs,0x18,&latched) && !latched &&
           !spmiRead8(key.obs,0x10,&rt) && !(rt&key.bit);
}

bool ensurePmicIrqInited() {
    if (gPmicInited) return gPmicArmed;
    gPmicInited = true;

    IOMemoryMap *coreMap = nullptr;
    IOMemoryMap *cnfgMap = nullptr;
    volatile uint8_t *coreVa = mapPageSlice(kSpmiCore, 0x3000u, false, &coreMap);
    volatile uint8_t *cnfgVa = mapPageSlice(kSpmiCnfg, 0x4000u, false, &cnfgMap);
    if (coreVa && cnfgVa) {
        // PON and alarm each need the unique local interrupt AND writer.
        // TIME is observer-only on this tablet and has a remote writer.
        TbWake::Spmi map{};
        map.read(-1,-1,[&](unsigned off){return rd32(coreVa,off);},
                        [&](unsigned off){return rd32(cnfgVa,off);});
        if (map.valid) {
            gSpmiApids=map.channels;
            if (map.pon.local()) { gPmicKey.apid=map.pon.apid; gPmicKey.owner=0; }
            if (map.alarm.local()) { gPmicAlarm.apid=map.alarm.apid; gPmicAlarm.owner=0; }
            gPmicClock.apid=map.time.apid;
        }
    }
    if (coreMap) coreMap->release();
    if (cnfgMap) cnfgMap->release();

    if (gPmicClock.apid >= 0) {
        gPmicClock.obs = mapPageSlice(kSpmiObs + kSpmiObsStride * static_cast<uint32_t>(gPmicClock.apid),
                                      kSpmiObsStride, true, &gPmicClock.obsMap);
    }
    gIntrVa = mapPageSlice(kSpmiIntr, 0x1000u, false, &gIntrMap);
    gPdcVa = mapPageSlice(kPdcBase, 0x2000u, true, &gPdcMap);
    if (!gIntrVa || !gPdcVa) return false;

    if (gPmicKey.apid<0) return false;
    gPdcVer = rd32(gPdcVa, kPdcVersion);
    const uint32_t was = rd32(gPdcVa, kPdcCfg1);
    if (gPdcVer==UINT32_MAX || !gPdcVer || was==UINT32_MAX) return false;
    spmiArmSrc(gPmicKey);
    if (gPmicKey.rc) return false;
    spmiArmSrc(gPmicAlarm);
    if (foreignPending()) return false;
    if (gPdcVer >= kPdcEnableInConfig) {
        wr32(gPdcVa, kPdcCfg1, (was & ~0xfu) | (1u << 3) | kPdcLevelHigh);
    } else {
        const uint32_t bank=rd32(gPdcVa,kPdcBank0);
        if (bank==UINT32_MAX) return false;
        wr32(gPdcVa, kPdcCfg1, kPdcLevelHigh);
        wr32(gPdcVa, kPdcBank0, bank | (1u << 1));
    }
    if (foreignPending()) return false;
    gPmicAttachRc = armcpu_spi_attach(kWakeSpiPmic, false, onPmicIrq, nullptr, &gPmicSpiRb, &gPmicSpiRouter);
    gPmicArmed = (gPmicAttachRc == kIOReturnSuccess && gPmicKey.rc == 0);
    return gPmicArmed;
}

uint32_t findCmdDbAddr(const uint8_t *db, size_t bytes, const char *name) {
    if (!db || bytes < 144u || le32p(db + 4u) != QCOM_CMD_DB_MAGIC) return 0u;
    uint8_t id[8] = {};
    for (unsigned i = 0u; i < 8u && name[i]; ++i) id[i] = static_cast<uint8_t>(name[i]);
    for (unsigned s = 0u; s < 8u; ++s) {
        const uint8_t *slv = db + 8u + 16u * s;
        if (!le16p(slv)) break;
        const size_t heads = 144u + le16p(slv + 2u);
        const size_t cnt = le16p(slv + 6u);
        if (heads > bytes || cnt * 24u > bytes - heads) return 0u;
        for (size_t e = 0u; e < cnt; ++e) {
            const uint8_t *ent = db + heads + 24u * e;
            bool match = true;
            for (unsigned i = 0u; i < 8u; ++i) {
                if (ent[i] != id[i]) { match = false; break; }
            }
            if (match) return le32p(ent + 16u);
        }
    }
    return 0u;
}

bool ensureRpmhInited() {
    if (gRpmhInited) return gRpmhReady;
    gRpmhInited = true;

    IODeviceMemory *dbMem = IODeviceMemory::withRange(kCmdDbBase, kCmdDbSize);
    IOMemoryMap *dbMap = dbMem ? dbMem->map(kIOMapAnywhere | kIOMapReadOnly | kIOMapInhibitCache) : nullptr;
    if (dbMem) dbMem->release();
    uint8_t *copy = dbMap ? static_cast<uint8_t *>(IOMallocData(kCmdDbSize)) : nullptr;
    if (!dbMap || !copy) {
        if (copy) IOFreeData(copy, kCmdDbSize);
        if (dbMap) dbMap->release();
        return false;
    }
    volatile uint8_t *dbVa = reinterpret_cast<volatile uint8_t *>(dbMap->getVirtualAddress());
    for (uint32_t off = 0u; off < kCmdDbSize; off += 4u) {
        const uint32_t w = rd32(dbVa, off);
        memcpy(copy + off, &w, 4u);
    }
    dbMap->release();

    struct BusSpec { const char *name; uint32_t wake; bool ddrOnly; };
    static constexpr BusSpec kBuses[] = {
        {"MC0", 0x63fd4ff5u, true},  {"SH0", 0x63e80fa0u, true},  {"ACV", kVoteNone, true},
        {"SN0", kVoteHigh,   false}, {"SN1", kVoteLow,    false}, {"SN2", kVoteHigh, false},
        {"SN3", kVoteHigh,   false}, {"SN4", kVoteLow,    false}, {"CN0", kVoteLow,  false},
        {"CN1", kVoteLow,    false}, {"MM0", kVoteHigh,   false}, {"MM1", kVoteLow,  false},
        {"QUP0", kVoteLow,   false}, {"QUP1", kVoteLow,   false}, {"QUP2", kVoteLow, false},
        {"QUP3", kVoteLow,   false}, {"CE0", kVoteNone,   false}, {"LP0", kVoteNone, false},
        {"IP0", kVoteLow,    false}, {"CO0", kVoteLow,    false}, {"SH1", kVoteLow,  false},
    };
    struct RailSpec { const char *name; uint32_t sleepVal; uint32_t wakeVal; };
    unsigned bootCx=0, bootMx=0;
    const bool bootRails=tb710fu_a750_boot_rails(&bootCx,&bootMx)!=0;
    const RailSpec kRails[] = {
        {"xo.lvl",  0u, 3u},
        {"mx.lvl",  0u, bootMx},
        {"mxc.lvl", 0u, 7u},
        {"cx.lvl",  0u, bootCx},
    };

    gDdrTable.clear();
    gBusTable.clear();
    gFullTable.clear();
    gCmdDbFoundBus = 0u;
    gCmdDbFoundRail = 0u;
    for (const auto &b : kBuses) {
        const uint32_t addr = findCmdDbAddr(copy, kCmdDbSize, b.name);
        if (addr) {
            if (b.ddrOnly) (void)gDdrTable.add(addr, kVoteNone, b.wake);
            (void)gBusTable.add(addr, kVoteNone, b.wake);
            (void)gFullTable.add(addr, kVoteNone, b.wake);
        }
    }
    gCmdDbFoundBus = gFullTable.count;
    for (const auto &r : kRails) {
        const uint32_t addr = findCmdDbAddr(copy, kCmdDbSize, r.name);
        if (addr) {
            (void)gFullTable.add(addr, r.sleepVal, r.wakeVal);
        }
    }
    gCmdDbFoundRail = gFullTable.count - gCmdDbFoundBus;
    // Never substitute an arbitrary index for absent GPU boot evidence.
    if (!bootRails || !bootCx || !bootMx || gCmdDbFoundRail!=4) gFullTable.invalid=true;
#ifdef TB710FU_RPMH_TRACE
    tb710fu_rpmh_catalog(copy,kCmdDbSize);
#endif
    IOFreeData(copy, kCmdDbSize);
    if (gDdrTable.invalid || gDdrTable.count != 3u) return false;

    if (gRscMap && gRscVa) {
        gRpmhReady = true;
        return true;
    }
    IODeviceMemory *rscMem = IODeviceMemory::withRange(kRscBase, kRscSize);
    gRscMap = rscMem ? rscMem->map(kIOMapAnywhere | kIOMapInhibitCache) : nullptr;
    if (rscMem) rscMem->release();
    if (!gRscMap) return false;
    gRscVa = reinterpret_cast<volatile uint8_t *>(gRscMap->getVirtualAddress());
    if (!gRscVa) return false;
    const uint32_t drv = rd32(gRscVa, 0u);
    if (drv == UINT32_MAX) return false;
    gRscLayout = qcom_rsc_layout(drv);
    gRpmhReady = true;
    return true;
}

inline uint64_t qtimerTicks() {
    uint64_t t = 0u;
    __asm__ volatile("isb\n\tmrs %0, cntvct_el0" : "=r"(t));
    return t;
}

inline void spinUs(uint32_t us) {
    const uint64_t start = qtimerTicks();
    const uint64_t span = (static_cast<uint64_t>(us) * 96ull + 4ull) / 5ull;
    while ((qtimerTicks() - start) < span) {}
}

// Active sets are transient. The ordinary completion path clears cmd_enable
// but leaves old payloads in the slots. Only stable, enabled writes count.
// No ordering can be inferred across two sets voting for the same address.
int snapshotWakeVotes(const SleepVoteTable &tbl, WakeVotes &wake) {
    static_assert(SleepVoteTable::kCap <= 32u, "wake vote bitmap");
    if (!gRpmhReady || !gRscVa || tbl.invalid || !tbl.count ||
        tbl.count > SleepVoteTable::kCap) return -18;
    const QcomRscLayout &l = gRscLayout;
    uint32_t seen = 0u, cleared = 0u;
    wake.known = 0u;
    for (uint32_t i = 0; i < tbl.count; ++i) wake.value[i] = tbl.v[i].wakeVal;
    for (uint32_t t = 0u; t < kActiveSets; ++t) {
        const uint32_t at = kRscTcs + l.tcs_stride * t;
        const uint32_t enabled = rd32(gRscVa, at + l.cmd_enable);
        gCycle.rscActive[t] = enabled;
        if (!enabled) continue;
        if ((enabled >> kPerSet) || rd32(gRscVa, at + l.status) != 1u) return -16;
        for (uint32_t c = 0u; c < kPerSet; ++c) {
            if (!(enabled & (1u << c))) continue;
            const uint32_t cmd = at + l.cmd_stride * c;
            const uint32_t msg = rd32(gRscVa, cmd + l.cmd_msgid);
            const uint32_t addr = rd32(gRscVa, cmd + l.cmd_addr);
            const uint32_t data = rd32(gRscVa, cmd + l.cmd_data);
            if (!addr || addr == UINT32_MAX || data == UINT32_MAX || msg == UINT32_MAX ||
                msg != rd32(gRscVa, cmd + l.cmd_msgid) || addr != rd32(gRscVa, cmd + l.cmd_addr) ||
                data != rd32(gRscVa, cmd + l.cmd_data)) return -18;
            if ((msg & ~kMsgAnswer) != kMsgWrite) continue;
            const uint32_t kind = addr >> 16;
            if (kind != 3u && kind != 5u) continue;
            for (uint32_t i = 0u; i < tbl.count; ++i) {
                if (tbl.v[i].addr == addr) {
                    const uint32_t bit = 1u << i;
                    // A cleared BCM vote has no active level to restore.
                    // An enabled clear and an enabled raise conflict too.
                    if (kind == 5u && !(data & (1u << 29))) {
                        if (seen & bit) return -18;
                        cleared |= bit;
                        break;
                    }
                    if (cleared & bit) return -18;
                    const uint32_t value = kind == 5u ? data | (1u << 30) : data;
                    if (seen & bit) {
                        if (wake.value[i] != value) return -18;
                    } else {
                        wake.value[i] = value;
                        seen |= bit;
                        ++wake.known;
                    }
                    break;
                }
            }
        }
        if (rd32(gRscVa, at + l.cmd_enable) != enabled ||
            rd32(gRscVa, at + l.status) != 1u) return -16;
    }
    wake.seq = gCycle.seq;
    wake.mask = seen;
    gCycle.rscSeen = seen;
    gCycle.rscClear = cleared;
    gCycle.rscSnap = 1;
    return 0;
}

constexpr uint32_t rscWakeHi(uint64_t ticks) {
    return (static_cast<uint32_t>(ticks >> 32) & 0xffffffu) | 0x80000000u;
}

bool rscWakeMatches(uint64_t ticks) {
    return gRpmhReady && gRscVa &&
           rd32(gRscVa, kRscCtlDataLo) == static_cast<uint32_t>(ticks) &&
           rd32(gRscVa, kRscCtlDataHi) == rscWakeHi(ticks);
}

// Write next wakeup timestamp (~0ULL = no scheduled timer wakeup) to apps_rsc CONTROL TCS.
bool rscWriteNextWake(uint64_t ticks) {
    if (!gRpmhReady || !gRscVa) return false;
    wr32(gRscVa, kRscCtlDataLo, static_cast<uint32_t>(ticks));
    wr32(gRscVa, kRscCtlDataHi, rscWakeHi(ticks));
    return rscWakeMatches(ticks);
}

// Read subsystem sleep stats from SMEM (wpss=13/605, adsp=2/606, soccp=19/607, apss=0xffff/631).
uint32_t subsAwakeMask() {
    if (!tb710fu_adsp_smem_peek) return 0u;
    static constexpr struct { uint16_t host; uint16_t item; } kCheck[3] = {
        {13u, 605u}, {2u, 606u}, {19u, 607u},
    };
    uint32_t awake = 0u, known=0u;
    for (uint32_t i = 0u; i < 3u; ++i) {
        uint32_t w[8] = {};
        uint32_t again[8]={};
        if (tb710fu_adsp_smem_peek(kCheck[i].host,kCheck[i].item,w,8u)!=8 ||
            tb710fu_adsp_smem_peek(kCheck[i].host,kCheck[i].item,again,8u)!=8 ||
            memcmp(w,again,sizeof(w)) || w[0]==UINT32_MAX || w[1]==UINT32_MAX) continue;
        const uint64_t in = static_cast<uint64_t>(w[2]) | (static_cast<uint64_t>(w[3]) << 32);
        const uint64_t out = static_cast<uint64_t>(w[4]) | (static_cast<uint64_t>(w[5]) << 32);
        if (!w[1] && !in && !out && !w[6] && !w[7]) continue;
        known|=1u<<i;
        if (in <= out) awake |= (1u << i);
    }
    gCycle.known=known;
    gCycle.awake=awake;
    return awake;
}

bool waitAdspRest() {
    const uint64_t t0 = qtimerTicks();
    uint32_t mask = 0u;
    do {
        mask = subsAwakeMask();
        if (!(gCycle.known&2u) || !(mask&2u)) break;
    } while ((qtimerTicks() - t0) < 19200ull * 500ull);
    gAdspAwakeMask = mask;
    gAdspWaitMs = static_cast<uint32_t>((qtimerTicks() - t0) / 19200ull);
    return (gCycle.known&2u) && !(mask&2u);
}

bool ensureUfsMapped() {
    if (!gUfsHcVa) gUfsHcVa = mapPageSlice(kUfsHcPhys, 0x3000u, true, &gUfsHcMap);
    if (!gUfsGccVa) gUfsGccVa = mapPageSlice(kUfsGccPhys, 0x1000u, true, &gUfsGccMap);
    return gUfsHcVa != nullptr && gUfsGccVa != nullptr;
}

// All UFS access is serialized by the masked boot CPU. Preserve the first
// failed observation even if a bounded retry or unwind later succeeds.
bool ufsFail(UfsStep step, uint32_t reg, uint32_t value, uint32_t expected,
             uint32_t mask, unsigned lane=0) {
    auto &e=gUfsEvidence;
    if (!e.step) {
        e.step=step; e.lane=lane; e.reg=reg;
        e.value=value; e.expected=expected; e.mask=mask;
    }
    return false;
}
bool ufsCheck(UfsStep step, uint32_t off, uint32_t val, uint32_t want,
              uint32_t mask=~0u, unsigned lane=0) {
    return (val!=~0u && (val&mask)==(want&mask)) ||
        ufsFail(step,off,val,want&mask,mask,lane);
}

constexpr uint32_t kUfsRefBit=1u<<26;
constexpr uint32_t kUfsErrors=0x71884u; // UFSHCI IS: crypto/bus/HC/UTP/device, link lost, UIC error
bool ufsInterruptOk(uint32_t is) {
    if (is==~0u || !(is&kUfsErrors)) return true; // all ones rejected separately by caller
    gUfsEvidence.state|=UfsFatalSeen;
    return ufsFail(UfsFatal,0x20u,is,0u,kUfsErrors);
}
// A transition in the other direction cannot be attributed to this UIC.
// Keep this separate from a plain timeout waiting for the ENTER event.
bool ufsEventValid(UfsStep step, uint32_t is, uint32_t doneBit) {
    if (ufsInterruptOk(is) && ufsCheck(step,0x20u,is,0u,0x60u^doneBit)) return true;
    gUfsEvidence.state|=UfsUncertain;
    return false;
}
bool ufsWaitEvent(UfsStep step, uint32_t bit, uint32_t doneBit) {
    const uint64_t start=qtimerTicks();
    uint32_t is;
    do {
        is=rd32(gUfsHcVa,0x20u);
        if (!ufsEventValid(step,is,doneBit)) return false;
        if (is&bit) return true;
    } while (qtimerTicks()-start<19200ull*100ull);
    return ufsFail(step,0x20u,is,bit,bit);
}

// A nonzero UIC result is a completed rejection. Missing completion, an
// unreadable result, and an unconfirmed power transition are NOT reissued.
int ufsHibernate(uint32_t cmd, uint32_t doneBit) {
    auto &e=gUfsEvidence;
    const uint32_t hcs=rd32(gUfsHcVa,0x30u);
    if (!ufsCheck(UfsUcrdy,0x30u,hcs,8u,8u)) return -1;
    constexpr uint32_t completion=(1u<<10)|(1u<<6)|(1u<<5);
    // A delayed transition after a rejected EXIT must not be erased by W1C.
    if (cmd==0x18u && e.exits) {
        const uint32_t previous=rd32(gUfsHcVa,0x20u);
        if (!ufsInterruptOk(previous) || !ufsCheck(UfsStaleIs,0x20u,previous,0,0x60u)) {
            e.state|=UfsUncertain;
            return -2;
        }
    }
    wr32(gUfsHcVa,0x20u,completion);
    const uint32_t is=rd32(gUfsHcVa,0x20u);
    if (!ufsInterruptOk(is) || !ufsCheck(UfsStaleIs,0x20u,is,0,completion)) return -1;
    wr32(gUfsHcVa,0x94u,0u);
    wr32(gUfsHcVa,0x98u,0u);
    wr32(gUfsHcVa,0x9cu,0u);
    if (cmd==0x18u) ++e.exits;
    else e.state|=UfsSent;
    wr32(gUfsHcVa,0x90u,cmd);
    if (!ufsWaitEvent(UfsUccs,1u<<10,doneBit)) { e.state|=UfsUncertain; return -2; }
    const uint32_t result=rd32(gUfsHcVa,0x98u);
    if (!ufsCheck(UfsResult,0x98u,result,0u,0xffu)) {
        const uint32_t pending=rd32(gUfsHcVa,0x20u);
        if (result!=~0u && pending!=~0u && ufsInterruptOk(pending) && !(pending&0x60u))
            return -3;
        e.state|=UfsUncertain;
        return -2;
    }
    if (!ufsWaitEvent(UfsDone,doneBit,doneBit)) {
        if (e.state&UfsUncertain) return -2;
        e.state|=UfsUncertain;
        return -4;
    }
    const uint32_t status=rd32(gUfsHcVa,0x30u);
    const uint32_t ack=(1u<<10)|doneBit;
    const uint32_t beforeAck=rd32(gUfsHcVa,0x20u);
    if (!ufsInterruptOk(beforeAck) || !ufsCheck(UfsDone,0x20u,beforeAck,ack,completion)) {
        e.state|=UfsUncertain;
        return -2;
    }
    wr32(gUfsHcVa,0x20u,ack);
    const uint32_t afterAck=rd32(gUfsHcVa,0x20u);
    if (!ufsInterruptOk(afterAck) || !ufsCheck(UfsStaleIs,0x20u,afterAck,0,completion)) {
        e.state|=UfsUncertain;
        return -2;
    }
    if (status==~0u || ((status>>8)&7u)>1u) {
        ufsFail(UfsUpmcrs,0x30u,status,0,0x600u);
        e.state|=UfsUncertain;
        return -5;
    }
    e.state|=cmd==0x18u ? UfsExited : UfsEntered;
    return 0;
}

bool ufsRestoreControls() {
    wr32(gUfsHcVa,0x18u,gUfsState.ahit);
    wr32(gUfsHcVa,0x24u,gUfsState.ie);
    const bool ahit=ufsCheck(UfsAhit,0x18u,rd32(gUfsHcVa,0x18u),gUfsState.ahit);
    const bool ie=ufsCheck(UfsIe,0x24u,rd32(gUfsHcVa,0x24u),gUfsState.ie);
    if (ahit && ie) gUfsEvidence.state|=UfsControls;
    else gCycle.undo|=LpmLink;
    return ahit && ie;
}

bool ufsAfterHcs() {
    gUfsLinkAfter=rd32(gUfsHcVa,0x30u);
    if (!ufsCheck(UfsHcsAfter,0x30u,gUfsLinkAfter,0xbu,0xbu)) return false;
    gUfsEvidence.state|=UfsHcsOk;
    return true;
}

// SM8650 gcc-sm8650.c and clk-branch.c. A voted branch can be held by
// another client. Check our vote and preserve HWCG, never force CLK_OFF.
bool ufsBranchOn(unsigned i, bool ahb) {
    const uint32_t off=kSm8650UfsBranches[i].cbcr;
    const uint64_t start=qtimerTicks();
    uint32_t val;
    do {
        val=rd32(gUfsGccVa,off);
        if (ahb) gAhb.resume=val;
        // A branch can lose its vote between readback and the readiness poll.
        if (!ufsCheck(ahb ? UfsAhbReady : UfsBranchReady,off,val,gUfsState.cbcr[i],3u,i+1))
            return false;
        if (!(val>>31)) return true;
        if (((val>>28)&7u)==2u) { gUfsEvidence.state|=UfsFsmOn; return true; }
    } while (qtimerTicks()-start<19200ull);
    return ufsFail(ahb ? UfsAhbReady : UfsBranchReady,off,val,0,1u<<31,i+1);
}

bool ufsClockSnapshot() {
    for (unsigned i=0; i<kUfsBranchCount; ++i) {
        const auto &b=kSm8650UfsBranches[i];
        const uint32_t val=gUfsState.cbcr[i]=rd32(gUfsGccVa,b.cbcr);
        if (i==kUfsAhb) gAhb.before=val;
        if (val==~0u) return ufsFail(UfsSave,b.cbcr,val,0,0,i+1);
        if (!b.mux && (val&2u)) gUfsEvidence.state|=UfsHwcg;
        if (b.mux) {
            const uint32_t mux=gUfsState.mux[i]=rd32(gUfsGccVa,b.mux);
            if (mux==~0u) return ufsFail(UfsSave,b.mux,mux,0,0,i+1);
        }
    }
    return true;
}

// For HWCG, CLK_OFF is an idle observation, not a software acknowledgement.
// Require both AHB votes in the original snapshot and a live dependency chain
// before attempting the first HCI read. Never synthesize a missing vote.
bool ufsAutoBus(bool resume) {
    const auto &s=gUfsState;
    const UfsStep step=resume ? UfsAhbReady : UfsSave;
    constexpr uint32_t on=1u<<31;
    // Non-votable UFS_PHY_GDSC. Reject a pending SW_COLLAPSE even while PWR_ON is high.
    if (!ufsCheck(step,0x004u,rd32(gUfsGccVa,0x004u),on,on|1u,kUfsAhb+1)) return false;
    for (unsigned i=kUfsAxi; i<=kUfsAggre; ++i) {
        const uint32_t off=kSm8650UfsBranches[i].cbcr;
        const uint32_t original=s.cbcr[i];
        if (!(original&1u)) return ufsFail(step,off,original,1u,1u,i+1);
        const uint32_t v=rd32(gUfsGccVa,off);
        if (!ufsCheck(step,off,v,original,3u,i+1)) return false;
        if (!(v&2u) && (v&on) && ((v>>28)&7u)!=2u)
            return ufsFail(step,off,v,0,on,i+1);
    }
    const uint32_t off=kSm8650UfsBranches[kUfsAhb].cbcr;
    const uint32_t ahb=rd32(gUfsGccVa,off);
    if (resume) gAhb.resume=ahb;
    return ufsCheck(step,off,ahb,3u,3u,kUfsAhb+1);
}

// Same retention witnesses as RootPower.h. Never restart a stopped list,
// rewrite DMA addresses or issue an EXIT into a reset controller.
bool ufsAutoWitness(bool resume) {
    auto &s=gUfsState;
    const UfsStep step=resume ? UfsAhbReady : UfsSave;
    if (!ufsAutoBus(resume)) return false;
    if (resume) gAhb.checks=2u;
    if (!ufsCheck(step,0x34u,rd32(gUfsHcVa,0x34u),1u,1u) ||
        !ufsCheck(step,0x60u,rd32(gUfsHcVa,0x60u),1u,1u)) return false;
    const uint32_t lo=rd32(gUfsHcVa,0x50u), hi=rd32(gUfsHcVa,0x54u);
    if (lo==~0u || !(lo|hi) || (resume && lo!=s.listLow))
        return ufsFail(step,0x50u,0,1,1);
    if (hi==~0u || (resume && hi!=s.listHigh))
        return ufsFail(step,0x54u,0,1,1);
    if (!resume) {
        s.listLow=lo; s.listHigh=hi;
        gAhb.checks=1u;
    } else {
        if (!ufsAutoBus(true)) return false;
        gAhb.checks=3u;
    }
    return true;
}

bool ufsBranchWrite(unsigned i, bool restore, bool mux) {
    if (i==kUfsAhb) { // Never enter the read-modify-write path for this shared clock.
        const uint32_t off=kSm8650UfsBranches[i].cbcr;
        const uint32_t v=rd32(gUfsGccVa,off);
        if (restore) gAhb.resume=v;
        return ufsCheck(restore ? UfsRestoreCbcr : UfsGateCbcr,off,v,gUfsState.cbcr[i],3u,i+1);
    }
    const auto &b=kSm8650UfsBranches[i];
    const uint32_t off=mux ? b.mux : b.cbcr;
    const uint32_t old=mux ? gUfsState.mux[i] : gUfsState.cbcr[i];
    const uint32_t mask=mux ? 3u : 1u;
    const uint32_t verify=mux || !b.mux ? 3u : 1u;
    const uint32_t want=restore ? old : ((old&~mask)|(mux ? 2u : 0u));
    const UfsStep step=mux ? (restore ? UfsRestoreMux : UfsGateMux)
                           : (restore ? UfsRestoreCbcr : UfsGateCbcr);
    const uint32_t val=rd32(gUfsGccVa,off);
    if (val==~0u || (!restore && ((val^old)&verify)))
        return ufsFail(step,off,val,old&verify,verify,i+1);
    auto &touched=mux ? gUfsState.touchedMux : gUfsState.touchedCbcr;
    if (restore && !(touched&(1u<<i)))
        return ufsCheck(step,off,val,want,verify,i+1); // observed only, never repair another voter
    if ((val^want)&mask) {
        if (!restore) touched|=1u<<i;
        wr32(gUfsGccVa,off,(val&~mask)|(want&mask));
    }
    if (!mux && (b.mux || (!restore && !(old&2u)))) spinUs(10u);
    return ufsCheck(step,off,rd32(gUfsGccVa,off),want,verify,i+1);
}

bool ufsGate() {
    spinUs(110u);
    wr32(gUfsHcVa,0xdcu,gUfsState.cfg&~kUfsRefBit);
    if (!ufsCheck(UfsRefOff,0xdcu,rd32(gUfsHcVa,0xdcu),0,kUfsRefBit)) return false;
    gUfsEvidence.state|=UfsRefDropped;
    for (unsigned i=0; i<kUfsBranchCount; ++i) {
        if (i==kUfsAhb) {
            if (!ufsBranchWrite(i,false,false)) return false;
            continue;
        }
        if (!(gUfsState.cbcr[i]&1u)) continue;
        if (kSm8650UfsBranches[i].mux && !ufsBranchWrite(i,false,true)) return false;
        if (!ufsBranchWrite(i,false,false)) return false;
        gUfsEvidence.state|=1u<<i;
    }
    gUfsEvidence.state|=UfsGated;
    return true;
}

int ufsUnpark() {
    if (!gUfsState.parked) return 1;
    if (!gUfsHcVa || (gUfsState.clksGated && !gUfsGccVa)) {
        ufsFail(UfsPrecheck,0,0,1,1);
        return -7;
    }
    auto &e=gUfsEvidence;
    if (gUfsState.clksGated) {
        gAhb.checks=0;
        bool clocksOk=true;
        for (unsigned i=kUfsBranchCount; i-- > 0u;) {
            bool ok=ufsBranchWrite(i,true,false);
            const auto &b=kSm8650UfsBranches[i];
            if (b.mux) {
                if (!ufsBranchWrite(i,true,true)) ok=false;
            } else if (b.cbcr!=0x024u && (gUfsState.cbcr[i]&3u)==1u && !ufsBranchOn(i,false)) ok=false;
            if (!ok) clocksOk=false;
            else if ((gUfsState.touchedCbcr|gUfsState.touchedMux)&(1u<<i)) e.state|=1u<<(8+i);
        }
        if (!clocksOk) return -7;
        spinUs(5u);
        // Both unwind passes must prove access anew. Voted HWCG tolerates
        // CLK_OFF only with a retained controller. Otherwise demand physical ON.
        if ((gUfsState.cbcr[kUfsAhb]&3u)==3u) {
            if (!ufsAutoWitness(true)) return -7;
        } else if (!ufsBranchOn(kUfsAhb,true)) return -7;
        e.state|=UfsAhbOk;
        gUfsState.clksGated=false;
        for (unsigned n=0; n<2; ++n) {
            wr32(gUfsHcVa,0xdcu,gUfsState.cfg);
            if (ufsCheck(UfsRefOn,0xdcu,rd32(gUfsHcVa,0xdcu),kUfsRefBit,kUfsRefBit)) {
                e.state|=UfsRefBack;
                break;
            }
            if (n) return -8;
            spinUs(10u);
        }
        spinUs(60u);
    }
    int rc=-1;
    for (unsigned attempt=0; attempt<3u; ++attempt) {
        rc=ufsHibernate(0x18u,1u<<5);
        if (rc!=-3 || e.exits>=3u) break;
        e.state|=UfsRetry;
        spinUs(1000u);
    }
    const bool controlsOk=ufsRestoreControls();
    const bool linkOk=ufsAfterHcs();
    if (rc) return rc;
    if (!linkOk) return -6;
    gUfsState.parked=false; // do not repeat a completed EXIT to fix unrelated registers
    return controlsOk ? 0 : -8;
}

bool ufsQueuesIdle() {
    return ufsCheck(UfsQueue,0x58u,rd32(gUfsHcVa,0x58u),0) &&
           ufsCheck(UfsQueue,0x78u,rd32(gUfsHcVa,0x78u),0);
}
int ufsPark(int mode) {
    auto &s=gUfsState;
    if (mode<=0 || !gUfsHcVa || (mode>=2 && !gUfsGccVa) || s.parked) {
        ufsFail(UfsPrecheck,0,s.parked ? 2u : 0u,1,~0u);
        return s.parked ? -10 : 1;
    }
    s.touchedCbcr=s.touchedMux=0;
    if (!ufsQueuesIdle()) return -11;
    if (!ufsCheck(UfsHcsBefore,0x30u,rd32(gUfsHcVa,0x30u),0xbu,0xbu)) return -12;
    s.cfg=rd32(gUfsHcVa,0xdcu);
    s.ie=rd32(gUfsHcVa,0x24u);
    s.ahit=rd32(gUfsHcVa,0x18u);
    if (!ufsCheck(UfsSave,0xdc,s.cfg,kUfsRefBit,mode>=2 ? kUfsRefBit : 0u) || !ufsCheck(UfsSave,0x24,s.ie,0,0) ||
        !ufsCheck(UfsSave,0x18,s.ahit,0,0) || (mode>=2 && !ufsClockSnapshot())) return -14;
    if (mode>=2 && (s.cbcr[kUfsAhb]&3u)==3u && !ufsAutoWitness(false)) return -14;
    wr32(gUfsHcVa,0x24u,0u);
    if (s.ahit) {
        wr32(gUfsHcVa,0x18u,0u);
        const uint64_t t0=qtimerTicks();
        while (rd32(gUfsHcVa,0x2700u)!=rd32(gUfsHcVa,0x270cu) &&
               qtimerTicks()-t0<19200ull*20ull) {}
        spinUs(50u);
    }
    const uint32_t head=s.ahit ? rd32(gUfsHcVa,0x2700u) : 0u;
    if (!ufsQueuesIdle() || !ufsCheck(UfsDisable,0x24u,rd32(gUfsHcVa,0x24u),0) ||
        !ufsCheck(UfsDisable,0x18u,rd32(gUfsHcVa,0x18u),0) ||
        (s.ahit && !ufsCheck(UfsQueue,0x2700u,head,rd32(gUfsHcVa,0x270cu)))) {
        gUfsEvidence.state|=UfsRollback;
        (void)ufsRestoreControls();
        return -13;
    }
    const int rc=ufsHibernate(0x17u,1u<<6);
    if (rc) {
        gUfsEvidence.state|=UfsRollback;
        // An accepted ENTER with a missing/invalid power event needs the
        // original single undo attempt. Never reissue an indeterminate UIC.
        if (rc<=-4 && !(gUfsEvidence.state&UfsFatalSeen) && ufsHibernate(0x18u,1u<<5)) gCycle.undo|=LpmLink;
        if (gUfsEvidence.state&(UfsUncertain|UfsFatalSeen)) gCycle.undo|=LpmLink;
        (void)ufsRestoreControls();
        if (!ufsAfterHcs()) gCycle.undo|=LpmLink;
        return rc;
    }
    s.parked=true;
    const bool gated=mode<2 || ufsGate();
    s.clksGated=mode>=2;
    if (!gated) {
        gUfsEvidence.state|=UfsRollback;
        // StorageParked has not been published; the caller cannot unwind us.
        gUfsUnparkRc=ufsUnpark();
        if (s.clksGated) gUfsUnparkRc=ufsUnpark();
        if (gUfsUnparkRc) gCycle.undo|=LpmLink;
        return -15;
    }
    return 0;
}

uint32_t gWaitSaved[4];
void tcsSetsOff() {
    if (!gRpmhReady || !gRscVa) return;
    const QcomRscLayout &l = gRscLayout;
    for (uint32_t t = kSleepSet; t < kWakeSet + kSetsEach; ++t) {
        wr32(gRscVa, kRscTcs + l.tcs_stride * t + l.cmd_enable, 0u);
    }
}

const SleepVoteTable &rpmhTemplate(unsigned tier) {
    if (gCycle.experiment) return experimentTable;
    return tier >= 3 ? gFullTable : (tier == 2 ? gBusTable : gDdrTable);
}

uint32_t tcsMask(unsigned count, unsigned set) {
    if (count <= kPerSet * set) return 0u;
    const unsigned n = count - kPerSet * set;
    return (1u << (n < kPerSet ? n : kPerSet)) - 1u;
}

struct MaskedRsc {
    unsigned get(unsigned offset) const { return rd32(gRscVa,kRscTcs+offset); }
    void put(unsigned offset,unsigned value) { wr32(gRscVa,kRscTcs+offset,value); }
    void delay() const { spinUs(10); }
};
static unsigned commandSlot(unsigned i,unsigned,bool) {
    // Match Linux rpmh.c / OnePlus piano_rpmh_plan_flush: keep identical
    // BCM-first, ARC-after slot order in both SLEEP and WAKE TCSes.
    return i;
}

static unsigned wakeMsgId(const SleepVoteTable &, unsigned, bool wake) {
    // Linux rpmh.c send_single: WAKE sets RESP_REQ on every command; SLEEP omits it.
    return wake ? (kMsgWrite | kMsgAnswer) : kMsgWrite;
}
static uint32_t wakeWaitMask(const SleepVoteTable &table, unsigned set) {
    // Linux rpmh-rsc.c & OnePlus v0.8.0: never write CMD_WAIT_FOR_CMPL (0x20)
    // on extended SLEEP/WAKE TCSes (keep 0); retain legacy grade 1..3 behavior.
    if (extended(gCycle.experiment)) return 0u;
    return tcsMask(table.count, set);
}

int rpmhVerifyPayload(const SleepVoteTable &table) {
    if (gArmedWake.seq != gCycle.seq || table.invalid || !table.count ||
        table.count > SleepVoteTable::kCap) return -18;
    const auto &l = gRscLayout;
    for (uint32_t i = 0; i < table.count; ++i) {
        for (uint32_t wake = 0; wake < 2; ++wake) {
            const unsigned slot=commandSlot(i,table.count,wake);
            const uint32_t tcs = (wake ? kWakeSet : kSleepSet) + (slot / kPerSet);
            const uint32_t cmd = kRscTcs + l.tcs_stride * tcs + l.cmd_stride * (slot % kPerSet);
            if (rd32(gRscVa, cmd + l.cmd_msgid) != wakeMsgId(table, i, wake != 0) ||
                rd32(gRscVa, cmd + l.cmd_addr) != table.v[i].addr ||
                rd32(gRscVa, cmd + l.cmd_data) != (wake ? gArmedWake.value[i] : table.v[i].sleepVal))
                return -19;
        }
    }
    ++gCycle.rscPayload;
    return 0;
}

// Recheck on every PSCI attempt against this cycle's frozen wake payload.
// Never resample active slots or rewrite a command during inline re-entry.
int rpmhVerifyArmed() {
    if (!gCycle.deadline || !rscWakeMatches(~0ULL)) return -20;
    if (!gCycle.tier) return gCycle.tables ? -17 : 0;
    if (!gCycle.tables) return -17;
    const auto &table = rpmhTemplate(gCycle.tier);
    const auto &l = gRscLayout;
    for (unsigned t = kSleepSet; t < kWakeSet + kSetsEach; ++t) {
        const auto at = kRscTcs + l.tcs_stride * t;
        const bool wake = t >= kWakeSet;
        const unsigned set = t - (wake ? kWakeSet : kSleepSet);
        const auto mask = tcsMask(table.count, set);
        const auto wmask = wake ? wakeWaitMask(table, set) : 0u;
        const auto j = t - kSleepSet;
        gCycle.rscEn[j] = rd32(gRscVa, at + l.cmd_enable);
        if (gCycle.rscEn[j] != mask) return -17;
        gCycle.rscWait[j] = rd32(gRscVa, at + l.wait_for_cmpl);
        if (gCycle.rscWait[j] != wmask) return -17;
    }
    const int rc = rpmhVerifyPayload(table);
    if (!rc) ++gCycle.rscArmed;
    return rc;
}

int tcsSetsWrite() {
    const auto &table = rpmhTemplate(gCycle.tier);
    const int rc = snapshotWakeVotes(table, gArmedWake);
    if (rc) return rc;
    if (extended(gCycle.experiment)) {
        const unsigned expectedCount = (gCycle.experiment==5 ? 14u :
            gCycle.experiment==4 ? 9u : 8u) - (gCycle.skipMm1 && gCycle.experiment!=kMm1Preview ? 1u : 0u);
        if (gRscLayout.cmd_stride!=24 || table.count!=expectedCount) return -18;
        for (unsigned i=0;i<table.count;++i) {
            const auto &v=table.v[i];
            if ((gCycle.rscClear&(1u<<i)) ||
                !TbExp::samePayload(v.addr,gArmedWake.value[i],v.wakeVal)) {
                gCycle.expError=ActiveConflict;
                return -18;
            }
            // ACTIVE may have been committed alone. Only use this table's
            // group boundaries after checking all payload bits.
            gArmedWake.value[i]=v.wakeVal;
        }
    } else if (gCycle.experiment) {
        // No foreign clear or conflicting ACTIVE level may replace the
        // independently checked WAKE values. Do not edit ACTIVE itself.
        for (unsigned i=3;i<table.count;++i) {
            if ((gCycle.rscClear&(1u<<i)) || gArmedWake.value[i]!=table.v[i].wakeVal) {
                gCycle.expError=ActiveConflict;
                return -18;
            }
        }
    }
    const QcomRscLayout &l = gRscLayout;
    for (unsigned t=kSleepSet;t<kWakeSet+kSetsEach;++t) {
        const auto at=kRscTcs+l.tcs_stride*t;
        if (rd32(gRscVa,at+l.cmd_enable) || rd32(gRscVa,at+l.status)!=1u) return -16;
        gWaitSaved[t-kSleepSet]=rd32(gRscVa,at+l.wait_for_cmpl);
        if (gWaitSaved[t-kSleepSet] >> kPerSet) return -16;
    }
    if (gCycle.experiment==5) {
        SleepVoteTable confirm{};
        MaskedRsc io;
        auto &p=gCycle.wakeProof;
        if (!TbExp::confirmPlan(confirm,5,gCycle.expVotes) ||
            (p.rc=TbRscWake::replay(io,l,confirm,p.preflight,p))!=0) {
            if (p.cleanup) gCycle.undo|=LpmVotes;
            gCycle.expError=ActiveProof;
            return -21;
        }
    }
    gCycle.tables=true;
    for (uint32_t t = kSleepSet; t < kWakeSet + kSetsEach; ++t) {
        wr32(gRscVa, kRscTcs + l.tcs_stride * t + l.wait_for_cmpl, 0u);
    }
    for (uint32_t i = 0u; i < table.count; ++i) {
        for (uint32_t wake = 0u; wake < 2u; ++wake) {
            const unsigned slot=commandSlot(i,table.count,wake);
            const uint32_t tcs = (wake ? kWakeSet : kSleepSet) + (slot / kPerSet);
            const uint32_t cmd = kRscTcs + l.tcs_stride * tcs + l.cmd_stride * (slot % kPerSet);
            wr32(gRscVa, cmd + l.cmd_msgid, wakeMsgId(table, i, wake != 0));
            wr32(gRscVa, cmd + l.cmd_addr, table.v[i].addr);
            wr32(gRscVa, cmd + l.cmd_data, wake ? gArmedWake.value[i] : table.v[i].sleepVal);
        }
    }
    // Read back both complete payloads before enabling either set. A mask
    // alone cannot detect a lost command write or a stale wake address.
    if (const int error = rpmhVerifyPayload(table)) return error;
    for (uint32_t t = 0u; t < kSetsEach; ++t) {
        const uint32_t mask = tcsMask(table.count, t);
        const uint32_t wmask = wakeWaitMask(table, t);
        wr32(gRscVa, kRscTcs + l.tcs_stride * (kWakeSet + t) + l.wait_for_cmpl, wmask);
        const auto w=kRscTcs+l.tcs_stride*(kWakeSet+t);
        if (extended(gCycle.experiment)) {
            wr32(gRscVa,w+l.cmd_enable,mask);
            if (rd32(gRscVa,w+l.wait_for_cmpl)!=wmask || rd32(gRscVa,w+l.cmd_enable)!=mask) return -17;
        }
        wr32(gRscVa, kRscTcs + l.tcs_stride * (kSleepSet + t) + l.cmd_enable, mask);
        if (!extended(gCycle.experiment))
            wr32(gRscVa, kRscTcs + l.tcs_stride * (kWakeSet + t) + l.cmd_enable, mask);
    }
    if (const int error = rpmhVerifyArmed()) return error;
#ifdef TB710FU_RPMH_TRACE
    tb710fu_rpmh_armed(gCycle.seq,table.v,gArmedWake.value,gArmedWake.mask,table.count);
#endif
    gCycle.applied=gCycle.experiment!=0;
    gWakeKnownCount = gArmedWake.known;
    gWakeTemplateCount = table.count - gArmedWake.known;
    return static_cast<int>(table.count);
}

// Only blocking callers enter this guard. Serialize control writers and the
// short cycle snapshot with Prepare, never with a masked callback. In
// particular a concurrent diagnostic read cannot consume a sleep notice.
IOLock *gControlLock;
struct ControlLock {
    IOLock *lock;
    ControlLock() : lock(__atomic_load_n(&gControlLock,__ATOMIC_ACQUIRE)) {
        if (lock) IOLockLock(lock);
    }
    void release() { if (lock) { IOLockUnlock(lock); lock=nullptr; } }
    ~ControlLock() { release(); }
};

// A trial overrides the running default for exactly one PM notification.
// The low 5 digits contain seconds. A plain depth selection is not a trial.
constexpr unsigned kUnit = 100000u;
constexpr uint64_t kLifetime = 60ull * 19200000ull;
unsigned gDefaultDepth=3, gNotice, gForNotice, gTicket;
unsigned gSkipMm1;
uint64_t gIssued;
unsigned gExperiment, gConfirmedSeq;
// The three fields belong to the same timed ticket as the RPMh grade.
// Only the blocking owner edits them. Wi-Fi's interest may run first.
enum Device : unsigned { UsbC=1, GpuA=2, WifiB=4 };
enum DeviceError : unsigned { DevicePolicy=1, Detached, PhyPark, PhyLost, WifiAck, OobMap, OobSeal,
                              OobLost, DeviceUndo };
unsigned gDevices, gBClaim, gFinishDevices, gBusInterest, gRestartSeq, gGpuMode;
struct DeviceProof {
    unsigned singles, lastSeq, lastCode, lastGrade, lastGpu, baselineAfter;
    unsigned pendingSeq, pendingCode, pendingGrade, pendingGpu;
} proofs{};
static unsigned wifiLevel(unsigned parts) { return parts>>2; }
static unsigned unitMask(unsigned parts) {
    const unsigned b=wifiLevel(parts);
    return (parts&3u) | (b ? (1u<<(b+1)) : 0u);
}
static bool singleDevice(unsigned parts) {
    const unsigned m=unitMask(parts);
    return m && !(m&(m-1));
}
uint64_t gConfirmedAt;
unsigned defaultDepth() { return __atomic_load_n(&gDefaultDepth,__ATOMIC_ACQUIRE); }

unsigned pending(unsigned epoch) {
    const unsigned code = __atomic_load_n(&gTicket, __ATOMIC_ACQUIRE);
    if (!code || __atomic_load_n(&gForNotice, __ATOMIC_RELAXED) != epoch) return 0;
    const uint64_t issued = __atomic_load_n(&gIssued, __ATOMIC_RELAXED);
    return qtimerTicks()-issued < kLifetime ? code : 0;
}

unsigned nextNotice() { return __atomic_load_n(&gNotice, __ATOMIC_ACQUIRE); }

void stage(unsigned code, unsigned epoch) {
    __atomic_store_n(&gTicket, 0u, __ATOMIC_RELEASE);
    gDevices=gGpuMode=0;
    __atomic_store_n(&gBusInterest,0u,__ATOMIC_RELEASE);
    __atomic_store_n(&gBClaim,0u,__ATOMIC_RELEASE);
    gExperiment=gConfirmedSeq=0;
    if (!code) return;
    __atomic_store_n(&gIssued, qtimerTicks(), __ATOMIC_RELAXED);
    __atomic_store_n(&gForNotice, epoch, __ATOMIC_RELAXED);
    __atomic_store_n(&gTicket, code, __ATOMIC_RELEASE);
}

// DWC3 starts asynchronously after the blocking resume releases CDC.
// Do not rebook through an unfinished restart or lose a late fatal result.
static bool checkRestart() {
    if (!gRestartSeq) return true;
    const int state=tb710fu_cdc_phy_restarted(gRestartSeq);
    if (state<0) {
        gPoison|=LpmUsbRestore;
        proofs={};
    }
    if (state!=1) return false;
    gRestartSeq=0;
    return true;
}
static bool gpuPoisoned() {
    return tb710fu_a750_slumber_poisoned && tb710fu_a750_slumber_poisoned()!=0;
}
int recoveryFaults() {
    return (tb710fu_lpm_display_fault() ? 1 : 0) |
           (tb710fu_audio_sleep_fault() ? 2 : 0) |
           (tb710fu_wifi_sleep_fault && tb710fu_wifi_sleep_fault() ? 4 : 0) |
           (gpuPoisoned() ? 8 : 0);
}

static bool wifiDrillBusy() {
    return tb710fu_wifi_b_busy && tb710fu_wifi_b_busy()!=0;
}
enum class Control { Trial, Depth, Timer };
int editTrial(struct sysctl_oid *oid, struct sysctl_req *req, Control which) {
    const unsigned epoch=nextNotice(), prior=pending(epoch), policy=defaultDepth();
    int val = int(which == Control::Depth ? (prior ? prior/kUnit : policy) :
                  which == Control::Timer ? prior%kUnit : prior);
    const int err = sysctl_handle_int(oid, &val, 0, req);
    if (err || !req->newptr) return err;
    if (val < 0) return EINVAL;
    ControlLock guard;
    if (!guard.lock) return ENODEV;
    LpmExclusive edit;
    if (!edit.owns || epoch!=nextNotice() || prior!=pending(epoch) || policy!=defaultDepth() ||
        (gBClaim && (prior || val)) || (val && wifiDrillBusy())) return EBUSY;
    if (which == Control::Depth) {
        if (val > 3) return EINVAL;
        if (prior && val) return EBUSY;
        if (!val) stage(0,epoch); // explicit WFI also cancels any outstanding trial
        __atomic_store_n(&gDefaultDepth,unsigned(val),__ATOMIC_RELEASE);
        return 0;
    }
    if (!val) { stage(0,epoch); return 0; }
    if (prior) return EBUSY;
    unsigned code=unsigned(val);
    if (which == Control::Timer) {
        if (code>86400) return EINVAL;
        code+=policy*kUnit;
    }
    if (code/kUnit > 3 || !(code%kUnit) || code%kUnit > 86400) return EINVAL;
    if (code/kUnit) {
        if (!checkRestart() || gPoison || recoveryFaults() || !tb710fu_lpm_cover_open() ||
            gSleepWakeIrq!=1 || !gPmicArmed || gPmicStorm ||
            __atomic_load_n(&gAlarmState,__ATOMIC_ACQUIRE)!=FreeAlarm) return EBUSY;
    }
    stage(code,epoch);
    return 0;
}

int trialSysctl(struct sysctl_oid *oid, void *, int, struct sysctl_req *req) {
    return editTrial(oid, req, Control::Trial);
}

int sleepDepthSysctl(struct sysctl_oid *oid, void *, int, struct sysctl_req *req) {
    return editTrial(oid, req, Control::Depth);
}

int sleepWakeAfterSysctl(struct sysctl_oid *oid, void *, int, struct sysctl_req *req) {
    return editTrial(oid, req, Control::Timer);
}

void disarm() {
    (void)armcpu_sleep_wake_after(1,0u);
    (void)armcpu_sleep_psci_control(1,0u);
    __atomic_store_n(&gSleepDepth, 0, __ATOMIC_RELEASE);
}

// These are software handshakes, not claims that a power domain collapsed.
// Sample all of them, preserving simultaneous blockers as well as first veto.
enum Peer : unsigned {
    LidOpen=1, DisplayStopped=2, GpuParked=4, AudioParked=8, CpuVoted=16,
    CoresOff=32, PowerRouted=64, AlarmVerified=128, StorageParked=256,
    OsiEnabled=512, AdspRest=1024, TcsWritten=2048
};
constexpr unsigned kDrivers=LidOpen|DisplayStopped|GpuParked|AudioParked|CpuVoted;
unsigned driverReadiness(bool preparing=false) {
    unsigned state=0;
    if (tb710fu_lpm_cover_open()) state|=LidOpen;
    if (tb710fu_gop_sleep_prepared() && !tb710fu_lpm_display_fault()) state|=DisplayStopped;
    if (preparing ? tb710fu_a750_sleep_prepared() :
        (gCycle.gpuMode ? (gCycle.gpuAttempt &&
            tb710fu_a750_slumber_ready(gCycle.seq,gCycle.gpuMode)==1) :
            tb710fu_a750_sleep_ready())) state|=GpuParked;
    if (tb710fu_audio_sleep_ready() && !tb710fu_audio_sleep_fault()) state|=AudioParked;
    if (tb710fu_cpu_sleep_votes_ready()) state|=CpuVoted;
    return state;
}
// Sleep interest callbacks have no specified relative order. A pending
// one-shot can still be consumed after Prepare. Require its ACK at masked
// entry and on every subsequent attempt, never before the callback can run.
unsigned driverVeto(unsigned state, bool final=true) {
    if (!(state&LidOpen)) return LpmLid;
    if (!(state&DisplayStopped)) return LpmDisplay;
    if (!(state&GpuParked) || gpuPoisoned()) return LpmGpu;
    if (!(state&AudioParked)) return LpmAudio;
    if (!(state&CpuVoted)) return LpmCpuVote;
    if ((tb710fu_wifi_sleep_fault && tb710fu_wifi_sleep_fault()) ||
        (final && tb710fu_wifi_sleep_ready && !tb710fu_wifi_sleep_ready())) return LpmWifi;
    return 0;
}
// Bind the selector to an existing timed E3 ticket. It cannot survive a
// cancellation, be copied to the next notification or change the default.
// Wi-Fi may acknowledge after the input notifier has finished. Promote a
// completed round only under the control lock, never on a diagnostic read.
static bool resultReady(unsigned seq,unsigned code) {
    unsigned b=wifiLevel(code);
    return (!(code&UsbC) || (tb710fu_cdc_phy_restarted && tb710fu_cdc_phy_restarted(seq)==1)) &&
        (!b || (tb710fu_wifi_b_result && tb710fu_wifi_b_result(seq,b)==1));
}
static void settleDevices() {
    if (!proofs.pendingSeq || !resultReady(proofs.pendingSeq,proofs.pendingCode)) return;
    proofs.lastSeq=proofs.pendingSeq;
    proofs.lastCode=proofs.pendingCode;
    proofs.lastGrade=proofs.pendingGrade;
    proofs.lastGpu=proofs.pendingGpu;
    if (!proofs.lastGpu && !proofs.lastGrade && singleDevice(proofs.lastCode))
        proofs.singles|=unitMask(proofs.lastCode);
    proofs.pendingSeq=0;
}
static bool qualified(unsigned parts) {
    return parts && (proofs.singles&unitMask(parts))==unitMask(parts);
}
static bool busAllowed(unsigned level) {
    if (level<=1) return true;
    return level<=3 && (proofs.singles&unitMask((level-1u)*WifiB)) &&
        tb710fu_wifi_b_qualified && tb710fu_wifi_b_qualified(level)==1;
}
static bool devicePolicy(unsigned code,unsigned parts,unsigned grade) {
    if (!parts || parts>15 || grade>kMm1Preview || (code!=300060 && code!=301800) ||
        defaultDepth()!=3 || gSleepRpmhMode!=1 || gSleepUfsMode!=2 ||
        gSleepWakeIrq!=1 || !gPmicArmed || gPmicStorm || gPoison || recoveryFaults() ||
        !tb710fu_lpm_cover_open() || !(history.passed&1)) return false;
    if ((parts&UsbC) && (!tb710fu_cdc_phy_park || !tb710fu_cdc_phy_ready ||
                          !tb710fu_cdc_phy_restore || !tb710fu_cdc_phy_restarted)) return false;
    if ((parts&GpuA) && (!tb710fu_a750_oob_prepare || !tb710fu_a750_oob_ready ||
                          !tb710fu_a750_oob_finish)) return false;
    const unsigned b=wifiLevel(parts);
    if (b && (!tb710fu_wifi_b_ready || !tb710fu_wifi_b_result)) return false;
    if (!busAllowed(b)) return false;
    if ((!singleDevice(parts) || grade) && !qualified(parts)) return false;
    return code==300060 || (proofs.lastSeq && proofs.lastCode==parts && proofs.lastGrade==grade);
}

static int deviceSysctl(struct sysctl_oid *oid,void *,int which,struct sysctl_req *req) {
    const unsigned field=unsigned(which), mask=field==WifiB ? 3u : 1u;
    unsigned prior,epoch,selected,mode;
    uint64_t issued;
    {
        ControlLock guard;
        if (!guard.lock) return ENODEV;
        epoch=nextNotice(); prior=pending(epoch); selected=gDevices; mode=gGpuMode;
        issued=__atomic_load_n(&gIssued,__ATOMIC_RELAXED);
    }
    int value=prior ? int((selected/field)&mask) : 0;
    const int err=sysctl_handle_int(oid,&value,0,req);
    if (err || !req->newptr) return err;
    if (value<0 || unsigned(value)>mask) return EINVAL;
    ControlLock guard;
    if (!guard.lock) return ENODEV;
    LpmExclusive edit;
    if (!edit.owns || epoch!=nextNotice() || prior!=pending(epoch) || selected!=gDevices || mode!=gGpuMode ||
        issued!=__atomic_load_n(&gIssued,__ATOMIC_RELAXED) || gBClaim || gExperiment) return EBUSY;
    const unsigned next=(selected&~(field*mask)) | (unsigned(value)*field);
    if (mode && (next&GpuA)) return EBUSY; // A1 and A2/A3 own the same OOB channel.
    if (value) {
        settleDevices();
        // A long combination is built one field at a time. Its final shape
        // must have passed a short run before it can be consumed.
        if (!prior || (prior!=300060 && prior!=301800) || !devicePolicy(300060,next,0) ||
            (prior==301800 && (!proofs.lastSeq || (next&3u&~proofs.lastCode) ||
             (wifiLevel(next) && wifiLevel(next)!=wifiLevel(proofs.lastCode))))) return EBUSY;
    }
    gConfirmedSeq=0;
    gDevices=next;
    __atomic_store_n(&gBusInterest,wifiLevel(next),__ATOMIC_RELEASE);
    return 0;
}

// The driver accepts a pulse, owns the test until its worker completes and
// publishes a separate immutable report. Never wait on HFI under ControlLock.
static int slumberTestSysctl(struct sysctl_oid *oid,void *,int,struct sysctl_req *req) {
    const unsigned epoch=nextNotice();
    int value=0;
    const int err=sysctl_handle_int(oid,&value,0,req);
    if (err || !req->newptr) return err;
    if (value<0 || value>4) return EINVAL;
    if (!tb710fu_a750_slumber_test || !tb710fu_a750_slumber_status) return ENODEV;
    ControlLock guard;
    if (!guard.lock) return ENODEV;
    LpmExclusive edit;
    if (!edit.owns || epoch!=nextNotice() || gBClaim ||
        __atomic_load_n(&gTicket,__ATOMIC_ACQUIRE)) return EBUSY;
    if (value && (wifiDrillBusy() || !checkRestart() || gPoison || recoveryFaults() ||
                  !tb710fu_lpm_cover_open())) return EBUSY;
    return tb710fu_a750_slumber_test(unsigned(value))==1 ? 0 : EBUSY;
}

// Awake PCIe drills never consume a PM ticket. Use the same edit lock as
// awake GPU tests. A successful drill cannot mint a sleep receipt.
static int wifiTestSysctl(struct sysctl_oid *oid,void *,int,struct sysctl_req *req) {
    const unsigned epoch=nextNotice();
    int value=0;
    const int err=sysctl_handle_int(oid,&value,0,req);
    if (err || !req->newptr) return err;
    if (value<0 || value>4) return EINVAL;
    if (!tb710fu_wifi_b_test || !tb710fu_wifi_b_busy || !tb710fu_a750_slumber_busy) return ENODEV;
    ControlLock guard;
    if (!guard.lock) return ENODEV;
    LpmExclusive edit;
    if (!edit.owns || epoch!=nextNotice()) return EBUSY;
    if (value) {
        if (gBClaim || gGpuMode || gDevices || gExperiment || gPoison || !checkRestart() ||
            __atomic_load_n(&gTicket,__ATOMIC_ACQUIRE) || tb710fu_a750_slumber_busy() ||
            wifiDrillBusy() || recoveryFaults() || !tb710fu_lpm_cover_open()) return EBUSY;
        settleDevices();
        if (!(proofs.singles&unitMask((value<3 ? 1u : 2u)*WifiB))) return EBUSY;
    }
    return tb710fu_wifi_b_test(unsigned(value))==1 ? 0 : EBUSY;
}

static int slumberStatusSysctl(struct sysctl_oid *,void *,int,struct sysctl_req *req) {
    if (req->newptr) return EPERM;
    if (!tb710fu_a750_slumber_status) return ENODEV;
    char buf[2048]{};
    const int n=tb710fu_a750_slumber_status(buf,sizeof(buf));
    if (n<=0) return EBUSY;
    if (unsigned(n)>=sizeof(buf)) return EOVERFLOW;
    buf[n]=0;
    return SYSCTL_OUT(req,buf,unsigned(n)+1);
}

// A2 and A3 are separate from the PL389 A1 bit. Their proof is a boot-local
// sequence of awake tests, not an A1 receipt or a previous RPMh grade.
static bool slumberPolicy(unsigned code,unsigned parts,unsigned mode) {
    return mode && mode<=2 && !(parts&GpuA) && busAllowed(wifiLevel(parts)) &&
        (code==300060 || code==301800) && defaultDepth()==3 &&
        gSleepRpmhMode==1 && gSleepUfsMode==2 && gSleepWakeIrq==1 &&
        gPmicArmed && !gPmicStorm && !gPoison && !recoveryFaults() &&
        tb710fu_lpm_cover_open() && tb710fu_a750_slumber_prepare &&
        tb710fu_a750_slumber_ready && tb710fu_a750_slumber_restored &&
        tb710fu_a750_slumber_qualified && tb710fu_a750_slumber_qualified(mode)==1;
}

static int gpuModeSysctl(struct sysctl_oid *oid,void *,int,struct sysctl_req *req) {
    unsigned epoch,prior,parts,selected;
    uint64_t issued;
    {
        ControlLock guard;
        if (!guard.lock) return ENODEV;
        epoch=nextNotice(); prior=pending(epoch); parts=gDevices; selected=gGpuMode;
        issued=__atomic_load_n(&gIssued,__ATOMIC_RELAXED);
    }
    int value=prior ? int(selected) : 0;
    const int err=sysctl_handle_int(oid,&value,0,req);
    if (err || !req->newptr) return err;
    if (value<0 || value>2) return EINVAL;
    ControlLock guard;
    if (!guard.lock) return ENODEV;
    LpmExclusive edit;
    if (!edit.owns || epoch!=nextNotice() || prior!=pending(epoch) || selected!=gGpuMode ||
        parts!=gDevices || issued!=__atomic_load_n(&gIssued,__ATOMIC_RELAXED) ||
        gBClaim || gExperiment) return EBUSY;
    if (value) {
        settleDevices();
        if (!slumberPolicy(prior,parts,unsigned(value)) ||
            (prior==301800 && (!proofs.lastSeq || proofs.lastGpu!=unsigned(value)))) return EBUSY;
    }
    gConfirmedSeq=0;
    gGpuMode=unsigned(value);
    return 0;
}

// Build a long trial one selector at a time, then require the exact short
// profile at consumption, including mode 0. No A2 proof can authorize A3.
static bool gpuProfile(unsigned code,unsigned parts,unsigned grade,unsigned mode) {
    if (mode && !slumberPolicy(code,parts,mode)) return false;
    return code!=301800 || (!parts && !mode) ||
        (proofs.lastSeq && proofs.lastGpu==mode && proofs.lastCode==parts && proofs.lastGrade==grade);
}

// General sleep interests are unordered. If Wi-Fi gets here first it
// reserves the current ticket; it cannot replay it in a later notification.
extern "C" unsigned tb710fu_lpm_b_request(unsigned *seq) {
    if (!seq) return 0;
    *seq=0;
    if (!__atomic_load_n(&gBusInterest,__ATOMIC_ACQUIRE)) return 0;
    ControlLock guard;
    if (!guard.lock) return 0;
    const unsigned phase=__atomic_load_n(&gPhase,__ATOMIC_ACQUIRE);
    if (phase==LpmPrepared && !gCycle.veto && gCycle.depth==3 && wifiLevel(gCycle.devices)) {
        *seq=gCycle.seq;
        return wifiLevel(gCycle.devices);
    }
    const unsigned code=pending(nextNotice());
    if (phase!=LpmIdle || !wifiLevel(gDevices) || gBClaim || !code ||
        !devicePolicy(code,gDevices,gExperiment) || !gpuProfile(code,gDevices,gExperiment,gGpuMode) ||
        gCycle.seq==UINT32_MAX) return 0;
    *seq=gCycle.seq+1;
    __atomic_store_n(&gBClaim,*seq,__ATOMIC_RELEASE);
    return wifiLevel(gDevices);
}

// Fresh, same-profile proof. Never infer an extended test from a previous
// boot or from an armed but unexecuted selector. Preview is a distinct
// operation: setting 4 always means nine votes.
static bool extendedProof(unsigned code,unsigned level,unsigned parts,unsigned mode) {
    const auto &c=gCycle;
    if (!extended(level) || (code!=300060 && code!=301800) ||
        !c.seq || !c.ok || c.veto || c.undo || c.expError || c.deviceError ||
        !c.applied || c.seconds!=60 || c.devices!=parts || c.gpuMode!=mode) return false;
    const unsigned previous=code==301800 ? level :
        level==5 ? 4u : level==4 ? (gSkipMm1 ? 3u : kMm1Preview) : 3u;
    if (c.experiment!=previous && c.experiment!=level) return false;
    if (parts || mode) return proofs.lastSeq==c.seq && proofs.lastGrade==c.experiment &&
        proofs.lastCode==parts && proofs.lastGpu==mode;
    return (history.passed&(1u<<c.experiment))!=0;
}

bool experimentPolicy(unsigned code,unsigned grade,unsigned parts=0) {
    if (parts) return devicePolicy(code,parts,grade);
    return code/kUnit==3 && defaultDepth()==3 && gSleepRpmhMode==1 && gSleepUfsMode==2 &&
           gSleepWakeIrq==1 && gPmicArmed && !gPmicStorm && !gPoison && !recoveryFaults() &&
           tb710fu_lpm_cover_open() && (extended(grade) ?
            (code==300060 || code==301800) : history.allow(grade,code%kUnit));
}

constexpr uint64_t kConsentTicks=15ull*19200000ull;
bool confirmed() {
    return gConfirmedSeq && gConfirmedSeq==gCycle.seq && qtimerTicks()-gConfirmedAt<kConsentTicks;
}

void reviewDelayed();
int expSysctl(struct sysctl_oid *oid, void *, int control, struct sysctl_req *req) {
    if (control==3) {
        int val=int(gSkipMm1);
        const int err=sysctl_handle_int(oid,&val,0,req);
        if (err || !req->newptr) return err;
        if (val<0 || val>1) return EINVAL;
        ControlLock guard;
        if (!guard.lock) return ENODEV;
        LpmExclusive edit;
        if (!edit.owns) return EBUSY;
        gSkipMm1=unsigned(val);
        return 0;
    }
    const bool confirm=control==1, preview=control==2;
    unsigned epoch, prior, selected, parts, mode;
    uint64_t issued;
    int value;
    {
        ControlLock guard;
        if (!guard.lock) return ENODEV;
        LpmExclusive view;
        if (!view.owns) return EBUSY;
        epoch=nextNotice(); prior=pending(epoch); selected=gExperiment; parts=gDevices; mode=gGpuMode;
        issued=__atomic_load_n(&gIssued,__ATOMIC_RELAXED);
        value=!prior ? 0 : int(confirm ? (confirmed() ? gConfirmedSeq : 0u) :
            preview ? unsigned(selected==kMm1Preview) : selected==kMm1Preview ? 0u : selected);
    }
    const int err=sysctl_handle_int(oid,&value,0,req);
    if (err || !req->newptr) return err;
    if (value<0 || (!confirm && value>(preview ? 1 : 5))) return EINVAL;
    ControlLock guard;
    if (!guard.lock) return ENODEV;
    LpmExclusive edit;
    if (!edit.owns || epoch!=nextNotice() || prior!=pending(epoch) || selected!=gExperiment ||
        parts!=gDevices || mode!=gGpuMode || gBClaim ||
        issued!=__atomic_load_n(&gIssued,__ATOMIC_RELAXED)) return EBUSY;
    if (!value) {
        if (confirm ? gExperiment>=3 : !preview || gExperiment==kMm1Preview) gExperiment=0;
        gConfirmedSeq=0;
        return 0;
    }
    const unsigned level=confirm ? (extended(gCycle.experiment) ? gCycle.experiment : 3u) :
        preview ? kMm1Preview : unsigned(value);
    if (parts || mode) settleDevices();
    if (level==3 && !selected && prior && !parts) reviewDelayed();
    if (selected || !experimentPolicy(prior,level,parts) || !gpuProfile(prior,parts,level,mode)) return EBUSY;
    if (confirm) {
        // A separate, explicit write of the just reviewed sequence, not a
        // persistent permission bit. The operator must be present.
        // A paired 30-minute baseline can immediately follow the short
        // joint run. Require its exact sequence and matching prior profile.
        const bool reviewed=parts ? (qualified(parts) && (proofs.lastSeq==gCycle.seq ||
            (prior==301800 && proofs.baselineAfter==gCycle.seq && proofs.lastGrade==3 &&
             proofs.lastCode==parts))) :
            (gCycle.experiment==2 || (gCycle.experiment>=3 && gCycle.applied && gCycle.seconds==60));
        if (unsigned(value)!=gCycle.seq || !reviewed || !gCycle.ok ||
            gCycle.veto || gCycle.undo || gCycle.expError || gCycle.deviceError ||
            (!parts && !gCycle.applied)) return EINVAL;
        gConfirmedAt=qtimerTicks(); gConfirmedSeq=gCycle.seq;
        return 0;
    }
    if (level>=3 && !confirmed()) return EPERM;
    if (extended(level) && !extendedProof(prior,level,parts,mode)) return EBUSY;
    gConfirmedSeq=0;
    gExperiment=level;
    return 0;
}

void releaseGpu(Cycle &c) {
    if (c.gpuHeld) {
        if (!tb710fu_a750_exp_release(c.seq)) {
            if (c.experiment && !c.expError) c.expError=GpuSeal;
            if (c.devices&GpuA) { c.deviceError=DeviceUndo; c.undo|=LpmGpuRestore; }
        } else if (c.devices&GpuA) c.deviceDone|=GpuA;
        c.gpuHeld=false;
    }
}
void releaseExperiment(Cycle &c) {
    if (c.expError==WakeProof && c.experiment==5u) return;
    releaseGpu(c);
    if (c.irisHeld) {
        c.irisState=tb710fu_lpm_iris_status();
        tb710fu_lpm_iris_release();
        c.irisHeld=false;
    }
    if (c.mmHeld) { tb710fu_lpm_mm_release(); c.mmHeld=false; }
}

bool expFail(Cycle &c,unsigned why) {
    if (!c.expError) c.expError=why;
    return false;
}

bool beginExperiment(Cycle &c) {
    if (!experimentPolicy(c.requested,c.experiment,c.devices)) return expFail(c,WrongPolicy);
    if (!tb710fu_lpm_unplugged()) return expFail(c,Cable);
    if (c.experiment>=2) {
        if (!tb710fu_lpm_mm_hold || !tb710fu_lpm_mm_idle || !tb710fu_lpm_mm_release ||
            !tb710fu_lpm_mm_hold()) return expFail(c,Multimedia);
        c.mmHeld=true;
    }
    if (extended(c.experiment)) {
        if (!tb710fu_lpm_iris_hold || !tb710fu_lpm_iris_idle || !tb710fu_lpm_iris_release ||
            !tb710fu_lpm_iris_status || !tb710fu_lpm_iris_hold(c.experiment!=kMm1Preview)) {
            if (tb710fu_lpm_iris_status) c.irisState=tb710fu_lpm_iris_status();
            return expFail(c,Multimedia);
        }
        c.irisHeld=true;
        c.irisState=tb710fu_lpm_iris_status();
    }
    return true;
}

// At entry the secondary CPUs are off. Revalidate the cable epoch, MM
// reservation, checked ledger and submission seal before every PSCI call.
bool expCheck(Cycle &c,bool frozen) {
    if (c.depth!=3 || c.tier!=1 || c.ufs!=2 || !c.armed) return expFail(c,WrongPolicy);
    if (!tb710fu_lpm_unplugged()) return expFail(c,Cable);
    if (c.experiment>=2 && (!c.mmHeld || !tb710fu_lpm_mm_idle())) return expFail(c,Multimedia);
    if (extended(c.experiment) && (!c.irisHeld || !tb710fu_lpm_iris_idle())) return expFail(c,Multimedia);
    if (!frozen) return true;
    if (!gUfsState.parked || gUfsParkRc || !(c.ready&AdspRest)) return expFail(c,Hardware);
    const unsigned current=subsAwakeMask();
    if (!(c.known&2u) || (current&2u)) return expFail(c,Hardware);
    TbExp::Votes live{};
    if (!tb710fu_rpmh_exp_votes(c.seq,c.experiment,&live) || !(c.expVotes==live))
        return expFail(c,Provenance);
    if (c.experiment>=3) {
        unsigned cx=0,mx=0;
        // A2/A3 retain the worker's submission gate across the entire
        // masked interval. Never reacquire GPU_SET from a powered-off GMU.
        const bool ready=c.gpuMode ?
            (c.gpuAttempt && tb710fu_a750_slumber_ready(c.seq,c.gpuMode)==1 &&
             tb710fu_a750_boot_rails(&cx,&mx)) :
            (c.gpuHeld && tb710fu_a750_exp_ready(c.seq,&cx,&mx));
        if (!ready || cx!=live.cx || mx!=live.mx)
            return expFail(c,GpuSeal);
    }
    return true;
}

bool freezeExperiment(Cycle &c) {
    if (!tb710fu_rpmh_exp_votes(c.seq,c.experiment,&c.expVotes) ||
        !TbExp::extend(experimentTable,gDdrTable,c.experiment,c.expVotes,c.skipMm1)) return expFail(c,Provenance);
    if (c.experiment>=3 && !c.gpuMode && !c.gpuHeld) {
        if (!tb710fu_a750_exp_seal(c.seq)) return expFail(c,GpuSeal);
        c.gpuHeld=true;
    }
    return expCheck(c,true);
}

// All mapping, PHY transitions and cleanup are in schedulable contexts.
// The masked path below consumes only frozen per-generation ownership.
static bool deviceFail(Cycle &c,unsigned why) {
    if (!c.deviceError) c.deviceError=why;
    return false;
}

static void finishDevices(Cycle &c) {
    if (c.oobBound) {
        if (tb710fu_a750_oob_finish(c.seq)!=1) c.undo|=LpmGpuRestore;
        c.oobBound=false;
    }
    if (c.phyHeld) {
        if (tb710fu_cdc_phy_restore(c.seq)!=1) c.undo|=LpmUsbRestore;
        else { c.deviceDone|=UsbC; gRestartSeq=c.seq; }
        c.phyHeld=false;
    }
    if (c.undo&(LpmGpuRestore|LpmUsbRestore)) {
        c.ok=false;
        deviceFail(c,DeviceUndo);
        gPoison|=c.undo;
    }
    __atomic_store_n(&gFinishDevices,0u,__ATOMIC_RELEASE);
}

static bool prepareDevices(Cycle &c) {
    if (!c.seq || !devicePolicy(c.requested,c.devices,c.experiment))
        return deviceFail(c,DevicePolicy);
    if (c.devices&UsbC) {
        if (!tb710fu_lpm_unplugged()) return deviceFail(c,Detached);
        const int rc=tb710fu_cdc_phy_park(c.seq);
        if (rc<0) c.undo|=LpmUsbRestore;
        if (rc!=1) return deviceFail(c,PhyPark);
        c.phyHeld=true;
    }
    if (c.devices&GpuA) {
        if (tb710fu_a750_oob_prepare(c.seq)!=1) return deviceFail(c,OobMap);
        c.oobBound=true;
    }
    if (c.oobBound || c.phyHeld) __atomic_store_n(&gFinishDevices,c.seq,__ATOMIC_RELEASE);
    return true;
}

static bool checkDevices(Cycle &c,bool frozen) {
    if ((c.devices&UsbC) && (!c.phyHeld || tb710fu_cdc_phy_ready(c.seq)!=1 ||
                             !tb710fu_lpm_unplugged())) return deviceFail(c,PhyLost);
    const unsigned b=wifiLevel(c.devices);
    if (b && tb710fu_wifi_b_ready(c.seq,b)!=1) return deviceFail(c,WifiAck);
    if (frozen && (c.devices&GpuA)) {
        unsigned cx=0,mx=0;
        if (!c.oobBound || !c.gpuHeld || tb710fu_a750_oob_ready(c.seq)!=1 ||
            !tb710fu_a750_exp_ready(c.seq,&cx,&mx)) return deviceFail(c,OobLost);
    }
    return true;
}

static bool sealDevice(Cycle &c) {
    if (!c.oobBound || !tb710fu_a750_exp_seal(c.seq)) {
        // A failed CLEAR may have needed a re-vote before ownership was
        // published. A failed re-vote is not a recoverable WFI fallback.
        if (c.oobBound && tb710fu_a750_oob_ready(c.seq)<0) c.undo|=LpmGpuRestore;
        return deviceFail(c,OobSeal);
    }
    c.gpuHeld=true;
    return checkDevices(c,true);
}


// WillSleep only. The normal OPP1 vote and fresh sleep_bind(seq) precede
// this request. The input notifier owns sleep_resume on wake and cancel.
static bool prepareSlumber(Cycle &c) {
    if (!c.seq || !c.gpuMode) return false;
    const int accepted=tb710fu_a750_slumber_prepare(c.seq,c.gpuMode);
    // -1 means admission failed before handing any ticket to the worker.
    // A timeout after handoff still requires a matching restore receipt.
    c.gpuAttempt=accepted>=0;
    return accepted==1 && tb710fu_a750_slumber_ready(c.seq,c.gpuMode)==1;
}

void takeTrial(unsigned epoch,bool restarted=true) {
    auto &c=gCycle;
    const unsigned code=pending(epoch);
    const unsigned stale=__atomic_exchange_n(&gTicket,0u,__ATOMIC_ACQ_REL);
    disarm();
    c.experiment=gExperiment;
    c.skipMm1=(gSkipMm1!=0u && c.experiment!=kMm1Preview);
    c.devices=gDevices;
    c.gpuMode=gGpuMode;
    gDevices=gGpuMode=0;
    __atomic_store_n(&gBClaim,0u,__ATOMIC_RELEASE);
    gExperiment=gConfirmedSeq=0;
    gSkipMm1=0;
    c.prepared=driverReadiness(true);
    if (!code && stale) {
        if (c.experiment || c.devices || c.gpuMode) {
            if (c.experiment) c.expError=TicketExpired;
            if (c.devices) c.deviceError=DevicePolicy;
            c.seconds=2;
            (void)armcpu_sleep_wake_after(1,c.seconds);
        }
        c.requested=stale;
        stop(LpmExpired);
        return; // never silently substitute untimed E3 for an expired trial
    }
    c.requested=code ? code : defaultDepth()*kUnit;
    c.depth=c.requested/kUnit;
    c.seconds=c.requested%kUnit;
    if (c.depth) {
        c.required=kDrivers|CoresOff|PowerRouted;
        if (c.seconds) c.required|=AlarmVerified;
        if (c.ufs) c.required|=StorageParked;
        if (c.depth>=2) c.required|=OsiEnabled;
        if (c.depth>=3 && c.tier) {
            c.required|=TcsWritten;
            if (c.tier>=2) c.required|=AdspRest;
            if (c.tier>=3) c.required|=StorageParked;
        }
        if (c.experiment) c.required|=StorageParked|AdspRest;
        if (gPoison) stop(LpmPoison);
        else if (!restarted || wifiDrillBusy()) stop(LpmCohort);
        else if (const unsigned veto=driverVeto(c.prepared,false)) stop(veto);
        else if (!gPmicArmed || gPmicStorm || gSleepWakeIrq!=1) stop(LpmRoute);
        else if ((c.required&StorageParked) && !c.ufs) stop(LpmPark);
        else if (!gpuProfile(c.requested,c.devices,c.experiment,c.gpuMode)) stop(LpmGpu);
        else if (c.devices && !prepareDevices(c)) stop(LpmCohort);
        else if (c.experiment && !beginExperiment(c)) stop(LpmCohort);
        else if (c.gpuMode && !prepareSlumber(c)) stop(LpmGpu);
        else if (armcpu_sleep_psci_control(1,kSleepStates[c.depth])<0) stop(LpmContext);
        if (c.veto) {
            if (c.devices) finishDevices(c);
            releaseExperiment(c);
            c.depth=0;
            c.seconds=code ? 2u : 0u; // ordinary standby retains key + cover polling
        }
    }
    __atomic_store_n(&gSleepDepth,int(c.depth),__ATOMIC_RELEASE);
    (void)armcpu_sleep_wake_after(1,c.seconds);
}

// One writer, serialized by the PM state machine. Readers never take a PM,
// display or UFS lock. Only bounded scalar stores run on the masked path.
// This is a volatile observation, not a promise of survival across reboots.
// The board prepares during the general WillSleep pass. A priority client
// sees the later pass after the initial clients have had a chance to reply.
// Observe only. Never change the message, ask for an ACK or take a PM lock.
namespace PrepareNotice {
constexpr uint64_t pending=1ULL<<63;
uint64_t mark;
unsigned installed;

void start(unsigned seq) {
    __atomic_store_n(&mark,pending|seq,__ATOMIC_RELEASE);
}

#ifdef TB710FU_LPM_PRIORITY_HOOK
IOReturn observe(void *, void *, natural_t message, ::IOService *, void *, vm_size_t) {
    if (message==kIOMessageSystemWillSleep) {
        uint64_t ticket=__atomic_load_n(&mark,__ATOMIC_ACQUIRE);
        if ((ticket&pending) && __atomic_load_n(&gPhase,__ATOMIC_ACQUIRE)==LpmPrepared) {
            const uint64_t now=qtimerTicks();
            // A duplicate or a delayed writer from an older cycle cannot
            // overwrite the first observation of this transaction.
            if (!(now&pending))
                (void)__atomic_compare_exchange_n(&mark,&ticket,now,false,__ATOMIC_RELEASE,__ATOMIC_RELAXED);
        }
    }
    return kIOReturnSuccess;
}
#endif

uint64_t stamp(uint64_t startAt, uint64_t limit) {
    const uint64_t at=__atomic_load_n(&mark,__ATOMIC_ACQUIRE);
    return !(at&pending) && startAt && at>=startAt && at<=limit ? at : 0;
}
} // namespace PrepareNotice

namespace Journal {
using namespace TbSleep::Rpmh;
enum Step : unsigned { Prepare=1, Entry, Allowed, Returned, Restored, Finished, Cancelled, RestoreFailed };
enum Slot : unsigned {
    Seq, Stage, Steps, Request, Depth, Veto, Undo, Poison, Wake,
    Start, Enter, Pass, Back, Unwind, End, Cancel, FailedAt, Span,
    Attempts, Powerdowns, Inlines, Errors, Rc,
    Prepared, Required, Ready, Known, Awake, ArmDone, ArmRc, RtcStart, RtcNow, RtcGoal,
    Checks, Reject, Hcs, Parked, Gated, IrqBits, Dispatch, InlineAt, ResetAt, Calls, Domains,
    UfsStep=Domains+5*3, UfsLane, UfsReg, UfsValue, UfsExpected, UfsMask,
    UfsExits, UfsStateBits, UfsMode, UfsParkResult, UfsUnparkResult, AhbBefore, AhbResume, AhbChecks,
    MapsAt, RtcAt, ArmedAt, HandoffAt, PriorityHook, PriorityAt, MaskedAt,
    RscSnap, RscActive, RscSeen=RscActive+3, RscClear, RscEn, RscWait=RscEn+4,
    RscPayload=RscWait+4, RscArmed, RscUnwind, RscRestored, Length
};
static_assert(__atomic_always_lock_free(sizeof(uint64_t), nullptr), "journal must not block");
unsigned generation;
uint64_t words[Length];
uint64_t epoch; // randomized at boot, not a hardware identifier
uint64_t bootEpoch() { return __atomic_load_n(&epoch,__ATOMIC_ACQUIRE); }
// These buffers belong to the same exclusive cycle as gCycle. Sysctl
// readers take the idle reservation, never the lockless journal path.
struct StatsCycle {
    TbSleep::StatsRaw::Edge p,e,r,f;
    TbSleep::StatsRaw::DdrTable ddrP,ddrF;
} statsCycle{};
uint32_t deep[4];
void put(unsigned n, uint64_t value) { __atomic_store_n(&words[n],value,__ATOMIC_RELAXED); }
uint64_t get(unsigned n) { return __atomic_load_n(&words[n],__ATOMIC_RELAXED); }
void saveDomain(unsigned n, Change d) {
    put(Domains+3*n, d.valid);
    put(Domains+3*n+1, d.count);
    put(Domains+3*n+2, d.ticks);
}
template<class Sample>
void capture(Sample &s,uint64_t now) {
    s.read(now,gStatsVa!=nullptr,[](unsigned off) { return rd32(gStatsVa,off); });
}
// Preserve only stage edges, including the two distinct preparation
// snapshots. Repeated inline veto/readback checks never flood the ring.
void mirror() {
    if (!tb710fu_cdc_log_tap_append || !bootEpoch()) return;
    TbSleep::WireLine line;
    line.field("\nPL381 epoch=",bootEpoch());
    line.field(" seq=",get(Seq));
    line.field(" prepare=",get(Start));
    line.field(" stage=",get(Stage));
    line.field(" steps=",get(Steps));
    line.field(" requested=",get(Request));
    line.field(" arm_done=",get(ArmDone));
    line.field(" depth=",get(Depth));
    line.field(" veto=",get(Veto));
    line.field(" ready=",get(Ready));
    line.field(" known=",get(Known));
    line.field(" awake=",get(Awake));
    line.field(" att=",get(Attempts));
    line.field(" pd=",get(Powerdowns));
    line.field(" inl=",get(Inlines));
    line.field(" err=",get(Errors));
    line.field(" undo=",get(Undo));
    // Finish each edge with a single bounded ring append. Capture the
    // return before UFS MMIO, including on a subsequent restore failure.
    if (get(Stage)==Returned) {
        TbSleep::appendReturnWire(line, tb710fu_cdc_log_tap_append, bootEpoch(),
            uint32_t(get(Seq)), get(Start), uint32_t(get(Wake)), uint32_t(get(IrqBits)),
            get(Span), get(Dispatch), get(InlineAt), get(ResetAt), uint32_t(get(Calls)), &words[Domains]);
    } else {
        TbSleep::appendUfsWire(line, tb710fu_cdc_log_tap_append, bootEpoch(),
            uint32_t(get(Seq)), get(Start), uint32_t(get(Stage)), uint32_t(get(Undo)),
            gCycle.ufs, gUfsParkRc, gUfsUnparkRc, gUfsLinkAfter,
            gUfsState.parked, gUfsState.clksGated, gUfsEvidence);
    }
}
void publish(Step step, bool refresh=false) {
    const auto &c=gCycle;
    const uint64_t now=qtimerTicks();
    __atomic_add_fetch(&generation,1u,__ATOMIC_ACQ_REL);
    if (step==Prepare && !refresh) {
        for (unsigned i=0;i<Length;++i) put(i,0);
        for (unsigned i=0;i<4;++i) deep[i]=armcpu_sleep_deep[i+1];
    }
    put(Seq,c.seq); put(Stage,step); put(Steps,get(Steps)|(1u<<(step-1)));
    if (!refresh) put(Start+unsigned(step)-1,now);
    put(Request,c.requested); put(Depth,c.depth); put(Veto,c.veto);
    put(Undo,c.undo); put(Poison,gPoison); put(Wake,c.wake);
    put(Prepared,c.prepared); put(Required,c.required); put(Ready,c.ready);
    put(Known,c.known); put(Awake,c.awake);
    put(Dispatch,c.dispatch); put(InlineAt,c.inlineAt); put(ResetAt,c.resetAt); put(Calls,c.calls);
    put(ArmDone,c.armDone); put(ArmRc,uint32_t(c.armRc));
    put(RtcStart,c.rtcStart); put(RtcNow,c.rtcNow); put(RtcGoal,c.rtcGoal);
    put(Checks,c.checks); put(Reject,c.reject); put(IrqBits,c.irqBits);
    put(Hcs,gUfsLinkAfter); put(Parked,gUfsState.parked); put(Gated,gUfsState.clksGated);
    const auto &u=gUfsEvidence;
    put(UfsStep,u.step); put(UfsLane,u.lane); put(UfsReg,u.reg); put(UfsValue,u.value);
    put(UfsExpected,u.expected); put(UfsMask,u.mask); put(UfsExits,u.exits); put(UfsStateBits,u.state);
    put(UfsMode,c.ufs); put(UfsParkResult,uint32_t(gUfsParkRc)); put(UfsUnparkResult,uint32_t(gUfsUnparkRc));
    put(AhbBefore,gAhb.before); put(AhbResume,gAhb.resume); put(AhbChecks,gAhb.checks);
    if (step!=Prepare && (!refresh || c.reject)) {
        put(RscSnap,c.rscSnap); put(RscSeen,c.rscSeen); put(RscClear,c.rscClear);
        for (unsigned i=0;i<3;++i) put(RscActive+i,c.rscActive[i]);
        for (unsigned i=0;i<4;++i) {
            put(RscEn+i,c.rscEn[i]); put(RscWait+i,c.rscWait[i]);
        }
        put(RscPayload,c.rscPayload); put(RscArmed,c.rscArmed);
        put(RscUnwind,c.rscUnwind); put(RscRestored,c.rscRestored);
    }
    if (step==Prepare) {
        put(MapsAt,c.mapsAt); put(RtcAt,c.armTicks); put(ArmedAt,c.armedAt);
        put(PriorityHook,__atomic_load_n(&PrepareNotice::installed,__ATOMIC_ACQUIRE));
    } else if (!refresh && (step==Entry || !c.entered)) {
        // Freeze at masked entry or pre-entry cancellation. The separate
        // notifier never writes to the journal or the PM owner's cycle.
        put(HandoffAt,c.handoffAt); put(MaskedAt,c.maskedAt);
        put(PriorityAt,PrepareNotice::stamp(c.handoffAt,c.entered ? c.maskedAt : now));
    }
    if (step==Entry && !refresh) capture(statsCycle.e,now);
    if (step==Returned) {
        const uint64_t span=c.end>c.begin ? c.end-c.begin : 0;
        put(Span,span);
        for (unsigned i=0;i<4;++i) put(Attempts+i,uint32_t(armcpu_sleep_deep[i+1]-deep[i]));
        if (get(Attempts)) put(Rc,armcpu_sleep_deep[5]);
        for (unsigned i=0;i<2;++i) saveDomain(i,delta(i,span));
        capture(statsCycle.r,now);
        const auto &baseline=statsCycle.e.value, &after=statsCycle.r.value;
        for (unsigned i=0;i<Rows;++i) {
            const auto d=Delta::between(baseline.record[i],after.record[i],micros(span,Hz));
            if (d.state==State::Ok && d.ticks<=span && bool(d.count)==bool(d.ticks))
                saveDomain(i+2,{1,d.count,d.ticks});
        }
    }
    __atomic_add_fetch(&generation,1u,__ATOMIC_RELEASE);
    if (!refresh || step==Prepare) mirror();
}

int read(struct sysctl_oid *, void *, int, struct sysctl_req *req) {
    if (req->newptr) return EPERM;
    unsigned long long copy[Length];
    const unsigned before=__atomic_load_n(&generation,__ATOMIC_ACQUIRE);
    if (before&1u) return EBUSY;
    for (unsigned i=0;i<Length;++i) copy[i]=get(i);
    __atomic_thread_fence(__ATOMIC_ACQUIRE);
    if (before!=__atomic_load_n(&generation,__ATOMIC_RELAXED)) return EBUSY;
    char buf[2560];
    const int n=snprintf(buf,sizeof(buf),
        "seq=%llu stage=%llu steps=%llu requested=%llu depth=%llu veto=%llu undo=%llu poison=%llu wake=%llu "
        "prepare=%llu entry=%llu allowed=%llu returned=%llu restored=%llu finished=%llu cancel=%llu window_ticks=%llu "
        "att=%llu pd=%llu inl=%llu err=%llu rc=%llu fault=%d open=%d "
        "prepared=%llu required=%llu ready=%llu known=%llu awake=%llu "
        "guard=1 arm_done=%llu armed_rc=%d rtc_start=%llu rtc_now=%llu rtc_goal=%llu checks=%llu reject=%llu "
        "failed_at=%llu hcs=%llu parked=%llu gated=%llu irq_bits=%llu "
        "epoch=%llu dispatch=%llu inline_at=%llu reset_at=%llu calls=%llu "
        "ufs_mode=%llu ufs_park=%d ufs_unpark=%d ufs_step=%llu ufs_lane=%llu ufs_reg=%llu "
        "ufs_value=%llu ufs_expected=%llu ufs_mask=%llu ufs_exits=%llu ufs_state=%llu "
        "ahb_before=%llu ahb_resume=%llu ahb_checks=%llu",
        copy[Seq],copy[Stage],copy[Steps],copy[Request],copy[Depth],copy[Veto],copy[Undo],copy[Poison],copy[Wake],
        copy[Start],copy[Enter],copy[Pass],copy[Back],copy[Unwind],copy[End],copy[Cancel],copy[Span],
        copy[Attempts],copy[Powerdowns],copy[Inlines],copy[Errors],copy[Rc],
        recoveryFaults(),tb710fu_lpm_cover_open(),
        copy[Prepared],copy[Required],copy[Ready],copy[Known],copy[Awake],
        copy[ArmDone],int32_t(copy[ArmRc]),copy[RtcStart],copy[RtcNow],copy[RtcGoal],copy[Checks],copy[Reject],
        copy[FailedAt],copy[Hcs],copy[Parked],copy[Gated],copy[IrqBits],
        static_cast<unsigned long long>(bootEpoch()),copy[Dispatch],copy[InlineAt],copy[ResetAt],copy[Calls],
        copy[UfsMode],int32_t(copy[UfsParkResult]),int32_t(copy[UfsUnparkResult]),
        copy[UfsStep],copy[UfsLane],copy[UfsReg],copy[UfsValue],copy[UfsExpected],
        copy[UfsMask],copy[UfsExits],copy[UfsStateBits],copy[AhbBefore],copy[AhbResume],copy[AhbChecks]);
    if (n<0 || size_t(n)>=sizeof(buf)) return EOVERFLOW;
    size_t size=size_t(n);
    static const char *const names[]={"apss","adsp","cxsd","ddr","aosd"};
    for (unsigned i=0;i<5;++i) {
        const auto name=names[i];
        const auto d=copy+Domains+3*i;
        const int k=snprintf(buf+size,sizeof(buf)-size," %s_valid=%llu %s_count=%llu %s_ticks=%llu",
                             name,d[0],name,d[1],name,d[2]);
        if (k<0 || size_t(k)>=sizeof(buf)-size) return EOVERFLOW;
        size+=size_t(k);
    }
    const int k=snprintf(buf+size,sizeof(buf)-size,
        " maps_at=%llu rtc_at=%llu armed_at=%llu handoff_at=%llu priority_hook=%llu priority_at=%llu masked_at=%llu",
        copy[MapsAt],copy[RtcAt],copy[ArmedAt],copy[HandoffAt],copy[PriorityHook],copy[PriorityAt],copy[MaskedAt]);
    if (k<0 || size_t(k)>=sizeof(buf)-size) return EOVERFLOW;
    size+=size_t(k);
    const int r=snprintf(buf+size,sizeof(buf)-size,
        " rsc_v=1 rsc_snap=%u rsc_a0=%u rsc_a1=%u rsc_a2=%u rsc_seen=%u rsc_clear=%u"
        " rsc_en0=%u rsc_en1=%u rsc_en2=%u rsc_en3=%u rsc_wait0=%u rsc_wait1=%u rsc_wait2=%u rsc_wait3=%u"
        " rsc_payload=%u rsc_armed=%u rsc_unwind=%u rsc_restored=%u",
        unsigned(copy[RscSnap]),unsigned(copy[RscActive]),unsigned(copy[RscActive+1]),unsigned(copy[RscActive+2]),
        unsigned(copy[RscSeen]),unsigned(copy[RscClear]),unsigned(copy[RscEn]),unsigned(copy[RscEn+1]),
        unsigned(copy[RscEn+2]),unsigned(copy[RscEn+3]),unsigned(copy[RscWait]),unsigned(copy[RscWait+1]),
        unsigned(copy[RscWait+2]),unsigned(copy[RscWait+3]),unsigned(copy[RscPayload]),unsigned(copy[RscArmed]),
        unsigned(copy[RscUnwind]),unsigned(copy[RscRestored]));
    if (r<0 || size_t(r)>=sizeof(buf)-size) return EOVERFLOW;
    return SYSCTL_OUT(req,buf,size+size_t(r)+1);
}
} // namespace Journal

// Revisit the previous lower grade before replacing its snapshots and
// before accepting a grade-3 confirmation. Read-only sysctls have no
// promotion side effects. An update in this gap can only revoke eligibility.
void reviewDelayed() {
    if (gCycle.gpuMode) return; // a mixed trial is not a PL388 grade proof
    const unsigned level=gCycle.experiment;
    if (level!=1 && level!=2) return;
    const unsigned bit=1u<<level;
    if (!(history.quiet&bit)) return;
    const auto &edge=Journal::statsCycle.f;
    const uint64_t now=qtimerTicks(), then=edge.value.clock;
    if (!then || now<=then || now-then<TbSleep::Rpmh::Hz/2 ||
        Journal::get(Journal::Seq)!=gCycle.seq || Journal::get(Journal::Stage)!=Journal::Finished) {
        history.quiet&=~bit;
        return;
    }
    TbSleep::StatsRaw::Edge late{};
    Journal::capture(late,now);
    for (unsigned i=0;i<3;++i) {
        const char *v=TbSleep::StatsRaw::change(edge,late,i,now-then);
        if (strcmp(v,"flat") && strcmp(v,"zero")) history.quiet&=~bit;
        if (!strcmp(v,"growth") || !strcmp(v,"interval")) history.changed|=bit;
    }
}

int sleepWakeIrqSysctl(struct sysctl_oid *oid, void *, int, struct sysctl_req *req) {
    int val = __atomic_load_n(&gSleepWakeIrq, __ATOMIC_RELAXED);
    const int err = sysctl_handle_int(oid, &val, 0, req);
    if (err || !req->newptr) return err;
    ControlLock guard;
    if (!guard.lock) return ENODEV;
    LpmExclusive edit;
    if (!edit.owns || pending(nextNotice())) return EBUSY;
    if (val < 0 || val > 2) return EINVAL;
    if (defaultDepth() && val != 1) return EBUSY;
    const uint32_t spi = (val == 1) ? kWakeSpiPmic : ((val == 2) ? kWakeSpiTlmm : 0u);
    (void)armcpu_sleep_force_wake_spi(1, spi);
    __atomic_store_n(&gSleepWakeIrq, val, __ATOMIC_RELEASE);
    return 0;
}

int sleepRpmhSysctl(struct sysctl_oid *oid, void *, int, struct sysctl_req *req) {
    int val = __atomic_load_n(&gSleepRpmhMode, __ATOMIC_RELAXED);
    const int err = sysctl_handle_int(oid, &val, 0, req);
    if (err || !req->newptr) return err;
    ControlLock guard;
    if (!guard.lock) return ENODEV;
    LpmExclusive edit;
    if (!edit.owns || pending(nextNotice())) return EBUSY;
    // The old blanket bus/rail levels include SN2 and bypass the experiment
    // reservations. Keep only off and the proven DDR-only baseline.
    if (val < 0 || val > 1) return EINVAL;
    __atomic_store_n(&gSleepRpmhMode, val, __ATOMIC_RELEASE);
    return 0;
}

int sleepUfsSysctl(struct sysctl_oid *oid, void *, int, struct sysctl_req *req) {
    int val = __atomic_load_n(&gSleepUfsMode, __ATOMIC_RELAXED);
    const int err = sysctl_handle_int(oid, &val, 0, req);
    if (err || !req->newptr) return err;
    ControlLock guard;
    if (!guard.lock) return ENODEV;
    LpmExclusive edit;
    if (!edit.owns || pending(nextNotice())) return EBUSY;
    if (val < 0 || val > 2) return EINVAL;
    __atomic_store_n(&gSleepUfsMode, val, __ATOMIC_RELEASE);
    return 0;
}

int lpmSubsSysctl(struct sysctl_oid *, void *, int, struct sysctl_req *req) {
    if (req->newptr) return EPERM;
    static constexpr struct { const char *name; uint16_t host; uint16_t item; } kSubs[5] = {
        {"wpss", 13u, 605u}, {"adsp", 2u, 606u}, {"adsp-isl", 2u, 613u}, {"soccp", 19u, 607u}, {"apss", 0xffffu, 631u},
    };
    char buf[512];
    size_t pos = 0u;
    const uint64_t rscWake = (gRpmhReady && gRscVa)
        ? ((static_cast<uint64_t>(rd32(gRscVa, kRscCtlDataHi)) << 32) | rd32(gRscVa, kRscCtlDataLo))
        : 0ull;
    int n = snprintf(buf, sizeof(buf),
                     "ufs=(mode=%d park=%d unpark=%d hcs=%#x) adsp_wait=%ums(m=%#x) wake_known=%u wake_template=%u rsc_wake=%#llx",
                     __atomic_load_n(&gSleepUfsMode, __ATOMIC_RELAXED),
                     gUfsParkRc, gUfsUnparkRc, gUfsLinkAfter,
                     gAdspWaitMs, gAdspAwakeMask, gWakeKnownCount, gWakeTemplateCount,
                     static_cast<unsigned long long>(rscWake));
    if (n > 0) pos = static_cast<size_t>(n);
    for (const auto &s : kSubs) {
        uint32_t w[8] = {};
        if (!tb710fu_adsp_smem_peek || tb710fu_adsp_smem_peek(s.host, s.item, w, 8u) <= 0) {
            n = snprintf(buf + pos, sizeof(buf) - pos, " %s=na", s.name);
        } else {
            const uint64_t in = static_cast<uint64_t>(w[2]) | (static_cast<uint64_t>(w[3]) << 32);
            const uint64_t out = static_cast<uint64_t>(w[4]) | (static_cast<uint64_t>(w[5]) << 32);
            const uint64_t acc = static_cast<uint64_t>(w[6]) | (static_cast<uint64_t>(w[7]) << 32);
            n = snprintf(buf + pos, sizeof(buf) - pos, " %s=%u(%llums,%s)",
                         s.name, w[1], static_cast<unsigned long long>(acc / 19200ull),
                         in > out ? "slp" : "up");
        }
        if (n <= 0 || pos + static_cast<size_t>(n) >= sizeof(buf)) break;
        pos += static_cast<size_t>(n);
    }
    return SYSCTL_OUT(req, buf, pos + 1u);
}

int pmicAlarmTestSysctl(struct sysctl_oid *oid, void *, int, struct sysctl_req *req) {
    int val = __atomic_load_n(&gAlarmTestRc, __ATOMIC_RELAXED);
    const int err = sysctl_handle_int(oid, &val, 0, req);
    if (err || !req->newptr) return err;
    ControlLock guard;
    if (!guard.lock) return ENODEV;
    LpmExclusive edit;
    if (!edit.owns || pending(nextNotice())) return EBUSY;
    if (val < 0 || val > 3600) return EINVAL;
    if (!ensurePmicIrqInited()) return ENODEV;
    const int rc = spmiAlarmSet(static_cast<uint32_t>(val));
    __atomic_store_n(&gAlarmTestRc, rc, __ATOMIC_RELEASE);
    return rc == 0 ? 0 : EIO;
}

int sleepPsciRawSysctl(struct sysctl_oid *oid, void *, int, struct sysctl_req *req) {
    if (req->newptr) return EPERM;
    uint32_t val = armcpu_sleep_deep[0];
    return sysctl_handle_int(oid,&val,0,req);
}

int usbProbeSysctl(struct sysctl_oid *, void *, int, struct sysctl_req *req) {
    char buf[160];
    if (!req->newptr) {
        if (tb710fu_battery_usb_probe_status) {
            const size_t n = tb710fu_battery_usb_probe_status(buf, sizeof(buf));
            return SYSCTL_OUT(req, buf, n + 1u);
        }
        snprintf(buf, sizeof(buf), "no-battery");
        return SYSCTL_OUT(req, buf, strlen(buf) + 1u);
    }
    if (!tb710fu_battery_usb_probe) return ENODEV;
    if (req->newlen == 0u || req->newlen >= sizeof(buf)) return EINVAL;
    const int err = SYSCTL_IN(req, buf, req->newlen);
    if (err) return err;
    buf[req->newlen] = '\0';
    char *p = buf, *end = nullptr;
    const unsigned long op = strtoul(p, &end, 0);
    if (end == p) return EINVAL;
    p = end;
    const unsigned long prop = strtoul(p, &end, 0);
    if (end == p) return EINVAL;
    p = end;
    const unsigned long val = strtoul(p, &end, 0);
    const int rc = tb710fu_battery_usb_probe(static_cast<uint32_t>(op),
                                             static_cast<uint32_t>(prop),
                                             static_cast<uint32_t>(val));
    return rc == 0 ? 0 : EIO;
}

int lpmStatsSysctl(struct sysctl_oid *, void *, int, struct sysctl_req *req) {
    if (req->newptr) return EPERM;
    SocMode now[3] = {};
    readSocModes(now);
    const bool ready = gRpmhReady;
    const bool pmicRdy = gPmicArmed;
    const uint32_t st513 = armcpu_gic_spi_status(kWakeSpiPmic);
    const uint32_t st240 = armcpu_gic_spi_status(kWakeSpiTlmm);
    char buf[768];
    const int len = snprintf(
        buf, sizeof(buf),
        "depth=%d psci=%#x wake_s=%u wirq=%d rpmh=%d(rdy=%u bus=%u rail=%u rc=%d osi=%d) "
        "pmic=(rdy=%u att=%d rb=%#x irqs=%u k=%u a=%u f=%u/%u st=%u key=%d/%d alm=%d/%u/%d w=%u pdc=%#x) "
        "spi513=%u spi240=%u deep=(att=%u pd=%u inl=%u err=%u rc=%#x tickref=%u src=%u) "
        "aosd=%u(%llums) cxsd=%u(%llums) ddr=%u(%llums) "
        "delta=(aosd+%u cxsd+%u ddr+%u) active_depth=%d",
        int(defaultDepth()),
        armcpu_sleep_deep[0],
        armcpu_sleep_wake_after(0, 0u),
        __atomic_load_n(&gSleepWakeIrq, __ATOMIC_RELAXED),
        __atomic_load_n(&gSleepRpmhMode, __ATOMIC_RELAXED),
        ready ? 1u : 0u, gCmdDbFoundBus, gCmdDbFoundRail,
        __atomic_load_n(&gLastVotesRc, __ATOMIC_RELAXED),
        __atomic_load_n(&gLastOsiRc, __ATOMIC_RELAXED),
        pmicRdy ? 1u : 0u, static_cast<int>(gPmicAttachRc), gPmicSpiRb,
        gPmicIrqs, gPmicKeyHits, gPmicAlarmHits, gPmicForeign, gPmicForeignLast, gPmicStorm,
        gPmicKey.apid, gPmicKey.rc, gPmicAlarm.apid, gPmicAlarm.owner, gPmicAlarm.rc,
        __atomic_load_n(&gPmicWakeReason, __ATOMIC_RELAXED), gPdcVer,
        st513, st240,
        armcpu_sleep_deep[1], armcpu_sleep_deep[2], armcpu_sleep_deep[3],
        armcpu_sleep_deep[4], armcpu_sleep_deep[5], armcpu_sleep_deep[6], armcpu_sleep_deep[7],
        now[0].count, static_cast<unsigned long long>(now[0].accum / 19200ull),
        now[1].count, static_cast<unsigned long long>(now[1].accum / 19200ull),
        now[2].count, static_cast<unsigned long long>(now[2].accum / 19200ull),
        gHaveDelta ? (gAfter[0].count - gBefore[0].count) : 0u,
        gHaveDelta ? (gAfter[1].count - gBefore[1].count) : 0u,
        gHaveDelta ? (gAfter[2].count - gBefore[2].count) : 0u,
        __atomic_load_n(&gSleepDepth,__ATOMIC_ACQUIRE));
    if (len < 0 || static_cast<size_t>(len) >= sizeof(buf)) return EOVERFLOW;
    return SYSCTL_OUT(req, buf, static_cast<size_t>(len) + 1u);
}

int ddrStatsSysctl(struct sysctl_oid *, void *, int, struct sysctl_req *req) {
    if (req->newptr) return EPERM;
    // Preserve the legacy MHz text. Never interpret arbitrary +0x100
    // words, LPM names or an unstable table as frequency records.
    TbSleep::StatsRaw::DdrTable table{};
    {
        ControlLock guard;
        if (!guard.lock) return ENODEV;
        LpmExclusive view;
        if (!view.owns) return EBUSY;
        if (!ensureStatsMapped()) return ENODEV;
        Journal::capture(table,qtimerTicks());
    }
    char buf[1024];
    size_t pos = 0u;
    for (unsigned i=0;!table.error && i<table.count;++i) {
        const auto &r=table.rows[i];
        if (!table.frequency(i)) continue;
        const int n = snprintf(buf + pos, sizeof(buf) - pos, "%uMHz:%u(%llums) ",
                               r.name>>16, r.count, static_cast<unsigned long long>(r.ticks / 19200ull));
        if (n<=0 || size_t(n)>=sizeof(buf)-pos) return EOVERFLOW;
        pos += static_cast<size_t>(n);
    }
    if (pos == 0u) {
        snprintf(buf, sizeof(buf), "empty");
        pos = 5u;
    }
    return SYSCTL_OUT(req, buf, pos + 1u);
}

int cycleSysctl(struct sysctl_oid *, void *, int, struct sysctl_req *req) {
    if (req->newptr) return EPERM;
    ControlLock guard;
    if (!guard.lock) return ENODEV;
    LpmExclusive view;
    if (!view.owns) return EBUSY;
    const auto &c=gCycle;
    const auto span=c.end>c.begin ? c.end-c.begin : 0u;
    const auto a=delta(0,span), b=delta(1,span);
    char buf[768];
    const int n=snprintf(buf,sizeof(buf),
        "v=1 seq=%u depth=%u rpmh=%u ufs=%u wake_s=%u enter=%u ok=%u veto=%u undo=%u blocked=%u "
        "osi=%d votes=%d park=%d unpark=%d wake=%u window_ticks=%llu "
        "apss_valid=%u apss_count=%u apss_ticks=%llu adsp_valid=%u adsp_count=%u adsp_ticks=%llu "
        "exp=%u exp_err=%u exp_applied=%u exp_pass=%u exp_zero=%u exp_changed=%u "
        "exp_xo=%u exp_mm=%u exp_cx=%u exp_mx=%u",
        c.seq,c.depth,c.tier,c.ufs,c.seconds,c.entered,unsigned(c.ok),c.veto,c.undo,gPoison,
        gLastOsiRc,gLastVotesRc,gUfsParkRc,gUfsUnparkRc,c.wake,(unsigned long long)span,
        a.valid,a.count,(unsigned long long)a.ticks,b.valid,b.count,(unsigned long long)b.ticks,
        c.experiment,c.expError,unsigned(c.applied),history.passed,history.quiet,history.changed,
        c.expVotes.xo,c.expVotes.mm,c.expVotes.cx,c.expVotes.mx);
    view.hand(LpmIdle);
    guard.release(); // no ownership across copyout
    if (n<0 || size_t(n)>=sizeof(buf)) return EOVERFLOW;
    return SYSCTL_OUT(req,buf,size_t(n)+1);
}

void formatSub(TbSleep::StatsRaw::Text &s,unsigned i,const char *key,uint64_t span) {
    const char *why=subFailure(i,span);
    s.add(" %s=%s",key,why ? why : "ok");
    for (unsigned end=0;end<2;++end) {
        const auto &r=end ? gCycle.last[i] : gCycle.first[i];
        if (!r.valid) {
            s.add(" %s%u=%s",key,end,r.failure ? r.failure : "none");
            continue;
        }
        s.add(" %s%u=%s,%x,%x,%llx,%llx,%llx",key,end,
              r.empty() ? "empty" : r.enter>r.leave ? "active" : "ok",r.type,r.count,
              (unsigned long long)r.enter,(unsigned long long)r.leave,(unsigned long long)r.ticks);
    }
}

// Late samples are demand reads. No timer, PM acknowledgement or extra
// masked MMIO. Reject in-flight cycles and release ownership before copyout.
int rawStatsSysctl(struct sysctl_oid *, void *, int ddr, struct sysctl_req *req) {
    if (req->newptr) return EPERM;
    ControlLock guard;
    if (!guard.lock) return ENODEV;
    LpmExclusive view;
    if (!view.owns) return EBUSY;
    const auto &c=gCycle;
    const auto &s=Journal::statsCycle;
    const auto stage=unsigned(Journal::get(Journal::Stage));
    const uint64_t now=qtimerTicks(), finish=Journal::get(Journal::End);
    const bool eligible=stage==Journal::Finished && c.ok && !c.veto && !c.undo &&
                        finish && s.f.value.clock && c.seq==Journal::get(Journal::Seq);
    const bool late=eligible && now>finish && now-finish>=TbSleep::Rpmh::Hz/2;
    char buf[2560];
    TbSleep::StatsRaw::Text out{buf,sizeof(buf),0};
    out.add("v=1 seq=%u epoch=%llu prepare=%llu stage=%u hz=%u late=%s",c.seq,
            (unsigned long long)Journal::bootEpoch(),(unsigned long long)Journal::get(Journal::Start),
            stage,TbSleep::Rpmh::Hz,late ? "ok" : eligible ? "early" : "none");
    if (ddr) {
        TbSleep::StatsRaw::DdrTable last{};
        if (late) Journal::capture(last,now);
        out.add(" synced=0 pm=%s delayed=%s",s.ddrP.compare(s.ddrF),s.ddrF.compare(last));
        out.ddr('p',s.ddrP); out.ddr('f',s.ddrF); out.ddr('l',last);
    } else {
        TbSleep::StatsRaw::Edge last{};
        if (late) Journal::capture(last,now);
        const uint64_t span=c.end>c.begin ? c.end-c.begin : 0;
        out.difference("pm",s.p,s.f,s.f.value.clock-s.p.value.clock);
        out.difference("inner",s.e,s.r,span);
        out.difference("delayed",s.f,last,late ? now-s.f.value.clock : 0);
        out.edge('p',s.p); out.edge('e',s.e); out.edge('r',s.r);
        out.edge('f',s.f); out.edge('l',last);
        formatSub(out,0,"apss",span); formatSub(out,1,"adsp",span);
    }
    view.hand(LpmIdle);
    guard.release();
    if (out.used>=out.cap) return EOVERFLOW;
    return SYSCTL_OUT(req,buf,out.used+1);
}
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_sleep_stats_raw,
    CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED,
    nullptr, 0, rawStatsSysctl, "A", "Sleep SRAM slots and SMEM boundary validity");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_sleep_ddr_raw,
    CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED,
    nullptr, 1, rawStatsSysctl, "A", "Auxiliary DDR images without QMP synchronization");

// No device I/O or state promotion on read. Module-specific records carry
// their own sequence, so a retained record never serves as a new ACK.
static int wakeProofStatus(struct sysctl_oid *,void *,int,struct sysctl_req *req) {
    if (req->newptr) return EPERM;
    ControlLock guard;
    if (!guard.lock || __atomic_load_n(&gPhase,__ATOMIC_ACQUIRE)!=LpmIdle) return EBUSY;
    const auto &c=gCycle;
    const auto &p=c.wakeProof;
    char buf[768];
    int n=snprintf(buf,sizeof(buf),
        "v=1 seq=%u grade=%u mask=%u baseline=%u issued=%u completed=%u fresh=%u"
        " preflight=%u repair=%u restored=%u rc=%d checks=%u sends=%u cleanup=%u irq=%u slot=%u raw=%u"
        " returns=%u repairs=%u stalled=%u iris=%u notice_at=%llu notice_done=%llu priority_at=%llu",
        c.seq,c.experiment,p.mask,p.baseline,p.issued,p.completed,p.fresh,
        p.preflight,p.repair,p.restored,p.rc,p.sample,p.attempts,p.cleanup,p.irq,p.slot,p.raw,
        p.returns,p.repairs,p.stalled,c.irisState,(unsigned long long)c.noticeStart,(unsigned long long)c.noticeDone,
        (unsigned long long)PrepareNotice::stamp(c.noticeStart,c.maskedAt));
    if (n<=0 || unsigned(n)>=sizeof(buf)) return EOVERFLOW;
    return SYSCTL_OUT(req,buf,unsigned(n)+1);
}

static int partsStatus(struct sysctl_oid *,void *,int part,struct sysctl_req *req) {
    char buf[2048]{};
    int n=0;
    if (!part) {
        ControlLock guard;
        if (!guard.lock) return ENODEV;
        const unsigned phase=__atomic_load_n(&gPhase,__ATOMIC_ACQUIRE);
        if (phase!=LpmIdle) return EBUSY;
        const auto &c=gCycle;
        const bool waiting=proofs.pendingSeq && resultReady(proofs.pendingSeq,proofs.pendingCode);
        const unsigned seen=proofs.singles | (waiting && !proofs.pendingGrade && !proofs.pendingGpu &&
            singleDevice(proofs.pendingCode) ? unitMask(proofs.pendingCode) : 0u);
        n=snprintf(buf,sizeof(buf),
            "v=1 seq=%u c=%u b=%u a=%u grade=%u error=%u undo=%u done=%u singles=%u verified=%u",
            c.seq,c.devices&1u,wifiLevel(c.devices),(c.devices&GpuA)?1u:0u,c.experiment,
            c.deviceError,c.undo,c.deviceDone|((wifiLevel(c.devices) && resultReady(c.seq,c.devices)) ?
                (c.devices&~3u) : 0u),seen,waiting ? proofs.pendingSeq : proofs.lastSeq);
        if (c.gpuMode) {
            if (n<=0 || unsigned(n)>=sizeof(buf)) return EOVERFLOW;
            const int extra=snprintf(buf+n,sizeof(buf)-unsigned(n),
                " gpu_mode=%u gpu_attempt=%u gpu_restored=%u",
                c.gpuMode,unsigned(c.gpuAttempt),unsigned(c.gpuRestored));
            if (extra<=0 || unsigned(extra)>=sizeof(buf)-unsigned(n)) return EOVERFLOW;
            n+=extra;
        }
    } else {
        auto fn=part==UsbC ? tb710fu_cdc_phy_status :
            (part==GpuA ? tb710fu_a750_oob_status : tb710fu_wifi_b_status);
        if (!fn) return ENODEV;
        n=fn(buf,sizeof(buf));
    }
    if (n<0 || unsigned(n)>=sizeof(buf)) return EINVAL;
    return SYSCTL_OUT(req,buf,unsigned(n)+1);
}
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_lpm_wake_status,
    CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED, nullptr, 0, wakeProofStatus, "A", "Last RSC WAKE proof and PM callback times");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_lpm_c_once,
    CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED, nullptr, UsbC, deviceSysctl, "I", "One unplugged USB2 PHY park");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_wifi_b_test,
    CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED, nullptr, 0, wifiTestSysctl, "I", "Awake PCIe0 drill 1/2 B2 normal/cancel, 3/4 B3 normal/cancel");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_lpm_b_once,
    CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED, nullptr, WifiB, deviceSysctl, "I", "One WCN PCIe0 park 1 D3hot, 2 controller, 3 PHY");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_lpm_a_once,
    CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED, nullptr, GpuA, deviceSysctl, "I", "One reversible GPU_SET release");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_lpm_devices,
    CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED, nullptr, 0, partsStatus, "A", "Last device transaction");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_lpm_c_status,
    CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED, nullptr, UsbC, partsStatus, "A", "USB2 recovery evidence");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_lpm_b_status,
    CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED, nullptr, WifiB, partsStatus, "A", "PCIe0 recovery evidence");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_lpm_a_status,
    CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED, nullptr, GpuA, partsStatus, "A", "GPU_SET evidence");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_gpu_slumber_test,
    CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED, nullptr, 0, slumberTestSysctl, "I", "Awake pulse: 1 A2, 2 A3, 3 ten A3 cycles, 4 A3 cold rebuild drill");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_gpu_slumber_status,
    CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED, nullptr, 0, slumberStatusSysctl, "A", "A750 slumber and rebuild evidence");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_lpm_gpu_mode,
    CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED, nullptr, 0, gpuModeSysctl, "I", "One timed E3 GPU request: 0 off, 1 A2, 2 A3");

SYSCTL_PROC(_kern, OID_AUTO, tb710fu_lpm_exp_once,
    CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED,
    nullptr, 0, expSysctl, "I", "One pending E3 experiment: 0 off, 1 XO, 2 +MM0, 3 +CX/MX, 4 +MM1/MXC, 5 +NoC");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_lpm_mm1_once,
    CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED,
    nullptr, 2, expSysctl, "I", "One MM1-only addition to level 3 (eight votes)");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_lpm_skip_mm1,
    CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED,
    nullptr, 3, expSysctl, "I", "One-shot omit MM1 (0x5002c) in grades 4-5 while MDSS stays powered");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_lpm_exp_confirm,
    CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED,
    nullptr, 1, expSysctl, "I", "Separate attended level 3-5 confirmation for this trial only");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_lpm_trial,
    CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED,
    nullptr, 0, trialSysctl, "I", "One timed trial: depth*100000 + seconds, 0 cancels, expires after 60 s");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_lpm_journal,
    CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED,
    nullptr, 0, Journal::read, "A", "PL378 per-transition stages and early evidence");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_lpm_cycle,
    CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED,
    nullptr, 0, cycleSysctl, "A", "Latest PL377 LPM transaction and firmware deltas");

SYSCTL_PROC(_kern, OID_AUTO, tb710fu_sleep_depth,
    CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED,
    nullptr, 0, sleepDepthSysctl, "I", "Default until reboot or pending trial depth: 0=WFI 1=C4 2=D4 3=E3");

SYSCTL_PROC(_kern, OID_AUTO, tb710fu_sleep_wake_after,
    CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED,
    nullptr, 0, sleepWakeAfterSysctl, "I", "Auto-wake timer seconds for sleep testing (0=off)");

SYSCTL_PROC(_kern, OID_AUTO, tb710fu_sleep_wake_irq,
    CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED,
    nullptr, 0, sleepWakeIrqSysctl, "I", "Hardware wake SPI: 0=off 1=PMIC(513) 2=TLMM(240)");

SYSCTL_PROC(_kern, OID_AUTO, tb710fu_sleep_rpmh,
    CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED,
    nullptr, 0, sleepRpmhSysctl, "I", "RPMh base: 0=off 1=DDR; use lpm_exp_once for one timed experiment");

SYSCTL_PROC(_kern, OID_AUTO, tb710fu_sleep_ufs,
    CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED,
    nullptr, 0, sleepUfsSysctl, "I", "UFS sleep park: 0=off 1=Hibern8 2=Hibern8+GCC-clocks");

SYSCTL_PROC(_kern, OID_AUTO, tb710fu_lpm_subs,
    CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED,
    nullptr, 0, lpmSubsSysctl, "A", "SM8650 SMEM subsystem sleep stats, UFS park and RSC wakeup");

SYSCTL_PROC(_kern, OID_AUTO, tb710fu_pmic_alarm_test,
    CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED,
    nullptr, 0, pmicAlarmTestSysctl, "I", "Arm PMK8550 RTC alarm for N seconds while awake (0=off)");

SYSCTL_PROC(_kern, OID_AUTO, tb710fu_sleep_psci_raw,
    CTLTYPE_INT | CTLFLAG_RD | CTLFLAG_LOCKED,
    nullptr, 0, sleepPsciRawSysctl, "IU", "Configured PSCI CPU_SUSPEND power_state");

SYSCTL_PROC(_kern, OID_AUTO, tb710fu_usb_probe,
    CTLTYPE_STRING | CTLFLAG_RW | CTLFLAG_LOCKED,
    nullptr, 0, usbProbeSysctl, "A", "Send/read PMIC-GLINK battmgr property (op prop val)");

SYSCTL_PROC(_kern, OID_AUTO, tb710fu_lpm_stats,
    CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED,
    nullptr, 0, lpmStatsSysctl, "A", "SM8650 rpmh-stats aosd/cxsd/ddr and deep sleep state");

SYSCTL_PROC(_kern, OID_AUTO, tb710fu_ddr_stats,
    CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED,
    nullptr, 0, ddrStatsSysctl, "A", "SM8650 validated DDR frequency entries (unsynchronized)");

#ifdef TB710FU_RPMH_TRACE
#include "Tb710fuFastPathXnu.h"
#endif

} // namespace

// Called once from registerStandby() after ArmCpu platform sleep is registered.
// Default E3 is a policy, not a permanent raw PSCI request. Each entry
// requires a fresh cohort, verified PMIC wake path and reversible changes.
extern "C" void tb710fu_lpm_init_boot(void) {
    disarm();
    uint64_t token=0;
#if defined(TB710FU_LPM_BOOT_RANDOM)
    read_random(&token, sizeof(token));
#else
    token=qtimerTicks(); // host-only fixture
#endif
    __atomic_store_n(&Journal::epoch,token ? token : 1,__ATOMIC_RELEASE);
#ifdef TB710FU_LPM_PRIORITY_HOOK
    // Same lifetime as the built-in board's general notifier. Failure
    // only makes priority timing unavailable, never gates board sleep.
    const bool installed=registerPrioritySleepWakeInterest(PrepareNotice::observe,nullptr,nullptr)!=nullptr;
    __atomic_store_n(&PrepareNotice::installed,unsigned(installed),__ATOMIC_RELEASE);
#endif
    int depth=3;
    (void)PE_parse_boot_argn("tb710fu-sleep-depth",&depth,sizeof(depth));
    __atomic_store_n(&gControlLock,IOLockAlloc(),__ATOMIC_RELEASE);
    if (ensurePmicIrqInited()) {
        (void)armcpu_sleep_force_wake_spi(1,kWakeSpiPmic);
        __atomic_store_n(&gSleepWakeIrq,1,__ATOMIC_RELEASE);
    }
    __atomic_store_n(&gDefaultDepth,depth>=0 && depth<=3 ? unsigned(depth) : 0u,__ATOMIC_RELEASE);
}

// Blocking PM context (before secondary cores power off): map MMIO windows & cmd-db.
extern "C" void tb710fu_lpm_before_sleep(void) {
    ControlLock guard;
    const unsigned epoch=__atomic_fetch_add(&gNotice,1u,__ATOMIC_ACQ_REL);
    LpmExclusive prepare;
    if (!prepare.owns) return;
    auto &c=gCycle;
    reviewDelayed();
    const bool restarted=checkRestart();
    settleDevices();
    proofs.pendingSeq=0;
    const unsigned seq=c.seq+1;
    c={};
    c.noticeStart=qtimerTicks();
    c.seq=seq; c.tier=gSleepRpmhMode; c.ufs=gSleepUfsMode;
#ifdef TB710FU_RPMH_TRACE
    tb710fu_rpmh_prepare(seq);
    tb710fu_a750_sleep_bind(seq);
#endif
    if (guard.lock) takeTrial(epoch,restarted);
    else { disarm(); stop(LpmContext); }
    gUfsEvidence={};
    gAhb={};
    gUfsParkRc=1; gUfsUnparkRc=1; gUfsLinkAfter=0; gLastVotesRc=0; gLastOsiRc=0;
    c.armRc=1;
    Journal::publish(Journal::Prepare);
    gWakeKnownCount=0; gWakeTemplateCount=0; gAdspWaitMs=0; gAdspAwakeMask=0;
    gPmicWakeReason=0;
    (void)ensureStatsMapped();
#ifdef TB710FU_RPMH_TRACE
    FastPath::begin(c.seq);
#endif
    Journal::statsCycle={};
    Journal::capture(Journal::statsCycle.p,qtimerTicks());
    Journal::capture(Journal::statsCycle.ddrP,qtimerTicks());
    const int depth = __atomic_load_n(&gSleepDepth, __ATOMIC_ACQUIRE);
    if (depth >= 1 || __atomic_load_n(&gSleepWakeIrq, __ATOMIC_ACQUIRE) == 1) {
        (void)ensurePmicIrqInited();
    }
    if (depth >= 3) {
        (void)ensureRpmhInited();
    }
    if (depth && gSleepUfsMode>=1 && !gPoison) {
        (void)ensureUfsMapped();
    }
    c.mapsAt=qtimerTicks();
    gAlarmRc = 1;
    const uint32_t wakeS = armcpu_sleep_wake_after(0, 0u);
    if (depth >= 1 && wakeS > 0u && gPmicAlarm.rc == 0) {
        // SM8650 C4/D4/E3 stops the local CNTV timer; use PMK8550 always-on RTC alarm for timed wake.
        c.armTicks=qtimerTicks();
        gAlarmRc = spmiAlarmSet(wakeS);
        c.armed=gAlarmRc==0;
        if (c.armed) {
            c.rtcNow=c.rtcStart=gCmp.start;
            c.rtcGoal=gCmp.target;
        }
        if (__atomic_load_n(&gAlarmState,__ATOMIC_ACQUIRE)==LostAlarm) {
            c.undo |= LpmRtc; gPoison |= LpmRtc;
        }
    }
    c.armDone=true;
    c.armRc=gAlarmRc;
    c.armedAt=qtimerTicks();
    // Readers can capture the arm result even while the control lock is held.
    Journal::publish(Journal::Prepare,true);
    // Only masked entry owns the baseline for gAfter. A cancelled prepare
    // never publishes a delta. Avoid nine redundant stats MMIO reads here.
    gHaveDelta = false;
    PrepareNotice::start(seq);
    c.handoffAt=qtimerTicks();
    prepare.hand(LpmPrepared);
}

// Returning from the board notifier is not an ACK from WindowServer.
extern "C" void tb710fu_lpm_notice_done(void) {
    if (__atomic_load_n(&gPhase,__ATOMIC_ACQUIRE)==LpmPrepared && !gCycle.noticeDone)
        gCycle.noticeDone=qtimerTicks();
}

// Verify each actual return, including inline retries. The normal call
// site is the first boot-core return hook, before the PMIC/SMEM reads.
// There are no locks or sleeping calls here. Only the masked owner can
// trigger a transfer. Armed SLEEP/WAKE slots stay idle until re-entry.
static bool quarantine(Cycle &c,int rc) {
    c.wakeProof.rc=rc;
    c.expError=WakeProof;
    c.undo|=LpmVotes;
    gPoison|=LpmVotes;
    stop(LpmTcs);
    return false;
}
static bool wakeBeforeClients(Cycle &c) {
    if (c.expError==WakeProof) return false;
    auto &p=c.wakeProof;
    if (!extended(c.experiment) || !c.calls || p.returns==c.calls) return true;
    if (c.calls!=p.returns+1 || !c.tables || !c.applied || gArmedWake.seq!=c.seq)
        return quarantine(c,-9);
    MaskedRsc io;
    const auto &l=gRscLayout;
    if (!TbRscWake::idle(io,l,p)) return quarantine(c,-10);
    if (!TbRscWake::automatic(io,l,p,experimentTable,c.calls)) {
        // Use the immutable paired plan, never a failing hardware read.
        // Repair even when the sequencer left stale completions behind.
        for (unsigned retry=0;retry<2 && !p.cleanup;++retry) {
            if (!TbRscWake::idle(io,l,p)) return quarantine(c,-10);
            p.rc=TbRscWake::replay(io,l,experimentTable,p.repair,p);
            if (!p.rc) break;
        }
        if (p.rc || p.cleanup || p.repair!=TbRscWake::mask(experimentTable.count))
            return quarantine(c,p.rc ? p.rc : -11);
        ++p.repairs;
    }
    ++p.returns;
    p.restored=p.repairs ? 2u : 1u;
    return true;
}
static void wakeStop(const Cycle &c) {
    // Only Grade 5 withdraws UFS/NoC buses (SN0/SN2/CN0). Grades 4 and 6
    // keep root-disk buses intact, so return with full diagnostic telemetry.
    Journal::publish(Journal::RestoreFailed);
    if (c.experiment == 5u) {
        panic("TB710FU unsafe RSC resume seq=%u grade=%u fresh=%x repair=%x rc=%d",
              c.seq,c.experiment,c.wakeProof.fresh,c.wakeProof.repair,c.wakeProof.rc);
    }
}

// Idempotent restore in the masked owner. An unsuccessful restore prevents
// any later deep attempt during this boot, including through runtime knobs.
static int unwindMasked() {
    auto &c=gCycle;
    if (c.tables) {
        const auto &l=gRscLayout;
        MaskedRsc io;
        auto &p=c.wakeProof;
        if (!wakeBeforeClients(c) && c.experiment==5u) return 1;
        if (extended(c.experiment) && !TbRscWake::idle(io,l,p)) {
            quarantine(c,-10);
            if (c.experiment==5u) return 1;
        }
        bool bad=false;
        for (unsigned n=0;n<2;++n) {
            tcsSetsOff();
            c.rscUnwind=n+1;
            c.rscRestored=0;
            bad=false;
            for (unsigned j=0;j<4;++j) {
                const auto at=kRscTcs+l.tcs_stride*(kSleepSet+j);
                if (rd32(gRscVa,at+l.cmd_enable)) { bad=true; continue; }
                wr32(gRscVa,at+l.wait_for_cmpl,gWaitSaved[j]);
                if (rd32(gRscVa,at+l.wait_for_cmpl)!=gWaitSaved[j]) bad=true;
                else c.rscRestored |= 1u << j;
            }
            if (!bad) break;
        }
        if (bad) c.undo |= LpmVotes;
        c.tables=bad;
        gVotesActive=0;
        if (extended(c.experiment) && (bad || !TbRscWake::idle(io,l,p))) {
            quarantine(c,bad ? -12 : -10);
            if (c.experiment==5u) return 1;
        }
    }
    if (c.expError==WakeProof && c.experiment==5u) return 1;
    if (c.deadline) {
        wr32(gRscVa,kRscCtlDataLo,c.lo);
        wr32(gRscVa,kRscCtlDataHi,c.hi);
        c.deadline=rd32(gRscVa,kRscCtlDataLo)!=c.lo || rd32(gRscVa,kRscCtlDataHi)!=c.hi;
        if (c.deadline) c.undo |= LpmDeadline;
    }
    if (c.osi) {
        c.osi=armcpu_sleep_set_osi(0u)!=0 && armcpu_sleep_set_osi(0u)!=0;
        if (c.osi) c.undo |= LpmCoord;
    }
    if ((c.ready&StorageParked) && gUfsState.parked && gUfsUnparkRc==1) {
        gUfsUnparkRc=ufsUnpark();
        if (gUfsState.clksGated) gUfsUnparkRc=ufsUnpark();
        if (gUfsUnparkRc) c.undo |= LpmLink;
    }
    releaseGpu(c);
    gPoison |= c.undo;
    return c.undo?1:0;
}
extern "C" int tb710fu_lpm_pmic_isolated(void) {
    return __atomic_load_n(&gPmicStorm,__ATOMIC_ACQUIRE)!=0u;
}

// The check is read-only with respect to the device. Leave a pending edge
// for the actual wake handler, including when it arrives during UFS park.
enum WakeReject : unsigned {
    NoReject, BadRoute, BadOwner, BadIrq, BadComparator, BadClock, TooLate, ClockDrift
};
static bool wakeReady(Cycle &c) {
    const auto reject=[&](WakeReject reason) {
        c.reject=reason;
        c.ready&=~unsigned(reason==BadRoute ? PowerRouted : AlarmVerified);
        stop(reason==BadRoute ? LpmRoute : LpmAlarm);
        return false;
    };
    const auto &a=gPmicAlarm;
    if (!gPmicArmed || tb710fu_lpm_pmic_isolated() || !gPmicKey.chn || gPmicKey.rc ||
        armcpu_sleep_force_wake_spi(0,0)!=kWakeSpiPmic || gSleepWakeIrq!=1 ||
        armcpu_sleep_deep[0]!=kSleepStates[c.depth] || !ponRouted() ||
        rd32(gPmicKey.chn,kSpmiAccEnable)!=1 || rd32(gPmicKey.chn,kSpmiIrqStatus) ||
        (a.chn && rd32(a.chn,kSpmiIrqStatus)) || foreignPending()) return reject(BadRoute);
    c.ready|=PowerRouted;
    const unsigned state=__atomic_load_n(&gAlarmState,__ATOMIC_ACQUIRE);
    if (!c.seconds) return state==FreeAlarm || reject(BadOwner);
    if (!c.armDone || !c.armed || c.armRc || state!=OwnAlarm || a.rc || !a.chn || !a.obs ||
        !gPmicClock.obs || !c.rtcStart || c.rtcGoal!=gCmp.target || c.rtcStart!=gCmp.start ||
        c.rtcGoal-c.rtcStart!=c.seconds) return reject(BadOwner);
    uint8_t v=0;
    if (rd32(a.chn,kSpmiAccEnable)!=1u || spmiRead8(a.obs,0x15u,&v) || v!=a.bit ||
        spmiRead8(a.obs,0x18u,&v) || v || spmiRead8(a.obs,0x48u,&v) || (v&1u))
        return reject(BadIrq);
    if (!alarmMatches() || spmiRead8(a.obs,0x46u,&v) || v!=uint8_t(gCmp.ctrl|0x80u) || v==255)
        return reject(BadComparator);
    uint32_t now=0;
    if (spmiRead8(gPmicClock.obs,0x46u,&v) || v==255 || !(v&0x80u) || !clockRead(now))
        return reject(BadClock);
    const auto previous=c.rtcNow;
    c.rtcNow=now;
    if (now<previous || now<c.rtcStart) return reject(BadClock);
    // The comparator has whole-second resolution. One remaining count
    // could expire immediately. Check the independent elapsed count too.
    const uint64_t ticks=qtimerTicks();
    constexpr uint64_t hz=TbSleep::Rpmh::Hz;
    if (ticks<c.armTicks) return reject(BadClock);
    const auto elapsed=ticks-c.armTicks;
    if (now>=c.rtcGoal || c.rtcGoal-now<2u || elapsed>=uint64_t(c.seconds-1u)*hz)
        return reject(TooLate);
    const uint64_t delta=uint64_t(now-c.rtcStart)*hz;
    if (elapsed>delta+hz || delta>elapsed+hz) return reject(ClockDrift);
    c.ready|=AlarmVerified;
    return true;
}

// Boot core only. Stamp the actual invocation boundary separately from
// board admission. Do not print, append to USB or take locks here.
extern "C" void tb710fu_lpm_boundary(unsigned event) {
    if (__atomic_load_n(&gPhase,__ATOMIC_ACQUIRE)!=LpmMasked) return;
    auto &c=gCycle;
    if (event==1) {
        if (!c.calls++) c.dispatch=qtimerTicks();
    } else if (event==2 || event==3) {
        if (event==2 && !c.inlineAt) c.inlineAt=qtimerTicks();
        if (event==3 && !c.resetAt) c.resetAt=qtimerTicks();
        if (extended(c.experiment) && !wakeBeforeClients(c)) wakeStop(c);
    }
}

// Called once per attempt, including every inline re-entry. ArmCpu owns
// rollback and checks GIC pending/routing again after these observer reads.
extern "C" int tb710fu_lpm_entry_ok(void) {
    auto &c=gCycle;
    if (__atomic_load_n(&gPhase,__ATOMIC_ACQUIRE)!=LpmMasked || !c.ok || c.veto || gPoison) return 0;
    ++c.checks;
    c.ready=(c.ready&~kDrivers)|driverReadiness();
    if (const unsigned veto=driverVeto(c.ready)) stop(veto);
    else if (!tb710fu_lpm_cpu_safe()) stop(LpmCpuOff);
    else if (c.devices && !checkDevices(c,true)) stop(LpmCohort);
    else if (c.experiment && !expCheck(c,true)) stop(LpmCohort);
    else if (c.depth>=3) {
        if (const int rc=rpmhVerifyArmed()) {
            gLastVotesRc=rc;
            c.ready&=~unsigned(TcsWritten);
            stop(LpmTcs);
        }
    }
    if (c.ok) (void)wakeReady(c);
    if (c.ok && extended(c.experiment)) {
        MaskedRsc io;
        TbRscWake::sample(io,gRscLayout,c.wakeProof,experimentTable.count,true);
    }
    if (c.ok && c.checks==1) Journal::publish(Journal::Allowed);
    else Journal::publish(c.checks==1 ? Journal::Entry : Journal::Allowed,true);
    return c.ok;
}
extern "C" int tb710fu_lpm_fallback(void) {
    if (__atomic_load_n(&gPhase,__ATOMIC_ACQUIRE)!=LpmMasked) return 0;
    if (gCycle.depth) stop(LpmCpuFallback);
    const auto stage=Journal::get(Journal::Stage)==Journal::Allowed ? Journal::Allowed : Journal::Entry;
    Journal::publish(stage,true);
    const int rc=unwindMasked();
    Journal::publish(stage,true);
    return rc;
}

// Masked boot-core context (secondary cores already CPU_OFF): arm OSI + UFS park + RPMh sleep TCS.
extern "C" void tb710fu_lpm_enter_masked(void) {
    LpmExclusive enter(LpmPrepared);
    if (!enter.owns) return;
    enter.hand(LpmMasked);
    auto &c=gCycle;
    c.maskedAt=qtimerTicks();
    c.entered=1;
    const int depth=int(c.depth), rpmhMode=int(c.tier), ufsMode=int(c.ufs);
    readSocModes(gBefore);
    c.begin=qtimerTicks();
    sample(c.first);
    c.ready=driverReadiness();
    Journal::publish(Journal::Entry);
    if (!depth) return;
    if (const unsigned veto=driverVeto(c.ready)) { stop(veto); return; }
    if (gPoison) { stop(LpmPoison); return; }
    if (c.devices && !checkDevices(c,false)) { stop(LpmCohort); return; }
    if (c.experiment && !expCheck(c,false)) { stop(LpmCohort); return; }
    if (!wakeReady(c)) return;
    if (!tb710fu_lpm_cpu_safe()) { stop(LpmCpuOff); return; }
    c.ready|=CoresOff;
    if (depth>=3 && (!gRpmhReady || !gRscVa)) { stop(LpmMapping); return; }
    if (ufsMode >= 1) {
        gUfsParkRc = ufsPark(ufsMode);
        if (gUfsParkRc) { stop(LpmPark); return; }
        c.ready|=StorageParked;
    }
    bool osiOk = false;
    if (depth >= 2) {
        // Match Opd2515SleepPlan.h: toggle 0 -> 1 with bounded retry so Gunyah confirms all
        // secondary vCPUs are OFF before entering cluster/SoC sleep.
        int32_t rc = -1;
        for (uint32_t tries = 0u; tries < 60u; ++tries) {
            rc = armcpu_sleep_set_osi(0u);
            if (rc == 0) rc = armcpu_sleep_set_osi(1u);
            if (rc != -3) break;
            spinUs(50u);
        }
        gLastOsiRc = rc;
        osiOk = (rc == 0);
        c.osi=osiOk;
        if (osiOk) c.ready|=OsiEnabled;
        if (!osiOk) { stop(LpmOsi); (void)unwindMasked(); return; }
    }
    if (depth >= 3 && gRpmhReady) {
        // Always inform AOP/RPMh that APPS has no immediate scheduled wakeup (~0ULL).
#ifdef TB710FU_RPMH_TRACE
        FastPath::sampleAt(0u);
#endif
        c.lo=rd32(gRscVa,kRscCtlDataLo);
        c.hi=rd32(gRscVa,kRscCtlDataHi);
        // Low can legitimately be all ones. High has reserved bits and
        // cannot be all ones. Keep the old pair for a partial-write undo.
        c.deadline=c.hi!=UINT32_MAX;
        if (!c.deadline || !rscWriteNextWake(~0ULL)) {
            gLastVotesRc=-20;
            stop(LpmTcs); (void)unwindMasked(); return;
        }
        // DDR-only can coincide with the ADSP going idle. Waiting for
        // APSS here would deadlock the last running core. Unknown peers
        // remain unknown; wider active votes require positive ADSP proof.
        if (rpmhMode<2 && !c.experiment) gAdspAwakeMask=subsAwakeMask();
        if (rpmhMode >= 1 && osiOk) {
            // Wait briefly for ADSP to rest before dropping bus/rail votes (prevents ADSP hang).
            const bool adspRest = (rpmhMode >= 2 || c.experiment) ? waitAdspRest() : true;
            // Never drop main CX/MX rails if UFS park was requested and failed.
            if ((c.known&2u) && !(c.awake&2u)) c.ready|=AdspRest;
            const bool ufsOk = (rpmhMode < 3) || (ufsMode && gUfsParkRc==0);
            if (adspRest && ufsOk) {
                if ((c.devices&GpuA) && !sealDevice(c)) {
                    stop(LpmCohort); (void)unwindMasked(); return;
                }
                if (c.experiment && !freezeExperiment(c)) {
                    stop(LpmCohort); (void)unwindMasked(); return;
                }
                const int rc = tcsSetsWrite();
                gLastVotesRc = rc;
                if (rc > 0) { gVotesActive=1u; c.ready|=TcsWritten; }
            } else {
                gLastVotesRc = !adspRest ? -110 : -111;
                stop(!adspRest ? LpmAdsp : LpmPark);
            }
        }
        if (rpmhMode && !gVotesActive) { stop(LpmTcs); (void)unwindMasked(); return; }
    }
    if ((c.ready&c.required)!=c.required) { stop(LpmCohort); (void)unwindMasked(); return; }
    c.ok=true;
    // The table is ready. Stage 3 belongs to the final per-attempt gate.
#ifdef TB710FU_RPMH_TRACE
    FastPath::sampleAt(1u);
#endif
    Journal::publish(Journal::Entry,true);
}

// Preserve both children before either is cleared. Bit 2 denotes an
// unreadable PIC or an additional child on one of these APIDs.
static unsigned observedChildren() {
    unsigned bits=0;
    const auto observe=[&](const PmicSrc &src,unsigned bit) {
        if (!src.chn || src.rc) return;
        const uint32_t st=rd32(src.chn,kSpmiIrqStatus);
        if (st>=0xffu || (st&~uint32_t(src.bit))) bits|=4u;
        if (st<0xffu && (st&src.bit)) bits|=bit;
    };
    observe(gPmicKey,1);
    observe(gPmicAlarm,2);
    gCycle.irqBits|=bits;
    return bits;
}

// Called from checkStandbyPower(513) on PMIC0 SPMI arbiter wake IRQ.
// Returns 1=power key, 2=RTC alarm, 0=spurious/foreign.
extern "C" int tb710fu_lpm_pmic_should_wake(void) {
    if (!gPmicArmed || __atomic_load_n(&gPhase,__ATOMIC_ACQUIRE)!=LpmMasked) return 0;
    const unsigned bits=observedChildren();
    if (bits&1u) {
        if (!clearChild(gPmicKey)) gCycle.undo|=LpmKey;
        gPmicWakeReason = 1u;
        return 1;
    }
    if ((bits&2u) && gCycle.armed && alarmFired()) {
        if (!spmiAlarmOff()) gCycle.undo|=LpmRtc;
        gCycle.armed=false; gAlarmRc=1;
        gPmicWakeReason = 2u;
        return 2;
    }
    (void)foreignPending();
    return 0;
}

// Masked boot-core context right after wake (inline or reset-vector sleepDeepFinish).
extern "C" void tb710fu_lpm_exit_masked(void) {
    if (__atomic_load_n(&gPhase,__ATOMIC_ACQUIRE)!=LpmMasked) return;
    auto &c=gCycle;
    if (extended(c.experiment) && !wakeBeforeClients(c)) wakeStop(c);
    c.wake=gPmicWakeReason;
    const unsigned pendingBits=gPmicArmed ? observedChildren() : 0u;
    sample(c.last);
    c.end=qtimerTicks();
    Journal::publish(Journal::Returned);
#ifdef TB710FU_RPMH_TRACE
    if (c.tables) FastPath::sampleAt(2u);
#endif
    if (c.armed) {
        if (!spmiAlarmOff()) c.undo |= LpmRtc;
        c.armed=false; gAlarmRc=1;
    }
    if ((pendingBits&1u) && !clearChild(gPmicKey)) c.undo|=LpmKey;
    (void)unwindMasked();
    // Publish the fault before secondary status reads can block on MMIO.
    if (c.undo) {
        c.ok=false;
        Journal::publish(Journal::RestoreFailed);
        if (c.expError==WakeProof) wakeStop(c);
    }
    readSocModes(gAfter);
    gHaveDelta=gStatsVa!=nullptr;
#ifdef TB710FU_RPMH_TRACE
    if (!c.undo) FastPath::sampleAt(3u);
#endif
    if (!c.undo) Journal::publish(Journal::Restored);
    __atomic_store_n(&gPhase,LpmExited,__ATOMIC_RELEASE);
}

// Authorize only a subsequent explicit selection. No code here queues a
// trial. A failed, missing, or incomparable sample cannot unlock level 3.
static void recordExperiment(const Cycle &c) {
    const unsigned level=c.experiment;
    if (!level && c.requested!=300060u && c.requested!=301800u) return;
    const bool ok=c.entered && c.ok && !c.veto && !c.undo && c.calls && c.dispatch &&
        (c.inlineAt || c.resetAt) && c.depth==3 && c.tier==1 && c.ufs==2 &&
        c.wake==2 && c.irqBits==2 && !gUfsParkRc && !gUfsUnparkRc &&
        c.checks==c.calls && c.calls==Journal::get(Journal::Attempts) &&
        !Journal::get(Journal::Errors) &&
        c.calls==Journal::get(Journal::Inlines)+Journal::get(Journal::Powerdowns) &&
        c.rscRestored==15 && c.rscPayload==c.checks+2 && c.rscArmed==c.checks+1 &&
        (!level || (c.applied && !c.expError)) &&
        c.end>c.begin && c.end-c.begin>=uint64_t(c.seconds/2)*19200000u;
    if (c.devices || c.gpuMode) {
        // A PL389 module cannot manufacture the two PL388 zero-domain
        // observations. A separate proof admits only this tested subset.
        if (ok && !c.deviceError && c.seconds==60 && !recoveryFaults() &&
            (!c.gpuMode || c.gpuRestored) &&
            c.deviceDone==(c.devices&3u)) {
            proofs.pendingSeq=c.seq; proofs.pendingCode=c.devices; proofs.pendingGrade=level;
            proofs.pendingGpu=c.gpuMode;
            settleDevices();
        }
        return;
    }
    if (!level && c.requested==301800u) {
        proofs.baselineAfter=(ok && proofs.lastSeq && proofs.lastSeq+1u==c.seq) ? c.seq : 0;
        return;
    }
    if (extended(level)) {
        history.record(level,ok,false,false);
        return;
    }
    if (!ok) { history.record(level,false,false,false); return; }
    const auto &s=Journal::statsCycle;
    bool flat=true, growth=false;
    for (unsigned i=0;i<3;++i) {
        const auto measure=[&](const TbSleep::StatsRaw::Edge &a,const TbSleep::StatsRaw::Edge &b,uint64_t ticks) {
            const char *v=TbSleep::StatsRaw::change(a,b,i,ticks);
            if (strcmp(v,"flat") && strcmp(v,"zero")) flat=false;
            if (!strcmp(v,"growth") || !strcmp(v,"interval")) growth=true;
        };
        measure(s.e,s.r,c.end-c.begin);
        measure(s.p,s.f,s.f.value.clock-s.p.value.clock);
    }
    history.record(level,true,flat,growth);
}

extern "C" void tb710fu_lpm_devices_finish(void) {
    const unsigned seq=__atomic_load_n(&gFinishDevices,__ATOMIC_ACQUIRE);
    if (!seq) return;
    ControlLock guard;
    const unsigned phase=__atomic_load_n(&gPhase,__ATOMIC_ACQUIRE);
    if (guard.lock && seq==gCycle.seq && (phase==LpmExited || phase==LpmPrepared) &&
        __atomic_load_n(&gFinishDevices,__ATOMIC_ACQUIRE)==seq) {
        LpmExclusive finish(phase);
        if (finish.owns) { finishDevices(gCycle); finish.hand(phase); }
    }
}

static void complete(bool fromPM,bool cancelled) {
    LpmExclusive end(LpmExited);
    if (!end.owns) {
        if (!fromPM) return;
        // Only WillNotSleep can cancel an unconsumed reservation. A late
        // HasPoweredOn may follow key-worker completion and a new booking.
        if (cancelled && (gBClaim || gGpuMode || gDevices || gExperiment || gConfirmedSeq) &&
            __atomic_load_n(&gPhase,__ATOMIC_ACQUIRE)==LpmIdle) {
            stage(0,nextNotice());
            return;
        }
        unsigned phase=LpmPrepared;
        if (!__atomic_compare_exchange_n(&gPhase,&phase,LpmEditing,false,__ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE))
            return;
        end.owns=true;
        stop(LpmCancelled);
        if (gCycle.armed) {
            if (!spmiAlarmOff()) {gCycle.undo |= LpmRtc; gPoison |= LpmRtc;}
            gCycle.armed=false; gAlarmRc=1;
        }
    }
    disarm();
    releaseExperiment(gCycle);
    if (gCycle.gpuAttempt) {
        // All PM and key-worker exits call sleep_resume before completing.
        // Consume its matching receipt here, never in unwindMasked().
        const int result=tb710fu_a750_slumber_restored(gCycle.seq,gCycle.gpuMode);
        gCycle.gpuRestored=result==1 || result==2;
        // A safe warm rebuild with no proof of A3 collapse is not a
        // witnessed success. Never promote that profile to a long trial.
        if (result==2) stop(LpmGpu);
        if (!gCycle.gpuRestored) {
            gCycle.ok=false;
            gCycle.undo|=LpmGpuRestore;
            gPoison|=LpmGpuRestore;
        }
    }
    if (gCycle.devices) {
        __atomic_store_n(&gBusInterest,0u,__ATOMIC_RELEASE);
        finishDevices(gCycle);
    }
    if (gCycle.undo) {
        if (!gCycle.entered || gCycle.devices || gCycle.gpuAttempt) Journal::publish(Journal::RestoreFailed);
    } else {
        if (gCycle.entered && gCycle.ok && !gCycle.veto) {
            Journal::capture(Journal::statsCycle.f,qtimerTicks());
            Journal::capture(Journal::statsCycle.ddrF,qtimerTicks());
        }
        recordExperiment(gCycle);
        Journal::publish(gCycle.entered ? Journal::Finished : Journal::Cancelled);
    }
}
extern "C" void tb710fu_lpm_complete(bool cancelled=false) {
    ControlLock guard;
    complete(true,cancelled);
#ifdef TB710FU_RPMH_TRACE
    // The worker may have published Finished before the PM notification.
    // Record restored votes here, never while reading a changing cycle.
    using namespace Journal;
    const auto before=__atomic_load_n(&generation,__ATOMIC_ACQUIRE);
    if (before&1u) return;
    const unsigned seq=get(Seq), step=get(Stage), veto=get(Journal::Veto), undo=get(Undo);
    __atomic_thread_fence(__ATOMIC_ACQUIRE);
    if (seq && before==__atomic_load_n(&generation,__ATOMIC_RELAXED) &&
        (step==Finished || step==Cancelled || step==RestoreFailed))
        tb710fu_rpmh_complete(seq,veto,undo);
#endif
}
extern "C" void tb710fu_lpm_after_wake(void) { ControlLock guard; complete(false,false); }
