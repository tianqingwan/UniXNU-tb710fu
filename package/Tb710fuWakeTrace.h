// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include <stdint.h>

// Passive SM8650 observations shared with the pinned ArmCpu overlay. No writes
// to hardware, new interrupt acknowledgements, timer operations or wake votes.
// Masks use bit 0 = PMIC summary (not necessarily PON), bit 1 = folio.
namespace TbWake {
constexpr uint32_t Timer = 27, Pmic = 513, Cover = 656;
constexpr uint32_t pin(uint32_t id) { return id == Pmic ? 1u : id == Cover ? 2u : 0u; }
constexpr bool regular(uint32_t id) { return id < 1020 || (id >= 8192 && id != 0xffffff); }
inline uint32_t mask(const uint32_t *banks, unsigned words) {
    if (!banks) return 0;
    return (words > Pmic / 32 ? ((banks[Pmic / 32] >> (Pmic % 32)) & 1u) : 0u) |
           (words > Cover / 32 ? ((banks[Cover / 32] >> (Cover % 32)) & 1u) << 1 : 0u);
}

struct Gic {
    uint32_t lines, valid, attached, group1, enabled, pending, active, edge, boot, any, routeValid;
    // Readers only accept the two board INTIDs, never an INTID from HPPIR.
    template <class R32, class R64>
    void line(uint32_t id, uint64_t bootAffinity, bool hasHandler, R32 rd, R64 route) {
        const uint32_t bit = pin(id);
        if (!bit || id >= lines || lines > 1024) return;
        const unsigned bank = (id / 32) * 4, select = 1u << (id % 32);
        valid |= bit;
        if (hasHandler) attached |= bit;
        if (rd(0x80 + bank) & select) group1 |= bit;
        if (rd(0x100 + bank) & select) enabled |= bit;
        if (rd(0x200 + bank) & select) pending |= bit;
        if (rd(0x300 + bank) & select) active |= bit;
        if (rd(0xc00 + (id / 16) * 4) & (2u << (2 * (id % 16)))) edge |= bit;
        const uint64_t affinity = route(0x6000 + 8 * id);
        if (affinity == UINT64_MAX) return;
        routeValid |= bit;
        if (affinity & (1ull << 31)) any |= bit;
        else if ((affinity & 0xff00ffffffULL) == bootAffinity) boot |= bit;
    }
};

// PL371+ records may have a nonzero requested mask. Keep the real pre-sleep
// GIC enable mask separate from any temporary enables in the boot CPU wait.
constexpr unsigned KeyBit = 1, LidBit = 2, Both = KeyBit | LidBit;
constexpr uint32_t lineId(unsigned bit) { return bit == KeyBit ? Pmic : Cover; }
constexpr bool irqOption(unsigned mode) { return mode != 0 && !(mode & ~Both); }
enum class Proof : uint8_t { None, PonLatch, CoverHigh, PollLatch, RtcAlarm };
struct IrqStep {
    uint32_t requested, registered, eligible, programmed, armed, muted, restoreFailed;
    uint32_t blocked, touched, ponEnabled, summaryWord, retryTick;
    bool retried, coverStillClosed, hallLevel, hallSkip;
    uint32_t hpFirst, hpRechecks, hpDt, hallCfg, hallGpio;
    uint32_t picBits, latch, foreign, readFailures, acked, rejects, flags;
    Proof proof;
    uint32_t attributed, retirePre, retireSafe, retireClear, retirePost, retireLate, retireWord;
    // CPU-interface evidence is independent of the timer ACK race (acked).
    // UINT32_MAX means no operation. SGI 0 is a valid IAR result.
    uint32_t tailHp, tailIar, tailEoi;
    uint32_t tailQuiet, tailVeto, tailSync, tailFirst, tailAgain, tailRetry, tailStuck, tailBad;
    uint32_t tailReads, tailTicks, tailHold; // CNTVCT ticks, 19.2 MHz
};

// Written only by the masked boot CPU. Indexes are 1-based. A zero index
// means "not seen", distinct from interrupt 0. The first valid interrupt,
// first candidate and the interrupt ending the wait need not be the same.
struct Wait {
    Gic entry, afterRelease;
    IrqStep irq;
    uint32_t listed, saved, kept, count, periodic;
    uint32_t observations, firstRaw, firstValid, validAt, lastRaw;
    uint32_t direct, directAt, directSeen, timerScans, pending, pendingAt, pendingSeen;
    uint32_t newPending, firstRise, riseAt, keptPending, together, lastPending, lastSelected;
    uint32_t pendingSeenLast;
    uint32_t finalId, reason, completed;
    uint32_t trialState, alarmPic, alarmLatch;

