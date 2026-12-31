// SPDX-License-Identifier: BSD-2-Clause-Patent
#include "../package/Tb710fuSleepVotes.h"
#include <cassert>
#include <cstring>
#include <string>

using namespace TbSleep;

struct Board {
    Votes votes{};
    Stats stats{};
    uint8_t rows[3] = {3, 0, 8};
    unsigned count = 3;
    int row = 8, ddr = 2;
    Vote result = Vote::Complete;
    std::string writes;

    bool send(Event e) {
        return votes.transition(e, stats, rows, count, row, ddr,
            [&](unsigned at) {
                assert(!votes.allowed(votes.sample()) && at < count);
                if (row == rows[at]) return Vote::Cached;
                writes += 'L';
                row = rows[at];
                return Vote::Written;
            },
            [&](unsigned level) {
                assert(!votes.allowed(votes.sample()));
                writes += 'D';
                if (result == Vote::Complete || result == Vote::Cleanup) ddr = static_cast<int>(level);
                return result;
            });
    }

    std::string report() const {
        char buf[512];
        int len = votes.record.format(buf, sizeof(buf));
        assert(len >= 0 && static_cast<size_t>(len) < sizeof(buf));
        assert(static_cast<size_t>(len) == strlen(buf));
        return buf;
    }
};

static void sleepAndWake() {
    Board b;
    assert(b.report() == "cpu_sleep: init");
    const auto before = b.votes.sample();
    assert(b.votes.allowed(before));
    assert(!b.send(Event::PoweredOn));
    b.stats = {17, UINT32_MAX - 3, 20, 2, 10, 1, 3, 55, 9000};
    assert(b.send(Event::Prepare));
    assert(!b.send(Event::Prepare));
    const auto during = b.votes.sample();
    assert(!b.votes.allowed(before) && !b.votes.allowed(during));
    assert(b.ddr == 0 && b.row == 3 && b.writes == "LD");
    assert(b.report().find("l3=8->3 seq=1 l3_idx=2") != std::string::npos);
    assert(!b.send(Event::KeyThread));  // delayed notification from an earlier wake
    --b.stats.entries;
    assert(!b.send(Event::KeyThread));  // worker sampled before the previous wake
    b.stats = {18, 6, 23, 3, 12, 1, 1, 27, 1000};
    assert(b.send(Event::KeyThread));
    assert(b.ddr == 2 && b.row == 8 && b.writes == "LDDL");
    const auto after = b.report();
    assert(after.find("cpu_sleep: resume ddr=2 restore=1 l3=8 restore=1 seq=1 path=key_thread") == 0);
    assert(after.find("entries=1 ticks=10 spurious=3 masked=1 cpu_off_failures=2 unarmed=0") != std::string::npos);
    assert(after.find("reason=1 intid=27 asleep_ms=1000") != std::string::npos);
    assert(!b.send(Event::PoweredOn) && !b.send(Event::Cancel));
    assert(b.writes == "LDDL" && b.report() == after);
    assert(!b.votes.allowed(before) && !b.votes.allowed(during));
    assert(b.votes.allowed(b.votes.sample()));

    b.row = 0;  // a real row above the floor
    b.result = Vote::Busy;
    assert(b.send(Event::Prepare) && b.row == 3);
    b.result = Vote::Complete;
    assert(b.send(Event::Cancel) && b.row == 0);
    assert(b.report().find("seq=2 path=cancel") != std::string::npos);
    assert(b.report().find("prepare_ddr=busy prepare_l3=written restore_ddr=complete") != std::string::npos);
    assert(b.report().find("entries=0 ticks=0") != std::string::npos);
    assert(b.report().find("reason=0 intid=0 asleep_ms=0") != std::string::npos);
}

static void failures() {
    Board b;
    b.count = 0;
    b.row = b.ddr = -1;
    assert(b.send(Event::Prepare) && b.send(Event::PoweredOn));
    assert(b.writes.empty() && b.report().find("ddr=-1 restore=0 l3=-1 restore=0") != std::string::npos);
    b.count = 3;
    b.row = 2; // filtered row, even though 2 would be in range as an index
    assert(b.send(Event::Prepare) && b.send(Event::Cancel) && b.writes.empty());
    assert(b.votes.record.prepareL3 == Vote::Invalid);
    b.row = 8;
    b.ddr = 5;
    assert(b.send(Event::Prepare));
    b.rows[2] = 4; // mapping changed while asleep
    b.result = Vote::Timeout;
    ++b.stats.entries;
    assert(b.send(Event::PoweredOn));
    assert(b.report().find("ddr=5 restore=0 l3=8 restore=0") != std::string::npos);
    assert(b.report().find("restore_ddr=timeout restore_l3=invalid") != std::string::npos);
    assert(b.writes == "LDD");
    b.result = Vote::Complete;
    assert(b.send(Event::Prepare) && b.send(Event::Cancel));
    assert(b.votes.record.prepareL3 == Vote::Cached && b.votes.record.restoreL3 == Vote::Cached);
    assert(b.writes == "LDDDD");
}

static void counterWrapAndCleanup() {
    Board b;
    b.stats.entries = UINT32_MAX;
    b.result = Vote::Cleanup;
    assert(b.send(Event::Prepare) && b.ddr == 0);
    ++b.stats.entries;
    assert(b.send(Event::KeyThread) && b.ddr == 2);
    assert(b.report().find("ddr=2 restore=0") != std::string::npos);
    assert(b.report().find("restore_ddr=cleanup") != std::string::npos);
    assert(b.report().find("entries=1 ") != std::string::npos);
    assert(b.send(Event::Prepare));
    ++b.stats.entries;
    assert(b.send(Event::PoweredOn));
    assert(!b.send(Event::KeyThread));
}

static void longestReport() {
    Board b;
    b.result = Vote::Timeout;
    b.votes.record.sequence = UINT32_MAX - 1;
    assert(b.send(Event::Prepare));
    b.stats = {UINT32_MAX, UINT32_MAX, UINT32_MAX, UINT32_MAX, UINT32_MAX, UINT32_MAX,
               UINT32_MAX, UINT32_MAX, UINT64_MAX};
    assert(b.send(Event::PoweredOn));
    assert(b.report().find("asleep_ms=18446744073709551615") != std::string::npos);
}

int main() {
    sleepAndWake();
    failures();
    counterWrapAndCleanup();
    longestReport();
    puts("PASS DDR/L3 ordering, filtered LUT, failures, stale samples and sleep counters");
}
