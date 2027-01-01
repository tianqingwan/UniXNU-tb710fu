// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include "Tb710fuSleepWire.h"

// One nonblocking ring append, two independently delimited ASCII lines.
// Keep the PL381 marker intact for historical readers. Both checksums are
// FNV-1a/32 against serial corruption, not authentication.
namespace TbSleep {
struct SleepWirePair {
    static constexpr size_t ReturnBytes = 8+40+8+16+64+8+5*(8+16+16)+8+9;
    static constexpr size_t UfsBytes = 8+40+8+16*8+8+9;
    static_assert(UfsBytes <= ReturnBytes && ReturnBytes <= 400, "CDC frame width");
    char bytes[sizeof(WireLine::bytes)+ReturnBytes];
    size_t used = 0;
    void put(char c) {
        if (used < sizeof(bytes)) bytes[used++] = c;
    }
    template<size_t N> void text(const char (&s)[N]) {
        for (size_t i=0; i+1<N; ++i) put(s[i]);
    }
    void hex(uint64_t n, unsigned bits=32) {
        while (bits) {
            bits -= 4;
            put("0123456789abcdef"[(n >> bits) & 15u]);
        }
    }
    uint32_t checksum(size_t start, size_t end) const {
        uint32_t h = 2166136261u;
        for (size_t i=start; i<end; ++i) h=(h ^ uint8_t(bytes[i]))*16777619u;
        return h;
    }
    void start(const WireLine &line, size_t n, char type, uint64_t epoch,
               uint32_t seq, uint64_t prepare) {
        for (size_t i=0; i<n; ++i) put(line.bytes[i]);
        text("PL382 "); put(type); put('=');
        hex(epoch,64); hex(seq); hex(prepare,64);
        hex(checksum(1,n-1)); // PL381 marker, without framing newlines
    }
    void send(void (*append)(const char *,size_t), size_t n, size_t width) {
        hex(checksum(n,used));
        text(" end=382\n");
        if (used == n+width && used < sizeof(bytes)) append(bytes,used);
        else append(bytes,n); // always preserve the complete original marker
    }
};

inline void appendReturnWire(WireLine &line, void (*append)(const char *,size_t),
                             uint64_t epoch, uint32_t seq, uint64_t prepare,
                             uint32_t wake, uint32_t irqBits, uint64_t span,
                             uint64_t dispatch, uint64_t inlineAt, uint64_t resetAt,
                             uint32_t calls, const uint64_t *domains) {
    const size_t n=line.finish();
    if (!n || !append) return;
    SleepWirePair p;
    p.start(line,n,'R',epoch,seq,prepare);
    p.hex(wake); p.hex(irqBits); p.hex(span,64); p.hex(dispatch,64);
    p.hex(inlineAt,64); p.hex(resetAt,64); p.hex(calls);
    for (unsigned i=0; i<5; ++i) {
        p.hex(__atomic_load_n(domains+3*i,__ATOMIC_RELAXED));
        p.hex(__atomic_load_n(domains+3*i+1,__ATOMIC_RELAXED),64);
        p.hex(__atomic_load_n(domains+3*i+2,__ATOMIC_RELAXED),64);
    }
    p.send(append,n,SleepWirePair::ReturnBytes);
}

template<typename Evidence>
inline void appendUfsWire(WireLine &line, void (*append)(const char *,size_t),
                          uint64_t epoch, uint32_t seq, uint64_t prepare,
                          uint32_t stage, uint32_t undo, uint32_t mode,
                          int park, int unpark, uint32_t hcs, bool parked,
                          bool gated, const Evidence &e) {
    const size_t n=line.finish();
    if (!n || !append) return;
    if (stage<5 || stage>8) { append(line.bytes,n); return; }
    SleepWirePair p;
    p.start(line,n,'U',epoch,seq,prepare);
    p.hex(stage); p.hex(undo); p.hex(mode); p.hex(uint32_t(park));
    p.hex(uint32_t(unpark)); p.hex(hcs); p.hex(parked); p.hex(gated);
    p.hex(e.step); p.hex(e.lane); p.hex(e.reg); p.hex(e.value);
    p.hex(e.expected); p.hex(e.mask); p.hex(e.exits); p.hex(e.state);
    p.send(append,n,SleepWirePair::UfsBytes);
}
} // namespace TbSleep
