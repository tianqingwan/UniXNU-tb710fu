// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host fault injection for the exact policy compiled into GopDisplaySupport.
#include "../package/GopSleepRecovery.h"
#include <cassert>
#include <cstdio>

namespace {
using namespace TbGopSleep;

struct Fake {
    unsigned timing[2] = {5, 9};
    unsigned counters[2] = {};
    unsigned stopFault = 0, startFault = 0, writes = 0, delay = 0;
    unsigned off = 0, on = 0, quietCount = 0;
    bool present = true, masked = false, badStatus = false, needsOn = false;
    Dcs offReply = {1, 3}, onReply = {1, 3};

    bool mapped() const { return present; }
    unsigned te(unsigned i) const { assert(present); return timing[i]; }
    unsigned status(unsigned i) const {
        if (badStatus) return ~0u;
        return (timing[i] & 1u) | ((stopFault >> i) & 1u);
    }
    unsigned frame(unsigned i) const { return counters[i]; }
    void writeTe(unsigned i, unsigned v) {
        assert(masked && (v ^ timing[i]) == 1u);
        timing[i] = v;
        ++writes;
    }
    void quiet(bool onoff) {
        assert(masked != onoff);
        ++quietCount;
        masked = onoff;
    }
    void barrier() const {}
    void delayUs(unsigned us) {
        delay += us;
        if (us == 25000) {
            for (unsigned i = 0; i < 2; ++i)
                if (status(i) && !(startFault & (1u << i))) ++counters[i];
        }
    }
    Dcs send(unsigned cmd) {
        assert(masked);
        if (cmd == 0x28) { ++off; return offReply; }
        assert(cmd == 0x29);
        ++on;
        if (needsOn && onReply.ok()) startFault = 0;
        return onReply;
    }
};

void freshPair() {
    Dcs a{};
    assert(!a.sample(1, 0) && a.ack == 1);
    assert(!a.sample(1, 0) && a.ack == 1);
    assert(a.sample(0, 1) && a.ack == 3);
    Dcs b{};
    assert(b.sample(1, ~0u) && !b.ok() && !b.ack && b.rc == 8);
    Dcs c{1, 1};
    assert(!c.ok()); // master alone must never validate the pair
}

void normal() {
    Cycle c{};
    Fake hw;
    c.resume(hw);
    for (unsigned n = 1; n <= 4; ++n) {
        c.suspend(hw, true);
        assert(c.seq == n && c.prepared && c.active && hw.masked && hw.writes == n*4-2);
        c.resume(hw);
        c.resume(hw);
        assert(!c.active && !c.degraded && !c.faults && c.tries == 1 && !hw.masked);
        assert(c.stop.ok && c.start.ok && hw.writes == n*4);
        assert(hw.off == n && hw.on == n && hw.quietCount == n*2);
    }
}

void preflight() {
    for (unsigned fault = 0; fault < 6; ++fault) {
        Cycle c{};
        Fake hw;
        if (fault == 1) hw.present = false;
        if (fault == 2) hw.timing[1] = ~0u;
        if (fault == 3) hw.timing[0] = 0;
        if (fault == 4) hw.timing[0] = hw.timing[1] = 0;
        if (fault == 5) hw.badStatus = true;
        c.suspend(hw, fault != 0);
        assert(!c.prepared && c.faults && !hw.writes && !hw.off);
        c.resume(hw);
        assert(!hw.masked && !c.active && c.degraded && !hw.on);
    }
}

void preparationFailed() {
    Cycle c{};
    Fake hw;
    hw.offReply = {5, 1};
    c.suspend(hw, true);
    assert(!c.prepared && (c.faults & OffFailed) && !hw.writes);
    c.resume(hw); // possible partial DCS28 still needs DCS29
    assert(c.degraded && c.on.ok() && !hw.masked && hw.on == 1 && !hw.writes);
    c = {};
    hw = Fake{};
    hw.stopFault = 2;
    c.suspend(hw, true);
    assert(!c.prepared && (c.faults & StopFailed) && !(c.faults & UndoFailed));
    assert(hw.timing[0] == 5 && hw.timing[1] == 9 && hw.writes == 4);
    c.resume(hw);
    assert(!hw.masked && c.degraded && hw.on == 1);
    c = {};
    hw = Fake{};
    c.suspend(hw, true);
    c.suspend(hw, true);
    assert(!c.prepared && c.faults == Reentered && hw.off == 1 && c.seq == 1);
    c.resume(hw);
    assert(!hw.masked && c.degraded && hw.on == 1);
}

void retry(bool loseDcs, bool permanent) {
    Cycle c{};
    Fake hw;
    c.suspend(hw, true);
    if (loseDcs) hw.onReply = {5, 1};
    else hw.startFault = 2;
    c.resume(hw);
    assert(c.active && c.tries == 1 && hw.masked && !c.on.ok());
    assert(c.firstStart.ok == loseDcs && c.firstOn.ack == unsigned(loseDcs));
    assert(hw.on == unsigned(loseDcs));
    if (!permanent) { hw.startFault = 0; hw.onReply = {1, 3}; }
    c.resume(hw);
    assert(!hw.masked && !c.active && c.tries == 2 && c.degraded == permanent);
    assert(c.faults == (loseDcs ? OnFailed : StartFailed));
    assert(c.on.ok() == (!permanent || !loseDcs));
    assert(c.start.ok == (!permanent || loseDcs));
    for (unsigned i = 0; i < 8; ++i) {
        c.resume(hw);
        if (permanent) c.suspend(hw, true);
    }
    assert(hw.delay <= 197000u && c.seq == 1 && hw.off == 1 && hw.on == 1+unsigned(loseDcs));
    assert(hw.writes == 4 && hw.quietCount == 2);
}

void startsAfterDcs() {
    Cycle c{};
    Fake hw;
    c.suspend(hw, true);
    hw.startFault = 3;
    hw.needsOn = true;
    c.resume(hw);
    assert(c.active && !c.firstStart.ok && hw.masked && !hw.on);
    c.resume(hw);
    assert(!c.active && !c.degraded && c.start.ok && c.on.ok());
    assert(c.faults == StartFailed && hw.on == 1 && !hw.masked);
}

void ownership() {
    Cycle c{};
    Fake hw;
    c.suspend(hw, true);
    hw.timing[1] = 0xa0; // external change, do not replay either saved register
    c.resume(hw);
    c.resume(hw);
    assert(hw.writes == 2 && c.degraded && hw.on == 1 && !hw.masked);
}
} // namespace

int main() {
    freshPair();
    normal();
    preflight();
    preparationFailed();
    for (unsigned f = 0; f < 4; ++f) retry(f & 1u, f & 2u);
    startsAfterDcs();
    ownership();
    std::puts("PL378 dual DSI + DPU scanout fault tests passed");
}
