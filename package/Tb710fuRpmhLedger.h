// SPDX-License-Identifier: BSD-2-Clause-Patent
#ifndef TB710FU_RPMH_LEDGER_H
#define TB710FU_RPMH_LEDGER_H
#include "Tb710fuRpmhTrace.h"
#include "Tb710fuA750/QcomRpmh.h"
#include <string.h>

// Snapshots only. No RSC writes. The experimental planner consumes the
// frozen typed catalog and ledger. Formatting remains deferred to readers.
namespace TbRpmh {
constexpr unsigned MaxRows=64, MaxCatalog=256, MaxPlan=32, MaxSlots=48;
constexpr unsigned Unknown=256;
struct Resource { uint32_t addr, unit; uint16_t width, vcd; char name[9]; };
// Positive identification is stricter than showing a reverse-lookup candidate.
// A malformed entry with the requested name must not let a later duplicate win.
struct Watched { const char *name; unsigned type; bool mask; };
constexpr Watched Watch[]={
    {"MC4",5,false},{"SH5",5,false},{"cx.lvl",3,false},{"mx.lvl",3,false},
    {"xo.lvl",3,false},{"mxc.lvl",3,false},{"mmcx.lvl",3,false},{"MC0",5,false},
    {"SH0",5,false},{"ACV",5,true},{"CN0",5,true},{"SN2",5,false},
    {"MM0",5,false},{"MM1",5,true},{"ldob15",4,false},{"ldoi3",4,false},
    {"SH1",5,true},{"SN0",5,false},{"QUP1",5,false}
};
constexpr unsigned Targets=sizeof(Watch)/sizeof(*Watch);
enum Match : unsigned { Missing, Unique, Alias, BadName, BadAux, Incomplete };
struct Target { unsigned hits, index, aliases, state; };
struct Catalog {
    unsigned count, corrupt, overflow;
    unsigned bounds, wrongType, alignment, badAux;
    Target target[Targets];
    Resource resources[MaxCatalog];

    static uint16_t word(const uint8_t *b) { return uint16_t(b[0] | b[1]<<8); }
    static uint32_t dword(const uint8_t *b) { return word(b) | uint32_t(word(b+2))<<16; }
    // Same cmd-db layout and BCM aux validation as CpuFreq::parseCmdDbBcm.
    // Parse typed entries by address once. A bad or ambiguous VCD stays unknown.
    bool read(const uint8_t *b, size_t size) {
        if (!b || size<144 || dword(b+4)!=QCOM_CMD_DB_MAGIC) return false;
        for (unsigned i=0; i<8; ++i) {
            const auto *s=b+8+16*i;
            unsigned type=word(s);
            if (!type) break;
            if (type<3 || type>5) continue;
            const size_t pos=144u+word(s+2), data=144u+word(s+4);
            const unsigned n=word(s+6);
            if (pos>size || n>(size-pos)/24u) { ++corrupt; ++bounds; continue; }
            for (unsigned j=0; j<n; ++j) {
                const auto *e=b+pos+24*j;
                Target *match=nullptr;
                for (unsigned k=0; k<Targets; ++k) {
                    const auto *key=Watch[k].name;
                    const size_t len=strlen(key);
                    // Exactly eight bytes have no terminator. e[8] is priority.
                    if (len>8 || memcmp(e,key,len) || (len<8 && e[len])) continue;
                    match=&target[k];
                    ++match->hits;
                    for (unsigned q=unsigned(len)+1;q<8;++q)
                        if (e[q]) match->state=BadName;
                    break;
                }
                const uint32_t addr=dword(e+16);
                if ((addr>>16)!=type) { ++corrupt; ++wrongType; continue; }
                if (addr&3u) { ++corrupt; ++alignment; continue; }
                if (count>=MaxCatalog) { ++overflow; continue; }
                if (match) match->index=count+1;
                auto &r=resources[count++];
                r.addr=addr; r.vcd=Unknown;
                for (unsigned k=0; k<8 && e[k]; ++k) {
                    const unsigned c=e[k];
                    r.name[k]=(c>32 && c<127 && c!='=' && c!=':') ? char(c) : '?';
                }
                if (type!=5) continue;
                const size_t at=data+word(e+22);
                if (word(e+20)!=8 || at>size || size-at<8) { ++corrupt; ++badAux; continue; }
                r.unit=dword(b+at); r.width=word(b+at+4); r.vcd=b[at+6];
            }
        }
        for (unsigned k=0;k<Targets;++k) {
            auto &m=target[k];
            if (overflow || bounds) { m.state=Incomplete; continue; }
            if (!m.hits) continue;
            if (m.hits!=1 || !m.index || m.state==BadName) { m.state=BadName; continue; }
            const auto &r=resources[m.index-1];
            const unsigned type=r.addr>>16;
            if (type!=Watch[k].type) { m.state=BadName; continue; }
            for (unsigned i=0;i<count;++i) {
                const auto a=resources[i].addr;
                if (a==r.addr || (type==4 && (a>>16)==4 &&
                    (a>r.addr ? a-r.addr : r.addr-a)<=8u)) ++m.aliases;
            }
            m.state=m.aliases>1 ? Alias :
                (type==5 && (!r.unit || (!r.width && !Watch[k].mask) || r.vcd>=255)) ? BadAux : Unique;
        }
        return count!=0;
    }
    uint32_t fast(unsigned which) const {
        if (which>=2 || target[which].state!=Unique) return 0;
        return resources[target[which].index-1].addr;
    }
    const Resource *find(uint32_t addr) const {
        const Resource *result=nullptr;
        for (unsigned i=0; i<count; ++i) {
            const auto &r=resources[i];
            if (r.addr==addr || ((addr>>16)==4u && addr>=r.addr && addr-r.addr<=8u)) {
                if (result) return nullptr;
                result=&r;
            }
        }
        return result;
    }
};

struct Slot { unsigned set, index, enabled, addr, value; };
struct First {
    unsigned source, drv, writesBefore, writesAfter, unstable, count, bad;
    uint32_t enable[7], status[7], wait[7];
    Slot slots[MaxSlots];