    const Gic &activation(unsigned bit) const {
        return bit == KeyBit && irq.retryTick ? afterRelease : entry;
    }
    void observe(uint32_t id) {
        ++observations;
        if (observations == 1) firstRaw = id;
        if (!validAt && regular(id)) { firstValid = id; validAt = observations; }
        directSeen |= pin(id);
        if (!directAt && pin(id)) { direct = id; directAt = observations; }
        lastRaw = id;
        lastPending = 0;
        lastSelected = 0;
    }

    // A masked ISPENDR bit is evidence only. Keep both candidates, even
    // when the old lowest-numbered-source policy returns just one of them.
    void scan(const uint32_t *banks, const uint32_t *keep, unsigned words, uint32_t selected) {
        const uint32_t bits = mask(banks, words);
        const uint32_t previous = timerScans ? pendingSeenLast : entry.pending;
        ++timerScans;
        if (bits && !pendingAt) { pending = bits; pendingAt = observations; }
        pendingSeen |= bits;
        const uint32_t rising = bits & ~previous & entry.valid;
        if (rising && !riseAt) { firstRise = rising; riseAt = observations; }
        newPending |= rising;
        keptPending |= bits & mask(keep, words);
        if (bits == 3) ++together;
        pendingSeenLast = lastPending = bits;
        lastSelected = selected;
    }
};

enum class Input : uint8_t { None, Power, Lid, Rtc };
struct Samples {
    uint32_t rounds, lidSamples, powerSamples, errors, held, releaseAt;
    uint32_t firstAt, candidateAt, finalAt, lastErrorAt, volumeDown;
    int32_t lastError;
    Input first, candidate, confirmed;
    bool prepared, lidMapped, closed;
    void begin(bool mapped, bool shut) {
        *this = {};
        prepared = true;
        lidMapped = mapped;
        closed = mapped && shut;
    }
    void see(Input source, bool eligible, bool accepted) {
        if (!firstAt) { firstAt = rounds; first = source; }
        if (eligible && !candidateAt) { candidateAt = rounds; candidate = source; }
        if (accepted) { finalAt = rounds; confirmed = source; }
    }
    // No invented timer ticks for an IRQ that arrived between polls.
    void accept(Input what, bool onTimer) {
        unsigned tick = onTimer ? rounds : 0;
        if (first == Input::None) { first = what; firstAt = tick; }
        if (candidate == Input::None) { candidate = what; candidateAt = tick; }
        confirmed = what;
        finalAt = tick;
    }
    void lid(bool open, bool accepted) {
        ++lidSamples;
        if (open) see(Input::Lid, true, accepted);
    }
    void power(int rc, bool down, bool volume, bool released, bool accepted) {
        ++powerSamples;
        if (rc != 0) { ++errors; lastErrorAt = rounds; lastError = rc; return; }
        if (volume) ++volumeDown;
        if (!down && !releaseAt) releaseAt = rounds;
        if (!down) return;
        if (!released) ++held;
        see(Input::Power, released, accepted);
    }
};
} // namespace TbWake

extern "C" void tb710fu_arm_trace_install(TbWake::Wait *storage);
extern "C" void tb710fu_arm_trace_gic(TbWake::Gic *out);
