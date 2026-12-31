// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include "Tb710fuWakeTrace.h"

// Register facts for TB710FU only. See docs/WAKE_TRACE.md for DT and SoC
// sources. Reads are bounded to the main PDC and the primary SPMI arbiter.
// None of these readers issue observer requests, acknowledge IRQs or arm RTC.
namespace TbWake {
constexpr uint64_t PdcBase = 0x0b220000, IntrBase = 0x0c4c0000;
constexpr uint32_t PdcBytes = 0x2000, IntrBytes = 0x1000, ChannelBytes = 0x1000;
constexpr unsigned ApEe = 0, MaxApids = 1024;
// One boot option. Unknown modes fail closed, including unaccompanied MMIO bits.
constexpr unsigned Trace = 1, ReadPdc = 2, ReadPic = 4;
constexpr bool enabled(unsigned mode) { return (mode & Trace) && (mode & ~7u) == 0; }
constexpr unsigned PonId = 0x013, TimeId = 0x061, AlarmId = 0x062;

struct Gpio {
    uint32_t config, io, irq, status;
    bool valid;
    template <class R> void read(R rd) {
        config = rd(0);
        io = rd(4);
        irq = rd(8);
        status = rd(12);
        valid = (config != UINT32_MAX && io != UINT32_MAX && irq != UINT32_MAX && status != UINT32_MAX);
    }
};

struct Pdc {
    enum class Layout : uint8_t { Unmapped, Unknown, Bank, Config };
    Layout layout;
    uint32_t version, cfg1, cfg109, enabled;
    template <class R> void read(R rd) {
        *this = {};
        layout = Layout::Unknown;
        version = rd(0x1000);
        const uint32_t major = (version >> 16) & 255, minor = (version >> 8) & 255;
        // Unknown versions (notably 4.0/4.1) disagree across implementations.
        if (version >> 24 || (major != 2 && major != 3) || (major == 3 && minor > 2)) return;
        cfg1 = rd(0x110 + 1 * 4);
        cfg109 = rd(0x110 + 109 * 4);
        if (cfg1 == UINT32_MAX || cfg109 == UINT32_MAX) return;
        if (major == 3 && minor == 2) {
            enabled = ((cfg1 >> 3) & 1u) | (((cfg109 >> 3) & 1u) << 1);
            layout = Layout::Config;
        } else {
            const uint32_t low = rd(0x10), high = rd(0x1c);
            if (low == UINT32_MAX || high == UINT32_MAX) return;
            enabled = ((low >> 1) & 1u) | (((high >> 13) & 1u) << 1);
            layout = Layout::Bank;
        }
    }
};

// The APID used to read a peripheral can differ from its IRQ APID. Only
// the highest channel with bit 24 set owns IRQs for a v7 PPID.
struct Owner {
    uint32_t matches, claims;
    int32_t apid, writer, irq, irqEe;
    void reset() { *this = {0, 0, -1, -1, -1, -1}; }
    void add(unsigned index, uint32_t map, unsigned ee) {
        ++matches;
        if (apid < 0 || ee == ApEe) { apid = int(index); writer = int(ee); }
        if (map & (1u << 24)) {
            ++claims;
            if (int(index) > irq) { irq = int(index); irqEe = int(ee); }
        }
    }
    bool local() const {
        return matches == 1 && claims == 1 && irq >= 0 && unsigned(irq) < MaxApids &&
               irq == apid && irqEe == int(ApEe) && writer == int(ApEe);
    }
};

struct Spmi {
    Owner pon, time, alarm;
    uint32_t version, channels;
    int32_t keyObserver, clockObserver;
    bool valid;
    template <class Core, class Cfg>
    void read(int key, int clock, Core core, Cfg cfg) {
        *this = {};
        pon.reset(); time.reset(); alarm.reset();
        keyObserver = key;
        clockObserver = clock;
        version = core(0);
        if (version < 0x70000000u || version >= 0x80000000u) return;
        channels = core(4) & 0x7ff;
        if (!channels || channels > MaxApids) return;
        // Commit only complete scans. A later unreadable row could be the
        // highest IRQ owner and invalidate every earlier channel choice.
        Owner keyRow = pon, rtcRow = time, alarmRow = alarm;
        for (unsigned i = 0; i < channels; ++i) {
            const uint32_t map = core(0x2000 + 4 * i);
            if (map == UINT32_MAX) return;
            if (!map) continue;
            const uint32_t id = (map >> 8) & 0xfff;
            Owner *row = id == PonId ? &keyRow : id == TimeId ? &rtcRow : id == AlarmId ? &alarmRow : nullptr;
            if (!row) continue;
            const uint32_t owner = cfg(4 * i);
            if (owner == UINT32_MAX) return;
            row->add(i, map, owner & 7);
        }
        pon = keyRow; time = rtcRow; alarm = alarmRow;
        valid = true;
    }
};

// EE0 summary and local status are independent evidence. A zero summary
// must not suppress a read of an otherwise safe local IRQ_STATUS register.
struct IrqStatus {
    int32_t summary, enabled, bits;
    void reset() { *this = {-1, -1, -1}; }
    template <class Intr, class Channel>
    void read(const Owner &o, int mappedApid, bool haveIntr, Intr intr, Channel ch) {
        reset();
        if (!o.local()) return;
        if (haveIntr) {
            const uint32_t word = intr(4u * (unsigned(o.irq) / 32u));
            if (word != UINT32_MAX) summary = int((word >> (unsigned(o.irq) % 32u)) & 1u);
        }
        if (o.irq != mappedApid) return;
        const uint32_t acc = ch(0x100);
        const uint32_t pending = ch(0x104);
        if (acc != UINT32_MAX) enabled = int(acc & 1u);
        if (pending != UINT32_MAX) bits = int(pending & 0xffu);
    }
};

struct Routes {
    uint32_t mode, picMaps; // summary, PON, RTC alarm = bits 0, 1, 2
    Gpio gpio;
    Pdc pdc;
    Gic gic;
    Spmi spmi;
    IrqStatus pon, alarm;
};
} // namespace TbWake
