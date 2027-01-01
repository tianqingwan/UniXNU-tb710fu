// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include "Tb710fuBootWait.h"
#include "Tb710fuSleepVotes.h"

namespace TbSleep {
namespace Rpmh {
// TB710FU pineapple vendor DT, qcom,rpmh-stats-v4. Only the three
// 32-byte sleep records. The separate DDR frequency table needs QMP.
constexpr uint64_t Base = 0x0c3f0000ull;
constexpr unsigned Size = 0x400, Offset = 0x48, Rows = 3, Words = 8;
constexpr uint32_t Hz = 19200000; // AOSS ticks, independent of mach timebase
static_assert(Offset + Rows * Words * 4 == 0xa8 && 0xa8 <= Size, "RPMh bounds");

enum Domain : unsigned { Cx, Ddr, Aoss, Unknown };
enum class State : uint8_t {
    Missing, Ok, Disabled, MapFailed, Unstable, Duplicate, Active, Reset, Clock, Range
};

inline const char *status(State s) {
    switch (s) {
        case State::Ok: return "ok";
        case State::Disabled: return "disabled";
        case State::MapFailed: return "map_failed";
        case State::Unstable: return "unstable";
        case State::Duplicate: return "duplicate";
        case State::Active: return "active_boundary";
        case State::Reset: return "reset_or_stale";
        case State::Clock: return "clock";
        case State::Range: return "out_of_range";
        default: return "missing";
    }
}

inline Domain domain(uint32_t tag) {
    // Little endian ASCII. Fold case and normalize a trailing NUL to space.
    switch (tag | 0x20202020u) {
        case 0x64737863u: return Cx;   // cxsd
        case 0x20726464u: return Ddr;  // ddr
        case 0x64736f61u: return Aoss; // aosd
        default: return Unknown;
    }
}

struct Counter {
    State state;
    uint32_t count;
    uint64_t enter, exit, ticks;
};

// Optional copy of the *same* stable physical rows, before sorting by tag.
// In particular, do not reread MMIO to obtain names for the journal.
struct Physical {
    State state;
    unsigned attempts;
    uint32_t words[Rows * Words];
};

struct Snapshot {
    Counter record[Rows];
    uint64_t clock;
    uint32_t clockHz;

    // AOSS updates the pairs of 32-bit words asynchronously. Reject a
    // torn table after three bounded attempts. No sleeping or retry timer.
    template<class Read32>
    void read(State source, Read32 load, Physical *raw = nullptr) {
        if (raw) {
            raw->state = source == State::Ok ? State::Unstable : source;
            raw->attempts = 0;
        }
        for (auto &c : record) c = {source == State::Ok ? State::Missing : source, 0, 0, 0, 0};
        if (source != State::Ok) return;
        uint32_t data[Rows * Words];
        for (unsigned attempt = 0; attempt < 3; ++attempt) {
            if (raw) raw->attempts = attempt + 1;
            for (unsigned i = 0; i < Rows * Words; ++i)
                data[i] = load(Offset + 4 * i);
            bool stable = true;
            for (unsigned i = 0; i < Rows * Words; ++i) {
                if (data[i] != load(Offset + 4 * i)) { stable = false; break; }
            }
            if (!stable) continue;
            if (raw) {
                for (unsigned i = 0; i < Rows * Words; ++i) raw->words[i] = data[i];
                raw->state = State::Ok;
            }
            for (unsigned i = 0; i < Rows; ++i) {
                const auto *row = &data[i * Words];
                const Domain d = domain(row[0]);
                if (d == Unknown) continue;
                auto &c = record[d];
                if (c.state != State::Missing) { c.state = State::Duplicate; continue; }
                auto pair = [row](unsigned j) { return row[j] | (uint64_t(row[j + 1]) << 32); };
                c = {State::Ok, row[1], pair(2), pair(4), pair(6)};
                // No assumption about an offset between the AOSS and AP clocks.
                if (c.enter > c.exit) c.state = State::Active;
            }
            return;
        }
        for (auto &c : record) c.state = State::Unstable;
    }
};

// Quotient first. Even a damaged free-running counter must not wrap a
// multiply into a plausible residency. Zero is reserved for an invalid window.
inline uint64_t micros(uint64_t ticks, uint32_t hz) {
    if (!hz || ticks / hz >= UINT64_MAX / 1000000u) return 0;
    return ticks / hz * 1000000u + ticks % hz * 1000000u / hz;
}

inline uint64_t window(const Snapshot &start, const Snapshot &end) {
    if (start.clockHz != end.clockHz || end.clock <= start.clock) return 0;
    return micros(end.clock - start.clock, start.clockHz);
}

struct Delta {
    State state;
    uint32_t count, basisPoints;
    uint64_t ticks, us;

