// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once

// Caller holds the same lock as DSI refresh-rate switching throughout each
// transition. Pure policy plus a small hardware adapter for host fault tests.
namespace TbGopSleep {

struct Dcs {
    unsigned rc, ack;  // DSI0/1 CMD_DMA_DONE, scoped to one transfer
    bool ok() const { return rc == 1 && ack == 3; }
    bool sample(unsigned d0, unsigned d1) {
        if (d0 == ~0u || d1 == ~0u) { rc = 8; return true; }
        ack |= (d0 & 1u) | ((d1 & 1u) << 1);
        return ack == 3;
    }
};

struct Scan {
    unsigned status[2], delta[2];
    bool ok;
};

enum Fault : unsigned {
    NoFirmware = 1, NoWindow = 2, BadPair = 4, OffFailed = 8,
    StopFailed = 16, UndoFailed = 32, StartFailed = 64, OnFailed = 128,
    Reentered = 256, NoLock = 512
};

struct Cycle {
    unsigned seq, mask, te[2], tries, faults;
    bool active, prepared, degraded, sentOff, touched;
    Dcs off, on, firstOn;
    Scan stop, start, firstStart;

    // NT36532 uses a pair of interfaces. Never start a disabled link, replay
    // unreadable register contents, or silently accept an empty stopped mask.
    template <class Io>
    bool capture(Io &io) {
        if (!io.mapped()) { faults |= NoWindow; return false; }
        for (unsigned i = 0; i < 2; ++i) {
            te[i] = io.te(i);
            stop.status[i] = io.status(i);
            if (te[i] != ~0u && (te[i] & 1u) && stop.status[i] != ~0u &&
                (stop.status[i] & 1u)) mask |= 1u << i;
        }
        if (mask != 3) faults |= BadPair;
        return mask == 3;
    }

    template <class Io>
    bool scan(Io &io, bool halt, Scan &r) {
        r = {};
        if (mask != 3 || !io.mapped()) return false;
        // Preserve every bit except the timing-engine enable we own. Validate
        // both links before the first write. A partial stop still owns BOTH.
        unsigned cur[2] = {};
        for (unsigned i = 0; i < 2; ++i) {
            cur[i] = io.te(i);
            r.status[i] = io.status(i);
            if (cur[i] == ~0u || r.status[i] == ~0u ||
                ((cur[i] ^ te[i]) & ~1u) || (halt && !(cur[i] & 1u))) return false;
        }
        if (halt) touched = true;
        if (touched) {
            for (unsigned i = 0; i < 2; ++i) {
                const unsigned target = halt ? (te[i] & ~1u) : te[i];
                if (target != cur[i]) io.writeTe(i, target);
            }
            io.barrier();
        }
        for (unsigned ms = 0; ms < 40; ++ms) {
            const unsigned a = io.status(0), b = io.status(1);
            if (a == ~0u || b == ~0u) return false;
            if ((a & 1u) == unsigned(!halt) && (b & 1u) == unsigned(!halt)) break;
            io.delayUs(1000);
        }
        const unsigned before[2] = {io.frame(0), io.frame(1)};
        io.delayUs(25000); // longer than a frame at every supported rate
        bool ok = true;
        for (unsigned i = 0; i < 2; ++i) {
            r.status[i] = io.status(i);
            const unsigned after = io.frame(i);
            r.delta[i] = after - before[i];
            if (r.status[i] == ~0u || before[i] == ~0u || after == ~0u ||
                io.te(i) != (halt ? te[i] & ~1u : te[i]) ||
                (r.status[i] & 1u) != unsigned(!halt) ||
                (r.delta[i] == 0) != halt) ok = false;
        }
        r.ok = ok;
        return ok;
    }

    template <class Io>
    void suspend(Io &io, bool firmware) {
        if (degraded) return; // preserve terminal evidence until reboot
        if (active) { faults |= Reentered; prepared = false; return; }
        const unsigned next = seq + 1u;
        *this = {};
        seq = next;
        active = true;
        if (!firmware) { faults |= NoFirmware; return; }
        if (!capture(io)) return;
        io.quiet(true);
        sentOff = true; // even a timeout can leave the panel blank
        off = io.send(0x28);
        if (!off.ok()) { faults |= OffFailed; return; }
        prepared = scan(io, true, stop);
        if (!prepared) {
            faults |= StopFailed;
            Scan rollback{};
            if (touched && !scan(io, false, rollback)) faults |= UndoFailed;
        }
    }

    template <class Io>
    void resume(Io &io) {
        if (!active) return;
        ++tries;
        if (sentOff) {
            if (tries == 2) io.delayUs(2000);
            if (!scan(io, false, start)) faults |= StartFailed;
            // Wait for both engines before unblanking. The final pass still
            // attempts Display On for the user, even after failed verification.
            if (start.ok || tries == 2) {
                on = io.send(0x29);
                if (!on.ok()) faults |= OnFailed;
                // Some engines only advance after the panel accepts Display On.
                // Recheck both links before publishing a successful recovery.
                else if (!start.ok) (void)scan(io, false, start);
            }
            if (tries == 1) {
                firstStart = start;
                firstOn = on;
                if (!start.ok || !on.ok()) return;
            }
            io.quiet(false);
        }
        degraded = !prepared || !start.ok || !on.ok();
        active = false;
    }
};
} // namespace TbGopSleep
