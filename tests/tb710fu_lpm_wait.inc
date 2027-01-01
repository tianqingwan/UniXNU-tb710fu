// SPDX-License-Identifier: BSD-2-Clause-Patent
// Replaced hardware boundaries only. Both wait exits and PM snapshots come
// directly from the transformed ArmCpu driver.
#include "ArmCpuSleep.h"
#include "Tb710fuBootWait.h"
#include <cassert>
#include <cstdio>
#include <cstring>

static volatile struct armcpu_sleep_stats armcpu_sleep_stats;
static volatile uint32_t armcpu_sleep_deep[8];
// @state@

enum class Mode { Standby, Inline, Reset, Reject, Denied, Expire, NoContext, NoReset,
                  NoPmic, BadRoute, Lost, ErrorWake, CpuOff, CpuLate, Fast, Slow,
                  Rollback, Mask, Lpi, Unarmed, NoGic, SyncFailed, Early,
                  Isolated, IsolatedDeep, Pending, LatePending, LateVeto };
static Mode mode;
constexpr uint32_t kVirtualTimerPpi = 27, ARMCPU_SMP_SLOT_MASK = 7, ARMCPU_PSCI_FN_CPU_SUSPEND = 0xc4000001;
static uint32_t gDist, gSleepForceWakeSpi, gCoreOnlineMask, gSpiUsed, gBootLogicalId,
                gSpiSleepPendingRestore, gSpiCpuArg, gSmpSpiReady;
static struct {uint32_t id;} gSpi[1];
static uint64_t gBootAffinity, route;
static uint64_t now, deadline;
static uint32_t enabled[32], pendingId, group1, waits, calls, prepared, restored, released;
static char LowResetVectorBase[1], ResetHandlerData[1], const_boot_args[1];
static void cleanToMemory(const void *, size_t) {}
static void restoreGicAfterPowerdown(uint64_t *) {group1 = 0;}
static uint64_t counter() {return now;}
static bool waitClear(unsigned, unsigned, unsigned) {return mode != Mode::SyncFailed;}
static void write32(unsigned, unsigned off, uint32_t value) {
    if (mode == Mode::Isolated || mode == Mode::IsolatedDeep)
        assert(off != 0x140 || !(value & 2u));
    if (off >= 0x180) enabled[(off-0x180)/4] &= ~value;
    else enabled[(off-0x100)/4] |= value;
}
static void write64(unsigned, unsigned off, uint64_t value) {
    assert(mode != Mode::Isolated && mode != Mode::IsolatedDeep);
    assert(off == 0x6000 + 8*513);
    route = mode == Mode::BadRoute ? 0x80000000u : value;
}
static uint64_t read64(unsigned, unsigned off) {
    assert(off == 0x6000 + 8*513);
    return route;
}
static uint32_t read32(unsigned, unsigned off) {
    if (off == 4) return 31;
    if (off >= 0x200) return ((pendingId == 513 || mode == Mode::Pending ||
                              (mode == Mode::LatePending && calls)) && off == 0x240) ? 2u : 0u;
    assert(off >= 0x100 && off < 0x180);
    return enabled[(off-0x100)/4];
}
static void sleepArmTimer(uint64_t at) {deadline = at;}
static void sleepAcknowledge() {pendingId = 1023;}
static void prepare() {
    assert(!prepared++ && tb710fu_lpm_cpu_safe());
    if (mode == Mode::CpuOff) ++armcpu_sleep_stats.cpu_off_failures;
    assert(bool(tb710fu_lpm_cpu_safe()) == (mode != Mode::CpuOff));
}
static void restore() {assert(!restored++); gSleepWakeAfterS = 0;}
static int shouldWake(uint32_t id) {
    return (id == 513 && mode != Mode::Mask) ||
           (id == 27 && (mode == Mode::Standby || mode == Mode::Isolated));
}
static int tb710fu_lpm_pmic_isolated() {return mode == Mode::Isolated || mode == Mode::IsolatedDeep;}
static int tb710fu_lpm_entry_ok() {
    assert(prepared && !released);
    if (mode == Mode::LateVeto && calls) return 0;
    return mode != Mode::Denied && mode != Mode::Rollback;
}
static int tb710fu_lpm_fallback() {assert(prepared && !released++); return mode == Mode::Rollback;}
static void modelWfi() {
    assert(group1 && ++waits <= 20 && deadline != ARMCPU_SLEEP_NEVER && deadline > now);
    assert(mode == Mode::Standby || mode == Mode::Isolated || released);
    if (tb710fu_lpm_pmic_isolated()) assert(!(enabled[16]&2u));
    assert(deadline - now <= gCounterHz / 10);
    now = deadline;
    pendingId = 27;
}
struct Reset {};
static int64_t psciCall(bool, unsigned, unsigned state, uint64_t entry, unsigned) {
    assert(group1 && ++calls <= 4096 && !released && prepared);
    assert(state == gSleepPsciState && entry == gSleepResetEntry && gSleepDeepPending);
    assert(deadline == armcpu_sleep_deadline(1, gSleepWakeAfterS, gCounterHz));
    switch (mode) {
        case Mode::LateVeto: case Mode::LatePending: case Mode::Fast: ++now; return 0;
        case Mode::Slow: now += gCounterHz / 100; return 0;
        case Mode::Lost: enabled[16] = 0; return 0;
        case Mode::CpuLate: ++armcpu_sleep_stats.cpu_off_failures; return 0;
        case Mode::Reject: case Mode::Expire: return -3;
        case Mode::ErrorWake: pendingId=513; return -2;
        case Mode::Inline: case Mode::Reset:
            now += 15*gCounterHz; pendingId=513;
            if (mode == Mode::Reset) throw Reset{};
            return 0;
        case Mode::Mask: case Mode::Lpi:
            now += gCounterHz / 1000;
            pendingId = mode == Mode::Lpi ? 8192 : 513;
            return 0;
        case Mode::Early: pendingId=513; return 0;
        default: assert(false); return -1;
    }
}
// @spi@
static unsigned dispatched, directReturn, vectorReturn;
static void tb710fu_lpm_boundary(unsigned event) {
    if (event==1) ++dispatched;
    else if (event==2) ++directReturn;
    else { assert(event==3); ++vectorReturn; }
}
// @wait@

