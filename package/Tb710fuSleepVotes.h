// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include <stdint.h>
#if defined(KERNEL)
#include <libkern/libkern.h>
#else
#include <stdio.h>
#endif

namespace TbSleep {

enum class Event : uint8_t { Init, Prepare, Cancel, KeyThread, PoweredOn };
enum class Vote : uint8_t {
    Unavailable, Invalid, NoLock, Busy, Irq, Timeout, Cleanup, Complete, Cached, Written
};

inline const char *name(Vote v) {
    switch (v) {
        case Vote::Invalid: return "invalid";
        case Vote::NoLock: return "no_lock";
        case Vote::Busy: return "busy";
        case Vote::Irq: return "irq";
        case Vote::Timeout: return "timeout";
        case Vote::Cleanup: return "cleanup";
        case Vote::Complete: return "complete";
        case Vote::Cached: return "cached";
        case Vote::Written: return "written";
        default: return "na";
    }
}

// The ArmCpu counters wrap. Duration, reason and INTID describe only its last entry.
struct Stats {
    uint32_t entries, ticks, spurious, masked, cpuOffFailures, unarmed;
    uint32_t reason, intid;
    uint64_t asleepMs;
};

struct Record {
    Event event;
    uint32_t sequence;
    int ddr, row, logical, floorRow;
    Vote prepareDdr, prepareL3, restoreDdr, restoreL3;
    Stats start, end;

    int format(char *buf, size_t size) const {
        if (event == Event::Init) return snprintf(buf, size, "cpu_sleep: init");
        if (event == Event::Prepare) {
            return snprintf(buf, size,
                "cpu_sleep: prepare ddr=%d->0 ok=%u l3=%d->%d seq=%u l3_idx=%d "
                "prepare_ddr=%s prepare_l3=%s",
                ddr, prepareDdr == Vote::Complete ? 1u : 0u, row, floorRow, sequence, logical,
                name(prepareDdr), name(prepareL3));
        }
        const uint32_t entries = end.entries - start.entries;
        const char *path = event == Event::Cancel ? "cancel" :
                           event == Event::KeyThread ? "key_thread" : "powered_on";
        return snprintf(buf, size,
            "cpu_sleep: resume ddr=%d restore=%u l3=%d restore=%u seq=%u path=%s "
            "l3_idx=%d l3_min_row=%d prepare_ddr=%s prepare_l3=%s restore_ddr=%s restore_l3=%s "
            "entries=%u ticks=%u spurious=%u masked=%u cpu_off_failures=%u unarmed=%u "
            "reason=%u intid=%u asleep_ms=%llu",
            ddr, restoreDdr == Vote::Complete ? 1u : 0u, row,
            (restoreL3 == Vote::Written || restoreL3 == Vote::Cached) ? 1u : 0u,
            sequence, path, logical, floorRow, name(prepareDdr), name(prepareL3),
            name(restoreDdr), name(restoreL3), entries, end.ticks - start.ticks,
            end.spurious - start.spurious, end.masked - start.masked,
            end.cpuOffFailures - start.cpuOffFailures, end.unarmed - start.unarmed,
            entries ? end.reason : 0u, entries ? end.intid : 0u,
            static_cast<unsigned long long>(entries ? end.asleepMs : 0u));
    }
};

// Only epoch reads run outside the CPUFreq lock. Odd epochs block CPU/DDR/L3
// governor votes. Even an entire sleep/wake between sampling and voting is stale.
struct Votes {
    uint32_t epoch;
    Record record;

    uint32_t sample() const { return __atomic_load_n(&epoch, __ATOMIC_ACQUIRE); }
    bool allowed(uint32_t saved) const { return !(saved & 1u) && saved == sample(); }

    template<class L3, class Ddr>
    bool transition(Event event, const Stats &stats, const uint8_t *rows, unsigned count,
                    int currentRow, int currentDdr, L3 setL3, Ddr setDdr,
                    void (*parkDomains)() = nullptr) {
        Record &r = record;
        if (event == Event::Prepare) {
            if (r.event == Event::Prepare) return false;
            __atomic_add_fetch(&epoch, 1u, __ATOMIC_RELEASE);
            // Drain any fast EPSS vote that started before this epoch,
            // before lowering the shared cache and memory votes.
            if (parkDomains) parkDomains();
            const uint32_t next = r.sequence + 1u;
            r = {};
            r.sequence = next;
            r.start = stats;
            r.event = event;
            r.ddr = currentDdr;
            r.row = currentRow;
            r.logical = -1;
            r.floorRow = count ? rows[0] : -1;
            // buildLevels filters and sorts the LUT. Even row 0 may be above the floor.
            if (count && currentRow >= 0) {
                for (unsigned i = 0; i < count; ++i) {
                    if (rows[i] == currentRow) {
                        r.logical = static_cast<int>(i);
                        break;
                    }
                }
                // Never lower a vote whose original row cannot be restored.
                r.prepareL3 = r.logical < 0 ? Vote::Invalid : setL3(0u);
            }
            if (r.ddr >= 0) r.prepareDdr = setDdr(0u);
            return true;
        }
        if (r.event != Event::Prepare || event == Event::Init) return false;
        // An old key-worker notification can arrive after the next WillSleep.
        const uint32_t delta = stats.entries - r.start.entries;
        if (event == Event::KeyThread && (!delta || delta >= 0x80000000u)) return false;
        if (r.ddr >= 0) r.restoreDdr = setDdr(static_cast<unsigned>(r.ddr));
        if (r.logical >= 0) {
            const unsigned at = static_cast<unsigned>(r.logical);
            r.restoreL3 = at < count && rows[at] == r.row ? setL3(at) : Vote::Invalid;
        }
        r.end = stats;
        r.event = event;
        __atomic_add_fetch(&epoch, 1u, __ATOMIC_RELEASE);
        return true;
    }
};

} // namespace TbSleep