    static Delta between(const Counter &a, const Counter &b, uint64_t windowUs) {
        Delta d = {};
        if (a.state != State::Ok) { d.state = a.state; return d; }
        if (b.state != State::Ok) { d.state = b.state; return d; }
        if (!windowUs) { d.state = State::Clock; return d; }
        const uint32_t count = b.count - a.count;
        // Allow a forward u32 rollover only with corroborating timestamps.
        if (count >= 0x80000000u || b.ticks < a.ticks ||
            b.enter < a.enter || b.exit < a.exit ||
            (!count && (b.ticks != a.ticks || b.enter != a.enter || b.exit != a.exit)) ||
            (count && (b.exit == a.exit || (b.enter < b.exit && b.ticks == a.ticks)))) {
            d.state = State::Reset;
            return d;
        }
        const uint64_t ticks = b.ticks - a.ticks;
        const uint64_t us = micros(ticks, Hz);
        if (us > windowUs || us > UINT64_MAX / 10000u) {
            d.state = State::Range;
            return d;
        }
        return {State::Ok, count, static_cast<uint32_t>(us * 10000u / windowUs), ticks, us};
    }
};
} // namespace Rpmh

struct Residency {
    uint32_t sequence;
    Event event;
    uint32_t entries, unarmed;
    BootWait before, after;
    Rpmh::Snapshot first, last;

    // Called only for transitions accepted by Votes, under the same lock.
    // One matched snapshot pair per attempt. A cancel cannot reuse old data.
    template<class ReadWait, class Capture>
    void update(const Record &r, ReadWait readWait, Capture capture) {
        if (r.event == Event::Prepare) {
            *this = {};
            sequence = r.sequence;
            event = r.event;
            readWait(&before);
            capture(first, true);
        } else if (event == Event::Prepare && r.sequence == sequence) {
            event = r.event;
            entries = r.end.entries - r.start.entries;
            unarmed = r.end.unarmed - r.start.unarmed;
            if (event == Event::Cancel) return;
            readWait(&after);
            if (entries == 1 && !unarmed) capture(last, false);
        }
    }

