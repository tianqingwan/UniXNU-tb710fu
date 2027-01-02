// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once

// Telemetry for the OUTER dispatch barrier. Once it closes, mailbox and
// user-client calls return Busy before reaching the inner submit reservation.
// All times use the same CNTVCT domain as lpm_journal, including across sleep.
namespace SlGate {
struct Trace {
    uint64_t accepted, close, open, first, wsFirst;
    unsigned count, ws, mailbox, wsSubmit, attempts, lost;
};
struct Recorder {
    Trace row{};
    uint64_t last=0, epoch=0;
    unsigned readers=0;
    // A callback never waits for the PM worker. A missed sample marks
    // the receipt incomplete rather than blocking a WindowServer call.
    bool reserve() {
        unsigned free=0;
        if (__atomic_compare_exchange_n(&readers,&free,1u,false,__ATOMIC_ACQUIRE,__ATOMIC_RELAXED))
            return true;
        __atomic_add_fetch(&row.lost,1u,__ATOMIC_RELAXED);
        return false;
    }
    void drop() { __atomic_store_n(&readers,0u,__ATOMIC_RELEASE); }
    void accepted(uint64_t generation,uint64_t now) {
        // The existing publish lock serializes successful command writes.
        __atomic_store_n(&last,now,__ATOMIC_RELAXED);
        __atomic_store_n(&epoch,generation,__ATOMIC_RELEASE);
    }
    void begin() {
        // Only the worker resets the row, before closing dispatch.
        for (unsigned i=0;i<64;++i) if (reserve()) {
            row.accepted=row.close=row.open=row.first=row.wsFirst=0;
            row.count=row.ws=row.mailbox=row.wsSubmit=row.attempts=0;
            __atomic_store_n(&row.lost,0u,__ATOMIC_RELAXED);
            drop();
            return;
        }
    }
    void closed(uint64_t generation,uint64_t now) {
        if (!reserve()) return;
        if (!row.close) row.close=now;
        ++row.attempts;
        if (generation==__atomic_load_n(&epoch,__ATOMIC_ACQUIRE))
            row.accepted=__atomic_load_n(&last,__ATOMIC_RELAXED);
        drop();
    }
    void busy(bool server,bool mailbox,bool submit,uint64_t now) {
        if (!reserve()) return;
        if (!row.count++) row.first=now;
        if (server) {
            if (!row.ws++) row.wsFirst=now;
            row.mailbox+=unsigned(mailbox);
            row.wsSubmit+=unsigned(submit);
        }
        drop();
    }
    Trace finish(uint64_t opened) {
        for (unsigned i=0;i<64;++i) if (reserve()) {
            Trace result{row.accepted,row.close,opened,row.first,row.wsFirst,
                         row.count,row.ws,row.mailbox,row.wsSubmit,row.attempts,
                         __atomic_load_n(&row.lost,__ATOMIC_RELAXED)};
            drop();
            return result;
        }
        Trace result{};
        result.lost=1;
        return result;
    }
};
}
