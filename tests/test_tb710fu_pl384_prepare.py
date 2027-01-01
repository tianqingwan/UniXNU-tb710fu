# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Run the production PL384 PM timing code with the board's C++ LPM fixture."""
from pathlib import Path
import runpy
import unittest

base = runpy.run_path(str(Path(__file__).with_name("test_tb710fu_lpm377.py")))
hook = r"""
#define TB710FU_LPM_PRIORITY_HOOK 1
using natural_t = unsigned;
using vm_size_t = uintptr_t;
struct IOService {};
enum { kIOMessageSystemWillSleep=12 };
using Interest = IOReturn (*)(void *,void *,natural_t,IOService *,void *,vm_size_t);
static Interest notify;
static unsigned registrations;
static void *registerPrioritySleepWakeInterest(Interest fn, void *self, void *ctx) {
    assert(fn && !self && !ctx && !registrations++);
    if (!available) return nullptr;
    notify=fn;
    return &notify;
}
static void deliver(unsigned message=kIOMessageSystemWillSleep) {
    unsigned reply=0xdecaf;
    assert(notify && notify(nullptr,nullptr,message,nullptr,&reply,sizeof(reply))==kIOReturnSuccess);
    assert(reply==0xdecaf);
}
"""
prelude = base["PRELUDE"].replace(
    "uint32_t readWord(", "static unsigned statsReads;\nuint32_t readWord("
).replace("assert(base && !(off&3));", "if(base==mem(stats)) ++statsReads; assert(base && !(off&3));", 1)
driver = base["DRIVER"].split("int main(){")[0]

exercise = r"""
int main() {
    init();
    assert(registrations==1);
    assert(notify);
    const uint64_t hz=19200000;
    journalCheck("maps_at=0 rtc_at=0 armed_at=0 handoff_at=0 priority_hook=0 priority_at=0 masked_at=0");
    deliver();
    assert(!control(300015));
    statsReads=0;
    tb710fu_lpm_before_sleep();
    // PL387 stores the physical PM rows once (24 words read twice) and
    // rejects this empty DDR header after one word. No legacy baseline.
    assert(statsReads==2*24+1 && !gHaveDelta);
    statsReads=0;
    assert(gPhase==LpmPrepared && gCycle.armed);
    const auto oldTicket=PrepareNotice::mark;
    const auto &c=gCycle;
    assert(Journal::get(Journal::Start)<c.mapsAt && c.mapsAt<c.armTicks &&
           c.armTicks<c.armedAt && c.armedAt<c.handoffAt);
    journalCheck("stage=1 steps=1 ");
    journalCheck("handoff_at=0 priority_hook=1 priority_at=0 masked_at=0");
    deliver(0); // unrelated notices are neither replies nor observations
    assert(PrepareNotice::mark==oldTicket);
    ticks+=5*hz;
    deliver();
    const auto first=ticks;
    assert(first>c.handoffAt && PrepareNotice::mark==first);
    ticks+=5*hz+hz/2;
    deliver();
    assert(PrepareNotice::mark==first);
    clockSec=21;
    stats[19]=3;
    tb710fu_lpm_enter_masked();
    assert(statsReads==9+2*24 && gBefore[0].count==3);
    statsReads=0;
    assert(gCycle.maskedAt>first && gCycle.maskedAt<Journal::get(Journal::Enter));
    assert(tb710fu_lpm_entry_ok() && c.checks==1 && c.rtcGoal==25);
    stats[19]=4;
    finish();
    assert(statsReads==9+2*24+2*24+1); // returned, legacy and final PM rows
    assert(gHaveDelta && gAfter[0].count-gBefore[0].count==1);
    assert(Journal::get(Journal::PriorityAt)==first);
    assert(Journal::get(Journal::MapsAt)==c.mapsAt && Journal::get(Journal::RtcAt)==c.armTicks);
    assert(Journal::get(Journal::ArmedAt)==c.armedAt && Journal::get(Journal::HandoffAt)==c.handoffAt);
    assert(Journal::get(Journal::MaskedAt)==c.maskedAt);
    // A cancelled or missing notification must never reuse another round.
    tb710fu_lpm_before_sleep();
    auto stale=oldTicket;
    assert(!__atomic_compare_exchange_n(&PrepareNotice::mark,&stale,first,false,
                                       __ATOMIC_RELEASE,__ATOMIC_RELAXED));
    assert(!c.armTicks && !gHaveDelta);
    tb710fu_lpm_complete();
    idle();
    journalCheck("stage=7 ");
    journalCheck("rtc_at=0 ");
    journalCheck("priority_hook=1 priority_at=0 masked_at=0");
    deliver();
    assert(!Journal::get(Journal::PriorityAt));
    assert(!control(300015));
    tb710fu_lpm_before_sleep();
    deliver();
    const auto cancel=ticks;
    tb710fu_lpm_complete();
    idle();
    assert(Journal::get(Journal::PriorityAt)==cancel && !Journal::get(Journal::MaskedAt));
    assert(!gHaveDelta && !gPoison && reg[0x46]==1);
    // Missing priority delivery on a normal transition is not a veto.
    defaultEntry();
    journalCheck("priority_hook=1 priority_at=0 ");
    assert(Journal::get(Journal::MaskedAt)>Journal::get(Journal::HandoffAt));
    // A stale or non-monotonic mark cannot masquerade as a measurement.
    PrepareNotice::mark=first;
    assert(!PrepareNotice::stamp(first+1,first+2) && !PrepareNotice::stamp(first-2,first-1));
    // A long PM delay must still trip the pre-existing RTC margin.
    assert(!control(300015));
    tb710fu_lpm_before_sleep();
    ticks+=14*hz;
    clockSec=35;
    deliver();
    tb710fu_lpm_enter_masked();
    assert(!tb710fu_lpm_entry_ok() && gCycle.reject==TooLate && !gUfsState.parked);
    finish();
    puts("prepare checked");
}
"""
missing = r"""
int main() {
    init();
    assert(registrations==1 && !notify);
    defaultEntry();
    journalCheck("priority_hook=0 priority_at=0 ");
    assert(Journal::get(Journal::MaskedAt)>Journal::get(Journal::HandoffAt));
    puts("optional notifier checked");
}
"""


class Prepare(unittest.TestCase):
    def run_board(self, available, program):
        header = prelude + "constexpr bool available=" + str(available).lower() + ";\n" + hook
        return base["Lpm"]().run_mock(header, driver + program)

    def test_timed_and_cancelled(self):
        output = self.run_board(True, exercise)
        self.assertIn("prepare checked", output)
        line = next(s for s in output.splitlines() if s.startswith("WIRE:"))
        words = dict(x.split("=") for x in line[5:].split("|")[0].split())
        keys = "prepare maps_at rtc_at armed_at handoff_at priority_at masked_at entry".split()
        stamps = [int(words[name]) for name in keys]
        self.assertTrue(all(0 < a < b for a, b in zip(stamps, stamps[1:])))
        self.assertEqual(stamps[-2] - stamps[-4], 19200000 * 10 + 9600000 + 384)
        # Even with full-width counters and signed 32-bit errors the
        # exported decimal text (including NUL) fits the journal buffer.
        wide = set(keys + "allowed returned restored finished cancel window_ticks "
                          "epoch dispatch inline_at reset_at failed_at".split())
        self.assertLessEqual(1 + sum(len(k)+2+(20 if k in wide or k.endswith("_ticks") else 11)
                                     for k in words), 2560)

    def test_optional(self):
        self.assertIn("optional notifier checked", self.run_board(False, missing))


if __name__ == "__main__":
    unittest.main()
