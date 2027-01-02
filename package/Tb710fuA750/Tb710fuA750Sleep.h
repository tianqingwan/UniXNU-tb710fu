// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include <stdint.h>

// One writer per snapshot (boot, PM bind, or DCVS). Never block a writer
// on a sysctl reader. An incomplete read is not a zero-filled receipt.
namespace TbGpu {
template <class T> struct Published {
    static_assert(sizeof(T) % 4 == 0, "word snapshot");
    uint32_t seq = 0, data[sizeof(T) / 4] = {};
    void store(const T &src) {
        __atomic_add_fetch(&seq, 1u, __ATOMIC_ACQ_REL);
        for (unsigned i=0; i<sizeof(T)/4; ++i) {
            uint32_t v;
            __builtin_memcpy(&v, reinterpret_cast<const char *>(&src)+i*4, 4);
            __atomic_store_n(data+i, v, __ATOMIC_RELAXED);
        }
        __atomic_add_fetch(&seq, 1u, __ATOMIC_RELEASE);
    }
    bool read(T &dst) const {
        const auto start=__atomic_load_n(&seq, __ATOMIC_ACQUIRE);
        if (start & 1u) return false;
        for (unsigned i=0; i<sizeof(T)/4; ++i) {
            uint32_t v=__atomic_load_n(data+i, __ATOMIC_RELAXED);
            __builtin_memcpy(reinterpret_cast<char *>(&dst)+i*4, &v, 4);
        }
        __atomic_thread_fence(__ATOMIC_ACQUIRE);
        return start == __atomic_load_n(&seq, __ATOMIC_RELAXED);
    }
};
struct Proxy {
    uint32_t cxAddr, mxAddr, cx, mx, irq, st0, st1, ok;
};
struct Health {
    uint32_t reset, hfi, ao, cm3;
};
enum Why : unsigned {
    Good, Unsafe, Gmu, Locked, Outstanding, Activity, Vote, Timeout, Late,
    Changed, Unverified, Busy, Protocol
};
struct Bind { uint64_t epoch; uint32_t sequence, pad; };
// Held from the advanced masked check until rollback or hardware restore.
// Record the job count at closure, separately from the early DCVS receipt.
struct Seal { uint64_t epoch; uint32_t sequence, jobs, fence, pad; };
struct Park {
    uint64_t epoch;
    uint32_t reason, attempts, jobs, sub, ret, startLevel, level, bw, voted;
    uint32_t status, reply, header, busy0, busy1, elapsedUs;
    Health before, after;
};
struct Resume {
    uint64_t epoch;
    uint32_t ok, fences, sub, ret, busy, faults, level, pad;
    Health gmu;
};
} // namespace TbGpu
