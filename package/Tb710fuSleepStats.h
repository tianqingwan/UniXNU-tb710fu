// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include "Tb710fuSleepResidency.h"

// Read-only PL387 evidence. No DDR synchronization messages. The system
// sleep records and the auxiliary DDR statistics have separate publishers.
namespace TbSleep {
namespace StatsRaw {
using namespace Rpmh;

struct Edge {
    Snapshot value;
    Physical raw;

    template<class Load>
    void read(uint64_t now, bool mapped, Load load) {
        value.clock=now;
        value.clockHz=Hz;
        value.read(mapped ? State::Ok : State::MapFailed,load,&raw);
    }
};

inline const char *change(const Edge &left,const Edge &right,unsigned index,uint64_t span) {
    if (!left.value.clock || !right.value.clock) return "none";
    if (right.value.clock<=left.value.clock || !span) return "clock";
    const auto &a=left.value.record[index], &b=right.value.record[index];
    const auto d=Delta::between(a,b,micros(span,Hz));
    if (d.state!=State::Ok) return status(d.state);
    if (d.ticks>span) return "out_of_range";
    if (!d.count) return (a.count || a.enter || a.exit || a.ticks) ? "flat" : "zero";
    // Require a completed, fresh last interval for the diagnostic label.
    // Do not relax an invalid PL386 sample or infer a physical rail state.
    if (!b.enter || b.enter<a.exit || b.exit<=b.enter || b.exit-b.enter>d.ticks)
        return "interval";
    return "growth";
}

struct DdrTable {
    // qcom,rpmh-stats-v4. +0xb8 is a separate table, not a fourth
    // sleep_stats record. A valid image need not have been synchronized.
    enum : unsigned { BaseOffset=0xb8, Magic=0xa1157a75u, Limit=20, Stride=16 };
    static_assert(BaseOffset+8+Limit*Stride<=Size,"DDR table bounds");
    struct Row { uint32_t name, count; uint64_t ticks; };
    Row rows[Limit];
    uint64_t at;
    uint32_t magic, count;
    const char *error;

    static bool supported(uint32_t name) {
        if (name==0xd4 || name==0xd3 || name==0x11 || name==0xd0) return true;
        return (name & 0xffe0u)==0x0100u && (name>>16)!=0; // MHz, type 1, 5-bit clock plan
    }

    template<class Load>
    void read(uint64_t now,bool mapped,Load load) {
        at=now;
        error="map_failed";
        magic=count=0;
        if (!mapped) return;
        magic=load(BaseOffset);
        if (magic!=Magic) { error="magic"; return; }
        count=load(BaseOffset+4);
        if (!count || count>Limit) { error="size"; return; }
        auto changed=[&]() { return load(BaseOffset)!=Magic || load(BaseOffset+4)!=count; };
        for (unsigned pass=0;pass<2;++pass) {
            if (changed()) { error="unstable"; return; }
            for (unsigned j=0;j<count;++j) {
                const unsigned off=BaseOffset+8+Stride*j;
                const uint32_t name=load(off), n=load(off+4), lo=load(off+8), hi=load(off+12);
                const uint64_t ticks=lo|(uint64_t(hi)<<32);
                if (!pass) rows[j]={name,n,ticks};
                else if (name!=rows[j].name || n!=rows[j].count || ticks!=rows[j].ticks) {
                    error="unstable"; return;
                }
            }
        }
        if (changed()) { error="unstable"; return; }
        for (unsigned j=0;j<count;++j) {
            const auto &r=rows[j];
            if (!supported(r.name)) { error="unsupported"; return; }
            if (r.count==UINT32_MAX || r.ticks==UINT64_MAX) { error="sentinel"; return; }
            for (unsigned k=0;k<j;++k) {
                const auto name=rows[k].name;
                if (name==r.name || ((r.name>>16) && (name&0xffffu)==(r.name&0xffffu))) {
                    error="duplicate"; return;
                }
            }
        }
        error=nullptr;
    }

    // Compare by full name, not position. Motion is a publisher observation
    // only. The unsynced time can include older intervals, so never return
    // advance as a DDR sleep duration or bound it by an AP time window.
    const char *compare(const DdrTable &later) const {
        if (!at || !later.at) return "none";
        if (error || later.error) return "invalid";
        if (later.at<=at) return "clock";
        if (later.count!=count) return "layout";
        unsigned motion=0;
        for (unsigned i=0;i<count;++i) {
            const auto &a=rows[i];
            unsigned j=0;
            while (j<count && later.rows[j].name!=a.name) ++j;
            if (j==count) return "layout";
            const auto &b=later.rows[j];
            if (b.count<a.count || b.ticks<a.ticks) return "regressed";
            if (b.count!=a.count || b.ticks!=a.ticks) motion|=(a.name>>16) ? 2u : 1u;
        }
        return motion==3 ? "both" : motion==2 ? "freq" : motion ? "lpm" : "flat";
    }
};

// Formatting is used only by ordinary sysctl callers, never masked.
struct Text {
    char *buf;
    size_t cap, used;

    template<class... Args>
    void add(const char *fmt,Args... args) {
        if (used>=cap) return;
        const int n=snprintf(buf+used,cap-used,fmt,args...);
        used=(n<0 || size_t(n)>=cap-used) ? cap : used+size_t(n);
    }

    void edge(char key,const Edge &e) {
        const auto &raw=e.raw;
        if (!e.value.clock) { add(" %c=none",key); return; }
        add(" %c=%llu,%s,%u",key,(unsigned long long)e.value.clock,status(raw.state),raw.attempts);
        for (const auto &d:e.value.record) add(",%s",status(d.state));
        if (raw.state!=State::Ok) return;
        for (unsigned i=0;i<Rows;++i) {
            const auto *r=raw.words+Words*i;
            auto pair=[&](unsigned k) { return (unsigned long long)(r[k]|(uint64_t(r[k+1])<<32)); };
            add(" %c%u=%x,%x,%llx,%llx,%llx",key,i,r[0],r[1],pair(2),pair(4),pair(6));
        }
    }

    void difference(const char *key,const Edge &a,const Edge &b,uint64_t span) {
        add(" %s=%s,%s,%s",key,change(a,b,Cx,span),change(a,b,Ddr,span),change(a,b,Aoss,span));
    }

    void ddr(char key,const DdrTable &t) {
        if (!t.at) { add(" %c=none",key); return; }
        add(" %c=%llu,%s,%x,%u",key,(unsigned long long)t.at,t.error ? t.error : "ok",t.magic,t.count);
        if (t.error) return;
        add(" %c_rows=",key);
        for (unsigned i=0;i<t.count;++i) {
            const auto &r=t.rows[i];
            add("%s%x,%x,%llx",i ? "/" : "",r.name,r.count,(unsigned long long)r.ticks);
        }
    }
};
} // namespace StatsRaw
} // namespace TbSleep
