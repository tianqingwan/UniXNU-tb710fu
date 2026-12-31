// SPDX-License-Identifier: BSD-2-Clause-Patent
#include "../package/Tb710fuSleepResidency.h"
#include <cassert>
#include <string>
using namespace TbSleep;
using namespace TbSleep::Rpmh;

namespace {
struct Table {
    uint32_t words[Rows * Words] = {};
    unsigned reads = 0;
    void set(unsigned index, const char *tag, uint32_t n, uint64_t exited, uint64_t ticks) {
        uint32_t *p = words + index * Words;
        p[0] = 0;
        for (unsigned i = 0; i < 4; ++i) p[0] |= uint32_t(tag[i]) << (i * 8);
        p[1] = n;
        auto pair = [p](unsigned slot, uint64_t value) {
            p[slot] = static_cast<uint32_t>(value);
            p[slot+1] = static_cast<uint32_t>(value >> 32);
        };
        pair(2, exited ? exited - 1u : 0);
        pair(4, exited);
        pair(6, ticks);
    }
    uint32_t read(unsigned offset) {
        assert(offset >= 0x48 && offset < 0xa8 && !(offset % 4));
        ++reads;
        return words[(offset - Offset) / 4];
    }
};

struct Run {
    Votes votes{};
    Stats stats{};
    Residency result{};
    Table table{};
    BootWait wait{};
    State source = State::Ok;
    unsigned captures = 0;
    bool send(Event e) {
        const bool accepted = votes.transition(e, stats, nullptr, 0, -1, -1,
            [](unsigned){ assert(false); return Vote::Invalid; },
            [](unsigned){ assert(false); return Vote::Invalid; });
        if (accepted) result.update(votes.record, [&](BootWait *out){ *out = wait; },
            [&](Snapshot &sample, bool first) {
                ++captures;
                sample.clockHz = 24000000; // deliberately different from AOSS
                sample.clock = 8123456789ull + (first ? 0 : 1800ull * sample.clockHz);
                sample.read(source, [&](unsigned offset) { return table.read(offset); });
            });
        return accepted;
    }
    std::string line() const {
        char buf[1024];
        const int n = result.format(buf, sizeof(buf));
        assert(n >= 0 && n < int(sizeof(buf)));
        return std::string(buf, n);
    }
    void has(const std::string &s) const { assert(line().find(s) != std::string::npos); }
    std::string evidence() const {
        char buf[1280];
        const int n = result.evidence(buf, sizeof(buf));
        assert(n >= 0 && n < int(sizeof(buf)));
        return std::string(buf, n);
    }
};

void normal() {
    Run r;
    r.has("status=init");
    const uint64_t base = (1ull << 34) + 99u;
    r.table.set(0, "ddr ", 2, base, base);
    r.table.set(1, "AOSD", 12, base, base);
    r.table.set(2, "cxsd", 0xffffffffu, base, base);
    r.wait.lastRc = -77;
    assert(r.send(Event::Prepare));
    assert(!r.send(Event::Prepare) && !r.send(Event::KeyThread));
    r.has("seq=1 status=prepare");
    assert(r.captures == 1);
    const uint64_t end = base + 1800ull * Hz;
    r.table.set(0, "CXSD", 1, end, base + 1764ull * Hz);
    r.table.set(1, "DDR", 3, end, base + 1782ull * Hz);
    r.table.set(2, "aosd", 12, base, base);
    ++r.stats.entries;
    r.wait.last = {Block::Disabled, 17977, 1};
    assert(r.send(Event::KeyThread) && !r.send(Event::PoweredOn));
    assert(r.captures == 2 && r.table.reads == 96);
    r.has("seq=1 status=resume boot_path=wfi fallback=psci_disabled periodic=1 wfi=17977");
    r.has("last_rc=na");
    r.has("window_us=1800000000");
    r.has("cxsd=ok cxsd_count=2");
    r.has("cxsd_ms=1764000 cxsd_bp=9800");
    r.has("ddr_ms=1782000 ddr_bp=9900");
    r.has("aosd=ok aosd_count=0 aosd_ticks=0 aosd_ms=0 aosd_bp=0");
    char small[220];
    assert(r.result.format(small, sizeof(small)) < 0);
    assert(r.send(Event::Prepare) && r.send(Event::Cancel));
    assert(!r.send(Event::PoweredOn) && r.captures == 3);
    assert(r.line() == "seq=2 status=cancel");
    assert(r.send(Event::Prepare) && r.send(Event::PoweredOn));
    r.has("status=no_entry");
    assert(r.send(Event::Prepare));
    ++r.stats.unarmed;
    r.wait.last = {Block::NoGic, 0, 0};
    assert(r.send(Event::PoweredOn));
    r.has("status=unarmed");
    r.has("fallback=no_gic");
    assert(r.send(Event::Prepare));
    r.stats.entries += 2;
    assert(r.send(Event::PoweredOn));
    r.has("status=multiple");
    assert(r.captures == 6 && r.line().find("ddr_ms=") == std::string::npos);
}

void invalidSamples() {
    Table t{};
    Snapshot s{};
    auto read = [&](unsigned offset) { return t.read(offset); };
    s.read(State::Disabled, read);
    assert(t.reads == 0 && s.record[Cx].state == State::Disabled);
    s.read(State::MapFailed, read);
    assert(t.reads == 0 && s.record[Ddr].state == State::MapFailed);
    t.set(0, "cxsd", 1, 1, 1);
    t.set(1, "CXSD", 1, 1, 1);
    t.set(2, "xxxx", 1, 1, 1);
    s.read(State::Ok, read);
    assert(s.record[Cx].state == State::Duplicate && s.record[Aoss].state == State::Missing);
    t.set(0, "ddr ", 1, 2, 1);
    t.words[2] = 3;
    s.read(State::Ok, read);
    assert(s.record[Ddr].state == State::Active);
    t.reads = 0;
    s.read(State::Ok, [&](unsigned offset) {
        auto v = read(offset);
        return offset == 0x64 && (t.reads / (Rows * Words)) % 2 ? v ^ 1u : v;
    });
    assert(t.reads <= 144 && s.record[Ddr].state == State::Unstable);
    t.reads = 0;
    s.read(State::Ok, [&](unsigned offset) {
        auto v = read(offset);
        return t.reads == 8 ? v ^ 1u : v;
    });
    assert(s.record[Cx].state == State::Ok && t.reads > 48);

    Counter a{State::Ok, 200, 40, 50, 39};
    Counter b{State::Ok, 201, 60, 70, 59};
    assert(Delta::between(a, b, 0).state == State::Clock);
    assert(Delta::between(a, b, 1).us == 1);
    assert(Delta::between(b, a, 100).state == State::Reset);
    b.ticks = UINT64_MAX;
    assert(Delta::between(a, b, 100).state == State::Range);
    b.ticks = 1;
    assert(Delta::between(a, b, 100).state == State::Reset);
    b.ticks = 59;
    b.count = 200;
    assert(Delta::between(a, b, 100).state == State::Reset);
    b.count = 201;
    b.ticks = a.ticks;
    assert(Delta::between(a, b, 100).state == State::Reset);
    s.clock = 1;
    s.clockHz = 19200000;
    Snapshot other = s;
    other.clockHz = 24000000;
    other.clock = 3000;
    assert(window(s, other) == 0 && window(s, s) == 0 && micros(1, 0) == 0);
}

void evidence() {
    Run r;
    assert(r.evidence() == "seq=0 status=init");
    r.table.set(0, "aosd", 0, 0, 0);
    r.table.set(1, "cxsd", 1, 300, 42);
    r.table.set(2, "ddr ", 0, 0, 0);
    assert(r.send(Event::Prepare));
    assert(r.evidence() == "seq=1 status=prepare");
    r.wait.last = {Block::Disabled, 301, 1, 0, r.result.first.clock + 24000000ull};
    r.wait.elapsed = 1797ull * 24000000ull;
    r.wait.hz = 24000000u;
    r.table.set(1, "cxsd", 2, 400, 42 + Hz);
    ++r.stats.entries;
    assert(r.send(Event::KeyThread));
    const auto line = r.evidence();
    assert(line.find("seq=1 status=resume timing=ok") == 0);
    assert(line.find("requested=0x0 context=0 reset_entry=0 suspend_hook=0 resume_hook=0 spi_armed=0 wake_after_s=0") != std::string::npos);
    assert(line.find("pre_us=1000000 arm_us=1797000000 post_us=2000000") != std::string::npos);
    assert(line.find("cxsd0=ok,1,299,300,42 cxsd1=ok,2,399,400,19200042") != std::string::npos);
    assert(line.find("ddr0=ok,0,0,0,0 ddr1=ok,0,0,0,0") != std::string::npos);
    assert(line == r.evidence() && r.table.reads == 96 && r.captures == 2);
    char buf[1280];
    for (size_t limit = 0; limit <= line.size(); ++limit)
        assert(r.result.evidence(buf, limit) < 0);
    assert(r.result.evidence(buf, line.size() + 1) == int(line.size()));
    const auto reset = r.result;
    for (int mode = 0; mode < 6; ++mode) {
        r.result = reset;
        if (mode == 0) r.result.after.hz = 0;
        if (mode == 1) r.result.last.clockHz = 100;
        if (mode == 2) r.result.after.last.start = r.result.first.clock - 1;
        if (mode == 3) r.result.after.last.start = r.result.last.clock + 1;
        if (mode == 4) r.result.after.elapsed = UINT64_MAX;
        if (mode == 5) r.result.after.elapsed = 0;
        assert(r.evidence().find("timing=invalid") != std::string::npos);
        assert(r.evidence().find("pre_us=") == std::string::npos);
    }
    r.result = reset;
    r.result.first.record[Ddr].state = State::Unstable;
    assert(r.evidence().find("ddr0=unstable ddr1=ok") != std::string::npos);
    for (auto *s : {&r.result.first, &r.result.last}) {
        for (auto &v : s->record)
            v = {State::Active, UINT32_MAX, UINT64_MAX, UINT64_MAX-1, UINT64_MAX};
    }
    assert(r.evidence().find("aosd1=active_boundary,4294967295,18446744073709551615") != std::string::npos);
    assert(r.send(Event::Prepare) && r.send(Event::Cancel));
    assert(r.evidence() == "seq=2 status=cancel");
    assert(r.send(Event::Prepare) && r.send(Event::PoweredOn));
    assert(r.evidence() == r.line() && r.evidence().find("cxsd0=") == std::string::npos);
}

void paths() {
    const WaitDelta impossible{1, 1, 0, 0};
    assert(std::string(impossible.path(1)) == "inconsistent");
    Run r;
    r.source = State::MapFailed;
    r.wait = {{}, 3, UINT32_MAX, UINT32_MAX, 9, 8, -3};
    assert(r.send(Event::Prepare));
    r.wait.attempts++;
    r.wait.powerdowns++;
    ++r.stats.entries;
    assert(r.send(Event::PoweredOn));
    r.has("boot_path=psci_powerdown fallback=none");
    r.has("attempts=1 powerdowns=1 inline_returns=0 errors=0 last_rc=na");
    r.has("ddr=map_failed");
    for (unsigned wfi : {0u, 5u}) {
        assert(r.send(Event::Prepare));
        r.wait.last = {Block::PsciError, wfi, 0};
        r.wait.attempts++;
        r.wait.inlineReturns++;
        r.wait.errors++;
        ++r.stats.entries;
        assert(r.send(Event::KeyThread));
        r.has(wfi ? "boot_path=psci_then_wfi" : "boot_path=psci_inline");
        r.has("fallback=psci_error");
        r.has("errors=1 last_rc=-3");
    }
    for (Block why : {Block::TickRefused, Block::NoContext, Block::NoTickHook, Block::NoReset}) {
        assert(r.send(Event::Prepare));
        r.wait.last = {why, 6, 1};
        ++r.stats.entries;
        assert(r.send(Event::PoweredOn));
        r.has(std::string("boot_path=wfi fallback=") + blockName(why));
        r.has("last_rc=na");
    }
    assert(r.table.reads == 0);
}
}

int main() {
    normal();
    evidence();
    invalidSamples();
    paths();
    return 0;
}