static void exercise(Mode test, TbSleep::Block why, unsigned expectedCalls, unsigned expectedWaits) {
    using namespace TbSleep;
    mode = test;
    gDist = test != Mode::NoGic;
    gSleepEnabled = true;
    gIdleLatencyNs = 0;
    (void)gSleepEnabled;
    (void)gIdleLatencyNs;
    group1 = prepared = restored = released = calls = waits = 0;
    dispatched = directReturn = vectorReturn = 0;
    pendingId = 1023;
    std::memset(enabled, 0, sizeof(enabled));
    enabled[11] = 0x1000;
    if (test == Mode::Isolated) enabled[16]=2u; // stale enable snapshot
    gCounterHz = 19200000;
    deadline = ARMCPU_SLEEP_NEVER;
    now = 1;
    static const armcpu_sleep_board board{prepare,shouldWake,restore,nullptr,0,nullptr,0};
    ArmcpuSleepDeepContext ctx{};
    gSleepDeep = test == Mode::NoContext ? nullptr : &ctx;
    gSleepResetEntry = test == Mode::NoReset ? 0 : 4096;
    gSleepForceWakeSpi = test == Mode::NoPmic || test == Mode::Unarmed ? 0 : 513;
    gSleepBoard = test == Mode::Unarmed ? nullptr : &board;
    gSleepPsciState = test == Mode::Standby || test == Mode::Isolated ? 0 :
                      test == Mode::Reset ? 0x40000004 : 0x0100c344;
    const unsigned wake = test == Mode::Expire ? 1 : test == Mode::Reset || test == Mode::Inline ? 15 : 0;
    gSleepWakeAfterS = wake;
    BootWait pre{}, post{};
    tb710fu_boot_wait_read(&pre);
    try { sleepBootWait(); }
    catch (const Reset &) {
        assert(gSleepDeepPending && mode==Mode::Reset);
        gSleepDeepPending = 0;
        sleepDeepFinish();
    }
    tb710fu_boot_wait_read(&post);
    const WaitDelta d = WaitDelta::between(pre, post);
    assert(deadline == ARMCPU_SLEEP_NEVER && armcpu_sleep_stats.phase == 5 && !group1);
    assert(enabled[11] == 0x1000 && !enabled[16]);
    assert(calls == expectedCalls && calls == d.attempts && d.powerdowns == (test == Mode::Reset));
    assert(dispatched == calls && vectorReturn == d.powerdowns && directReturn+vectorReturn == calls);
    if (waits != expectedWaits || post.last.wfi != waits || post.last.block != why)
        fprintf(stderr, "mode=%u waits=%u/%u expected=%u block=%u expected=%u\n",
                unsigned(test), waits, post.last.wfi, expectedWaits, unsigned(post.last.block), unsigned(why));
    assert(waits == expectedWaits && post.last.wfi == waits && post.last.block == why);
    if (test == Mode::NoGic || test == Mode::Unarmed) {
        assert(!prepared && !restored && !released); return;
    }
    assert(post.requested == gSleepPsciState && post.state == (calls ? gSleepPsciState : 0));
    assert(post.timedWakeS == wake && post.last.start == 1 && post.elapsed == now - 1);
    assert(prepared && restored && released == (why != Block::Disabled && why != Block::None));
    if (waits) assert(post.last.periodic);
    if (test == Mode::Mask) assert(armcpu_sleep_stats.masked == 1);
    if (test == Mode::Pending || test == Mode::LatePending)
        assert(armcpu_sleep_stats.last_reason == ArmcpuWakeSource && armcpu_sleep_stats.last_intid == 513);
    if (test == Mode::Rollback || test == Mode::Lpi) assert(armcpu_sleep_stats.last_reason == ArmcpuWakeStorm);
    if (test == Mode::ErrorWake || test == Mode::Reject || test == Mode::Expire) assert(d.errors == 1);
    const char *path = d.path(post.last.wfi, isFallback(why));
    if (test == Mode::Reset) assert(!std::strcmp(path,"psci_powerdown"));
    else if (calls) assert(!std::strcmp(path, waits?"psci_then_wfi":"psci_inline"));
    else if (waits) assert(!std::strcmp(path,"wfi"));
}
int main() {
    using TbSleep::Block;
    exercise(Mode::Standby,Block::Disabled,0,1);
    exercise(Mode::Reject,Block::PsciError,1,20);
    exercise(Mode::Expire,Block::PsciError,1,10);
    exercise(Mode::ErrorWake,Block::PsciError,1,0);
    exercise(Mode::Denied,Block::LpmVeto,0,20);
    exercise(Mode::NoContext,Block::NoContext,0,20);
    exercise(Mode::NoReset,Block::NoReset,0,20);
    exercise(Mode::NoPmic,Block::LostWake,0,20);
    exercise(Mode::BadRoute,Block::LostWake,0,20);
    exercise(Mode::Lost,Block::LostWake,1,20);
    exercise(Mode::SyncFailed,Block::LostWake,0,20);
    exercise(Mode::CpuOff,Block::CpuOff,0,20);
    exercise(Mode::CpuLate,Block::CpuOff,1,20);
    exercise(Mode::Fast,Block::Churn,32,20);
    exercise(Mode::Slow,Block::Churn,4096,20);
    exercise(Mode::Rollback,Block::Rollback,0,0);
    exercise(Mode::Mask,Block::LostWake,ARMCPU_SLEEP_STORM_LIMIT,20);
    exercise(Mode::Lpi,Block::None,ARMCPU_SLEEP_STORM_LIMIT,0);
    exercise(Mode::Unarmed,Block::Unarmed,0,0);
    exercise(Mode::NoGic,Block::NoGic,0,0);
    exercise(Mode::Inline,Block::None,1,0);
    exercise(Mode::Early,Block::None,1,0);
    exercise(Mode::Reset,Block::None,1,0);
    exercise(Mode::Isolated,Block::Disabled,0,1);
    exercise(Mode::IsolatedDeep,Block::LostWake,0,20);
    exercise(Mode::Pending,Block::LostWake,0,1);
    exercise(Mode::LatePending,Block::LostWake,1,1);
    exercise(Mode::LateVeto,Block::LpmVeto,1,20);
    puts("PASS 28 generated waits including isolation, pending, late veto, reset and restore");
}
