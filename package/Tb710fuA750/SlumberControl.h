// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include <stdint.h>

// Packed ownership token. A timed-out prepare cannot publish Ready into a
// later PM transaction, and cancelling queued work never races a device write.
namespace SlControl {
enum State : unsigned { Pending=1, Running, Parked, Waking };
constexpr uint64_t pack(unsigned seq, unsigned mode, State state) {
    return (uint64_t(seq)<<32) | (uint64_t(mode)<<8) | unsigned(state);
}
constexpr unsigned seq(uint64_t t) { return unsigned(t>>32); }
constexpr unsigned mode(uint64_t t) { return unsigned(t>>8)&255u; }
constexpr unsigned state(uint64_t t) { return unsigned(t)&255u; }
constexpr uint64_t at(uint64_t t,State next) { return (t & ~uint64_t(255)) | unsigned(next); }
inline bool move(uint64_t &slot, uint64_t old, uint64_t next) {
    return __atomic_compare_exchange_n(&slot,&old,next,false,__ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE);
}
inline uint64_t get(const uint64_t &slot) { return __atomic_load_n(&slot,__ATOMIC_ACQUIRE); }
constexpr unsigned passes(unsigned test) { return test==3 ? 10u : 1u; }
constexpr unsigned dwell(unsigned test) { return test==3 ? 300u : 500u; }
constexpr unsigned required(unsigned test) { return test==1 ? 0u : test==2 ? 1u : test==3 ? 3u : 7u; }
constexpr bool qualified(unsigned credits,unsigned test) {
    return test>=1 && test<=4 && (credits&required(test))==required(test);
}
constexpr bool gxDown(uint32_t cfg,uint32_t spt,uint32_t rscc,uint32_t rpmh) {
    return cfg!=UINT32_MAX && spt!=UINT32_MAX && rscc!=UINT32_MAX && rpmh!=UINT32_MAX &&
        (cfg&0x18000u)==0x8000u && (spt&3u)==3u && (rscc&0x10000u);
}
constexpr bool collapsed(unsigned mode,unsigned off,unsigned ret,unsigned warm,unsigned restored,
                         bool drill=false,bool forced=false) {
    if (mode!=2) return mode==1 && !drill && !forced;
    if (off!=1) return false;
    if (drill) return !warm && restored==1 && ret==unsigned(forced);
    return !forced && ((ret==1 && warm==1 && !restored) || (!ret && !warm && restored==1));
}
}