    template<class Read> void sample(unsigned src, Read read) {
        source=src; drv=read(0);
        if (drv==UINT32_MAX || !drv) { ++bad; return; }
        const auto l=qcom_rsc_layout(drv);
        for (unsigned t=0; t<7; ++t) {
            const unsigned at=0xd00u + t*l.tcs_stride;
            const auto mask=enable[t]=read(at+l.cmd_enable);
            status[t]=read(at+l.status); wait[t]=read(at+l.wait_for_cmpl);
            if (mask>>16 || status[t]==UINT32_MAX || wait[t]>>16) { ++bad; continue; }
            // Even a disabled slot may contain the last boot request. It can
            // also be stale. Do not promote either case to a live vote.
            if (t<3) for (unsigned c=0; c<16; ++c) {
                const auto cmd=at+c*l.cmd_stride;
                const auto id=read(cmd+l.cmd_msgid);
                if ((id & ~0x100u)!=0x10008u) continue;
                const auto addr=read(cmd+l.cmd_addr), value=read(cmd+l.cmd_data);
                const auto type=addr>>16;
                if (type<3 || type>5 || (addr&3) || value==UINT32_MAX) continue;
                if (read(cmd+l.cmd_msgid)!=id || read(cmd+l.cmd_addr)!=addr ||
                    read(cmd+l.cmd_data)!=value) { unstable|=1u<<t; continue; }
                slots[count++]={t,c,(mask>>c)&1u,addr,value};
            }
            if (read(at+l.cmd_enable)!=mask || read(at+l.status)!=status[t] ||
                read(at+l.wait_for_cmpl)!=wait[t]) unstable|=1u<<t;
        }
    }
};

struct Cell {
    uint32_t source, addr, ticket, value, receipt, issued, suspect, lastSuspect;
    // Last positive local transaction check. A later failed attempt does
    // not erase this history. This is not proof of resource aggregation.
    uint32_t checkedTicket, checkedValue;
};
struct Ledger {
    unsigned rows, serial, overflow, overlap, orphan, phaseMiss;
    Cell live[MaxRows], pre[MaxRows], post[MaxRows];
    unsigned seq, prepared, armed, complete, veto, undo, preRows, postRows;
    unsigned preSerial, armedSerial, postSerial, known, planCount;
    TbRpmhPlan plan[MaxPlan];

