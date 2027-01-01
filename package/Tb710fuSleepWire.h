// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include <stdint.h>
#include <stddef.h>

// One bounded append to the existing CDC log ring. No MMIO, blocking I/O,
// printf, allocation, or retry in the masked path. A full/busy ring may lose
// the frame. The PC observer must reject torn or out-of-session frames.
namespace TbSleep {
struct WireLine {
    char bytes[448];
    size_t used = 0;
    void put(char c) {
        if (used < sizeof(bytes)) bytes[used++] = c;
    }
    template<size_t N> void text(const char (&s)[N]) {
        for (size_t i=0;i+1<N;++i) put(s[i]);
    }
    template<size_t N> void field(const char (&s)[N], uint64_t value) {
        text(s);
        char digits[20];
        unsigned n=0;
        do {
            digits[n++]=char('0'+value%10);
            value/=10;
        } while (value);
        while (n) put(digits[--n]);
    }
    size_t finish() {
        text(" end=381\n");
        return used<sizeof(bytes) ? used : 0;
    }
};
}
