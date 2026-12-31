// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include <stdint.h>

// Shared with the pinned ArmCpu build overlay. Do not change the upstream
// armcpu_sleep_board, armcpu_sleep_stats or armcpu_sleep_deep[] ABI.
namespace TbSleep {
enum class Block : uint32_t {
    None, NoGic, Unarmed, Disabled, NoContext, NoReset, NoTickHook, TickRefused, PsciError, TrialBlocked, TrialFallback,
    LostWake, CpuOff, Churn, LpmVeto, Rollback
};

inline bool isFallback(Block b) {
    return b == Block::TrialFallback || b == Block::LostWake || b == Block::CpuOff ||
           b == Block::Churn || b == Block::LpmVeto || b == Block::Rollback;
}

struct WaitMark {
    Block block;
    uint32_t wfi;       // actual completed WFI instructions, last boot-core wait only
    uint32_t periodic;  // a board tick was requested, even if PSCI was disabled
    uint32_t armedSpi = 0;  // at least one non-timer wake interrupt actually kept
    uint64_t start = 0; // First sample in the current wait.
    uint32_t trialRequest = 0, trialState = 0, trialSeconds = 0;
};

struct BootWait {
    WaitMark last;
    uint32_t state, attempts, powerdowns, inlineReturns, errors;
    int32_t lastRc;
    uint64_t elapsed = 0;
    uint32_t hz = 0, requested = 0, timedWakeS = 0;
    bool context = false, resetEntry = false, suspendHook = false, resumeHook = false;
};

inline const char *blockName(Block b) {
    switch (b) {
        case Block::NoGic: return "no_gic";
        case Block::Unarmed: return "no_wake_source";
        case Block::Disabled: return "psci_disabled";
        case Block::NoContext: return "no_context";
        case Block::NoReset: return "no_reset_entry";
        case Block::NoTickHook: return "no_tick_suspend";
        case Block::TickRefused: return "tick_refused";
        case Block::PsciError: return "psci_error";
        case Block::TrialBlocked: return "trial_blocked";
        case Block::TrialFallback: return "trial_fallback";
        case Block::LostWake: return "wake_lost";
        case Block::CpuOff: return "cpu_off";
        case Block::Churn: return "early_returns";
        case Block::LpmVeto: return "lpm_veto";
        case Block::Rollback: return "rollback";
        default: return "none";
    }
}

// Only describe the path of a single completed wait. An inline failure can
// end immediately on an interrupt without ever reaching the fallback WFI.
struct WaitDelta {
    uint32_t attempts, powerdowns, inlines, errors;
    static WaitDelta between(const BootWait &a, const BootWait &b) {
        return {b.attempts - a.attempts, b.powerdowns - a.powerdowns,
                b.inlineReturns - a.inlineReturns, b.errors - a.errors};
    }
    const char *path(uint32_t wfi, bool trialFallback = false) const {
        if (attempts != powerdowns + inlines || powerdowns > 1 || errors > inlines ||
            errors > 1 || (powerdowns && (errors || wfi)) || (wfi && inlines && !errors && !trialFallback))
            return "inconsistent";
        if (powerdowns) return "psci_powerdown";
        if (inlines) return wfi ? "psci_then_wfi" : "psci_inline";
        return wfi ? "wfi" : "unknown";
    }
};
} // namespace TbSleep

extern "C" void tb710fu_boot_wait_read(TbSleep::BootWait *out);