    unsigned begin(unsigned src, const uint32_t *addr, const uint32_t *value, unsigned n) {
        if (src>=TbRpmhSourceCount || !n || n>4 || !addr || !value) { ++overflow; return 0; }
        if (!++serial) ++serial;
        for (unsigned i=0; i<n; ++i) {
            unsigned j=0;
            for (; j<rows; ++j) if (live[j].source==src && live[j].addr==addr[i]) break;
            if (j==MaxRows) { ++overflow; continue; }
            auto &r=live[j];
            if (j==rows) ++rows;
            else if (r.receipt==TbRpmhPending) ++overlap;
            r.source=src; r.addr=addr[i]; r.value=value[i];
            r.ticket=serial; r.receipt=TbRpmhPending; ++r.issued;
        }
        return serial;
    }
    bool resolve(unsigned ticket, unsigned receipt) {
        if (!ticket || !receipt || receipt>=TbRpmhReceiptCount) return false;
        bool found=false;
        for (unsigned i=0; i<rows; ++i) {
            auto &r=live[i];
            if (r.ticket!=ticket || r.receipt!=TbRpmhPending) continue;
            found=true;
            r.receipt=receipt;
            if (receipt==TbRpmhIrqIdle || receipt==TbRpmhIrqCmd || receipt==TbRpmhIrqIdleCmd) {
                r.checkedTicket=ticket; r.checkedValue=r.value;
            }
            if (receipt==TbRpmhTimeout || receipt==TbRpmhCleanup ||
                receipt==TbRpmhRefused || receipt==TbRpmhInvalidIrq) {
                ++r.suspect; r.lastSuspect=ticket;
            }
        }
        return found;
    }
    void end(unsigned ticket, unsigned receipt, Ledger *other=nullptr) {
        if (!resolve(ticket,receipt) && (!other || !other->resolve(ticket,receipt))) ++orphan;
    }
    void prepare(unsigned id) {
        if (prepared && !complete) ++phaseMiss;
        seq=id; prepared=1; armed=complete=veto=undo=0;
        preRows=rows; preSerial=serial;
        armedSerial=postSerial=postRows=known=planCount=0;
        memcpy(pre,live,rows*sizeof(Cell));
    }
    void capture(unsigned id, const TbRpmhPlan *p, unsigned mask, unsigned n) {
        if (!prepared || id!=seq || complete || armed || !p || !n || n>MaxPlan ||
            (n<32 && mask>>n)) { ++phaseMiss; return; }
        armed=1; armedSerial=serial; known=mask; planCount=n;
        memcpy(plan,p,n*sizeof(*p));
    }
    void finish(unsigned id, unsigned refused, unsigned rollback) {
        if (!prepared || id!=seq || complete) { ++phaseMiss; return; }
        postRows=rows; postSerial=serial; veto=refused; undo=rollback; complete=1;
        memcpy(post,live,rows*sizeof(Cell));
    }
};

struct Check {
    uint32_t unknown, split, noncontiguous, commitSleep, commitWake, active, shared;
    unsigned groups, largest, packedSets, tooBig;
    uint32_t normalDelta, weak;
    // A shadow capacity calculation. No vote is edited or reordered. Match
    // each complete BCM VCD to a single TCS before considering COMMIT.
    void inspect(const Ledger &l, const Catalog *db) {
        unsigned vcd[MaxPlan]={}, fill=0;
        for (unsigned i=0; i<l.planCount; ++i) {
            const auto &p=l.plan[i];
            const Resource *r=db ? db->find(p.addr) : nullptr;
            vcd[i]=r ? r->vcd : Unknown;
            const uint32_t bit=1u<<i;
            if (l.known&bit) ++active;
            unsigned owners=0;
            for (unsigned j=0; j<l.preRows; ++j) {
                const auto &c=l.pre[j];
                if (c.addr!=p.addr) continue;
                // Compare WAKE with the last *requested* normal demand.
                // COMMIT is placement metadata, not a bandwidth demand.
                if (c.source!=TbRpmhPark && c.source!=TbRpmhResume) {
                    const auto ignore=(p.addr>>16)==5 ? 0x40000000u : 0u;
                    if ((p.wake^c.value)&~ignore) normalDelta|=bit;
                    if (c.receipt!=TbRpmhIrqIdle) weak|=bit;
                }
                owners|=1u<<(c.source<=TbRpmhResume ? unsigned(TbRpmhCpu) :
                             c.source==TbRpmhHandoff ? unsigned(TbRpmhAdsp) : c.source);
            }
            if (owners&(owners-1u)) shared|=bit;
            if ((p.addr>>16)==5 && vcd[i]==Unknown) unknown|=bit;
        }
        for (unsigned i=0; i<l.planCount; ++i) {
            if (vcd[i]==Unknown) continue;
            unsigned first=i, last=i, count=0;
            for (unsigned j=0; j<l.planCount; ++j) if (vcd[j]==vcd[i]) {
                if (j<first) first=j;
                last=j; ++count;
            }
            const uint32_t bit=1u<<i;
            if (first/16!=last/16) split|=bit;
            if (last-first+1!=count) noncontiguous|=bit;
            const bool tail=i==last;
            if (((l.plan[i].sleep>>30)&1u)!=unsigned(tail)) commitSleep|=bit;
            if (((l.plan[i].wake>>30)&1u)!=unsigned(tail)) commitWake|=bit;
            if (i!=first) continue;
            ++groups;
            if (count>largest) largest=count;
            if (count>16) ++tooBig;
            if (!packedSets || fill+count>16) { ++packedSets; fill=0; }
            fill+=count;
        }
    }
};
} // namespace TbRpmh
#endif