    // Both CNTVCT samples and ArmCpu's sleep bounds use the AP clock.
    // AOSS last-enter and last-exit use a separate epoch. Never subtract
    // those values from an AP timestamp. Reuse the two existing snapshots.
    int evidence(char *buf, size_t size) const {
        if (event == Event::Init || event == Event::Prepare || event == Event::Cancel ||
            entries != 1 || unarmed)
            return format(buf, size);
        const uint64_t start = after.last.start;
        const bool ordered = first.clockHz && after.hz == first.clockHz &&
            first.clockHz == last.clockHz && start >= first.clock && start <= last.clock &&
            after.elapsed && after.elapsed <= last.clock - start;
        int n = snprintf(buf, size,
            "seq=%u status=resume timing=%s start=%llu end=%llu start_hz=%u end_hz=%u "
            "arm_start=%llu arm_ticks=%llu arm_hz=%u requested=0x%x context=%u "
            "reset_entry=%u suspend_hook=%u resume_hook=%u spi_armed=%u wake_after_s=%u",
            sequence, ordered ? "ok" : "invalid",
            static_cast<unsigned long long>(first.clock), static_cast<unsigned long long>(last.clock),
            first.clockHz, last.clockHz, static_cast<unsigned long long>(start),
            static_cast<unsigned long long>(after.elapsed), after.hz, after.requested,
            unsigned(after.context), unsigned(after.resetEntry), unsigned(after.suspendHook),
            unsigned(after.resumeHook), after.last.armedSpi, after.timedWakeS);
        if (n < 0 || static_cast<size_t>(n) >= size) return -1;
        if (ordered) {
            const int len = snprintf(buf + n, size - n, " pre_us=%llu arm_us=%llu post_us=%llu",
                static_cast<unsigned long long>(Rpmh::micros(start - first.clock, after.hz)),
                static_cast<unsigned long long>(Rpmh::micros(after.elapsed, after.hz)),
                static_cast<unsigned long long>(Rpmh::micros(last.clock - start - after.elapsed, after.hz)));
            if (len < 0 || static_cast<size_t>(len) >= size - n) return -1;
            n += len;
        }
        const char *names[] = {"cxsd", "ddr", "aosd"};
        for (unsigned i = 0; i < Rpmh::Rows; ++i) {
            for (unsigned edge = 0; edge < 2; ++edge) {
                const auto &c = (edge ? last : first).record[i];
                const int len = snprintf(buf + n, size - n, " %s%u=%s",
                                         names[i], edge, Rpmh::status(c.state));
                if (len < 0 || static_cast<size_t>(len) >= size - n) return -1;
                n += len;
                // Do not turn an invalid, torn or missing counter into raw zeros.
                if (c.state != Rpmh::State::Ok && c.state != Rpmh::State::Active) continue;
                const int raw = snprintf(buf + n, size - n, ",%u,%llu,%llu,%llu", c.count,
                    static_cast<unsigned long long>(c.enter), static_cast<unsigned long long>(c.exit),
                    static_cast<unsigned long long>(c.ticks));
                if (raw < 0 || static_cast<size_t>(raw) >= size - n) return -1;
                n += raw;
            }
        }
        return n;
    }

    int format(char *buf, size_t size) const {
        if (event == Event::Init) return snprintf(buf, size, "seq=0 status=init");
        if (event == Event::Prepare || event == Event::Cancel)
            return snprintf(buf, size, "seq=%u status=%s", sequence,
                            event == Event::Prepare ? "prepare" : "cancel");
        if (entries != 1 || unarmed) {
            const bool early = !entries && unarmed == 1;
            return snprintf(buf, size, "seq=%u status=%s entries=%u unarmed=%u boot_path=na fallback=%s",
                sequence, early ? "unarmed" : (entries || unarmed ? "multiple" : "no_entry"),
                entries, unarmed, early ? blockName(after.last.block) : "na");
        }
        const WaitDelta wait = WaitDelta::between(before, after);
        const uint64_t duration = Rpmh::window(first, last);
        char rc[16] = "na";
        if (wait.inlines) snprintf(rc, sizeof(rc), "%d", static_cast<int>(after.lastRc));
        int n = snprintf(buf, size,
            "seq=%u status=resume boot_path=%s fallback=%s periodic=%u wfi=%u "
            "psci_state=0x%x attempts=%u powerdowns=%u inline_returns=%u errors=%u last_rc=%s "
            "rpmh_hz=%u counter_hz=%u window_us=%llu",
            sequence, wait.path(after.last.wfi, isFallback(after.last.block)), blockName(after.last.block), after.last.periodic,
            after.last.wfi, after.state, wait.attempts, wait.powerdowns, wait.inlines, wait.errors, rc,
            Rpmh::Hz, first.clockHz, static_cast<unsigned long long>(duration));
        const char *names[] = {"cxsd", "ddr", "aosd"};
        for (unsigned i = 0; i < Rpmh::Rows; ++i) {
            if (n < 0 || static_cast<size_t>(n) >= size) return -1;
            const auto d = Rpmh::Delta::between(first.record[i], last.record[i], duration);
            const char *key = names[i];
            const int len = d.state == Rpmh::State::Ok
                ? snprintf(buf + n, size - n, " %s=ok %s_count=%u %s_ticks=%llu %s_ms=%llu %s_bp=%u",
                           key, key, d.count, key, static_cast<unsigned long long>(d.ticks),
                           key, static_cast<unsigned long long>(d.us / 1000u), key, d.basisPoints)
                : snprintf(buf + n, size - n, " %s=%s", key, Rpmh::status(d.state));
            if (len < 0 || static_cast<size_t>(len) >= size - n) return -1;
            n += len;
        }
        return n;
    }
};
} // namespace TbSleep
