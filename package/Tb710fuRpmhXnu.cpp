// SPDX-License-Identifier: BSD-2-Clause-Patent
#include <IOKit/IOLocks.h>
#include <stdint.h>
#include <IOKit/IOLib.h>
#include <libkern/libkern.h>
#include <sys/errno.h>
#include <sys/sysctl.h>
#include "Tb710fuRpmhLedger.h"

namespace {

// DRV2 has three active sets. CPU DDR, USB and WCN share set 2. Protect the
// entire request; checking idle alone leaves a race before the trigger write.
IOLock *gTcs2Lock = nullptr;
IOLock *gIrqEnableLock = nullptr;

IOLock *sharedLock(IOLock **slot)
{
    IOLock *current = __atomic_load_n(slot, __ATOMIC_ACQUIRE);
    if (current) return current;
    IOLock *created = IOLockAlloc();
    if (!created) return nullptr;
    if (__atomic_compare_exchange_n(slot, &current, created, false,
                                    __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
        return created;
    IOLockFree(created);
    return current;
}

} // namespace

extern "C" IOLock *tb710fu_rpmh_tcs2_lock(void)
{
    return sharedLock(&gTcs2Lock);
}

extern "C" uint32_t tb710fu_rpmh_irq_update(uintptr_t address, uint32_t mask, uint32_t value)
{
    IOLock *lock = sharedLock(&gIrqEnableLock);
    if (!lock) return UINT32_MAX;
    IOLockLock(lock);
    auto *irq = reinterpret_cast<volatile uint32_t *>(address);
    const uint32_t before = *irq;
    if (before != UINT32_MAX) {
        *irq = (before & ~mask) | (value & mask);
        __asm__ volatile("dsb sy" ::: "memory");
    }
    IOLockUnlock(lock);
    return before;
}

// Separate one-shot buffers. An observation is published only after it is
// complete. A sysctl read never touches hardware and cannot delay a writer.
namespace {
using namespace TbRpmh;
// Independent capacities and wire formats, one common clock and one writer
// guard. Old clients still see exactly their own rows and advisory masks.
Ledger book, extra;
Catalog catalog;
First initial;
unsigned busy, missed, firstState, catalogState, attempts;
constexpr const char *const sources[]={"cpu","park","restore","adsp","handoff","usb","wcn",
                                      "gpu","iris","irisboot","camera"};
constexpr const char *const receipts[]={"pending","delay","irq_bit","irq_idle","timeout","cleanup","refused","invalid_irq",
                                       "irq_cmd","irq_idle_cmd"};
constexpr const char *const matches[]={"missing","ok","alias","bad_name","bad_aux","incomplete"};
static_assert(sizeof(sources)/sizeof(*sources)==TbRpmhSourceCount, "owner names");
static_assert(sizeof(receipts)/sizeof(*receipts)==TbRpmhReceiptCount, "receipt names");

bool claim(unsigned &flag) {
    unsigned expect=0;
    return __atomic_compare_exchange_n(&flag,&expect,1u,false,__ATOMIC_ACQUIRE,__ATOMIC_RELAXED);
}

struct Access {
    bool ok;
    explicit Access(bool writer=true) : ok(claim(busy)) {
        if (!ok && writer) __atomic_fetch_add(&missed,1u,__ATOMIC_RELAXED);
    }
    ~Access() { if (ok) __atomic_store_n(&busy,0u,__ATOMIC_RELEASE); }
};

struct View {
    Ledger l;
    char text[16384];
    size_t used;
    bool truncated;
    template<class... Args> void add(const char *format, Args... args) {
        if (truncated) return;
        const auto available=sizeof(text)-used;
        const int wrote=snprintf(text+used,available,format,args...);
        if (wrote<0 || size_t(wrote)>=available) { truncated=true; return; }
        used+=size_t(wrote);
    }
    void trace(const Catalog *db) {
        Check check={};
        check.inspect(l,db);
        add("prepare=%u armed=%u complete=%u veto=%u undo=%u pre=%u at=%u post=%u "
            "n=%u active=%u template=%u active_mask=%x shared_mask=%x unknown_vcd=%x "
            "split=%x nonadjacent=%x commit_s=%x commit_w=%x groups=%u max_group=%u "
            "bcm_sets=%u oversize=%u db=%u corrupt=%u db_overflow=%u normal_delta=%x weak_mask=%x",
            l.prepared,l.armed,l.complete,l.veto,l.undo,l.preSerial,l.armedSerial,l.postSerial,
            l.planCount,check.active,l.planCount-check.active,l.known,check.shared,check.unknown,
            check.split,check.noncontiguous,check.commitSleep,check.commitWake,check.groups,
            check.largest,check.packedSets,check.tooBig,db ? db->count : 0,
            db ? db->corrupt : 0,db ? db->overflow : 0,check.normalDelta,check.weak);
        for (unsigned i=0; i<l.planCount; ++i) {
            const auto &p=l.plan[i];
            const Resource *r=db ? db->find(p.addr) : nullptr;
            add(" p%u=%s:%x:%u:%u:%u:%x:%x:%s",i,r ? r->name : "?",p.addr,
                r ? r->vcd : Unknown,r ? r->unit : 0,r ? unsigned(r->width) : 0,
                p.sleep,p.wake,(l.known&(1u<<i)) ? "active" : "template");
        }
    }
    void votes(const Catalog *db, bool extended=false) {
        add("rows=%u pre=%u post=%u",l.rows,l.preSerial,l.postSerial);
        for (unsigned i=0; i<l.rows; ++i) {
            const auto &r=l.live[i];
            const auto *entry=db ? db->find(r.addr) : nullptr;
            add(" v%u=%s:%s:%x:%u:%u:%u:%u",i,sources[r.source],entry ? entry->name : "?",
                r.addr,entry ? r.addr-entry->addr : 0u,r.issued,r.suspect,r.lastSuspect);
            // Cell keys are append-only. Never fill a missing endpoint from
            // the newer live value, even for an unmodified address.
            const auto point=[&](const Cell &c, unsigned n) {
                if (i>=n) add(":%s","-");
                else add(":%u/%x/%s",c.ticket,c.value,receipts[c.receipt]);
            };
            point(l.pre[i],l.preRows);
            point(l.post[i],l.postRows);
            point(r,l.rows);
            if (extended) {
                // The receipt is encoded by source for these writers. Keep
                // the full last good word even if a later command timed out.
                const auto checked=[&](const Cell &c,unsigned n) {
                    if (i>=n || !c.checkedTicket) add(":%s","-");
                    else add(":%u/%x",c.checkedTicket,c.checkedValue);
                };
                checked(l.pre[i],l.preRows);
                checked(l.post[i],l.postRows);
                checked(r,l.rows);
            }
        }
    }
    void database(const Catalog *db) {
        if (!db) { add("ready=%u",0u); return; }
        add("ready=1 db=%u corrupt=%u db_overflow=%u bounds=%u type=%u alignment=%u aux=%u targets=%u",
            db->count,db->corrupt,db->overflow,db->bounds,db->wrongType,db->alignment,db->badAux,Targets);
        for (unsigned i=0;i<Targets;++i) {
            const auto &m=db->target[i];
            const auto *r=m.index && m.hits==1 ? &db->resources[m.index-1] : nullptr;
            add(" d%u=%s:%s:%x:%u:%u:%u:%u:%u",i,Watch[i].name,matches[m.state],
                r ? r->addr : 0,r ? r->unit : 0,r ? unsigned(r->width) : 0,
                r ? unsigned(r->vcd) : Unknown,m.hits,m.aliases);
        }
    }
    void boot(const Catalog *db) {
        if (__atomic_load_n(&firstState,__ATOMIC_ACQUIRE)!=2) { add("sample=%u",0u); return; }
        const auto &f=initial;
        add("sample=1 source=%s drv=%x preceding=%u after=%u unstable=%x invalid=%u slots=%u",
            sources[f.source],f.drv,f.writesBefore,f.writesAfter,f.unstable,f.bad,f.count);
        for (unsigned t=0; t<7; ++t) add(" t%u=%x/%x/%x",t,f.enable[t],f.wait[t],f.status[t]);
        for (unsigned i=0; i<f.count; ++i) {
            const auto &c=f.slots[i];
            const auto *r=db ? db->find(c.addr) : nullptr;
            add(" s%u=%u:%u:%u:%s:%x:%x",i,c.set,c.index,c.enabled,
                r ? r->name : "?",c.addr,c.value);
        }
    }
};

int readLedger(struct sysctl_oid *, void *, int which, struct sysctl_req *req) {
    if (req->newptr) return EPERM;
    auto *v=static_cast<View *>(IOMallocData(sizeof(View)));
    if (!v) return ENOMEM;
    bool ok;
    unsigned lost;
    {
        Access read(false);
        ok=read.ok;
        if (ok) memcpy(&v->l,which==3 ? &extra : &book,sizeof(book));
        lost=__atomic_load_n(&missed,__ATOMIC_RELAXED);
    }
    int rc=EBUSY;
    if (ok) {
        const Catalog *db=__atomic_load_n(&catalogState,__ATOMIC_ACQUIRE)==2 ? &catalog : nullptr;
        const auto &l=v->l;
        v->used=0; v->truncated=false;
        v->add("version=1 seq=%u serial=%u dropped=%u overflow=%u overlap=%u orphan=%u phase_miss=%u ",
               l.seq,l.serial,lost,l.overflow,l.overlap,l.orphan,l.phaseMiss);
        if (which==1) v->votes(db);
        else if (which==2) v->boot(db);
        else if (which==3) v->votes(db,true);
        else if (which==4) v->database(db);
        else v->trace(db);
        rc=v->truncated ? EOVERFLOW : SYSCTL_OUT(req,v->text,v->used+1);
    }
    IOFreeData(v,sizeof(View));
    return rc;
}

SYSCTL_PROC(_kern, OID_AUTO, tb710fu_rpmh_trace, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED,
    nullptr, 0, readLedger, "A", "RPMh verified SLEEP/WAKE plan and advisory VCD checks");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_rpmh_votes, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED,
    nullptr, 1, readLedger, "A", "RPMh per-source votes at prepare, completion and now");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_rpmh_boot, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED,
    nullptr, 2, readLedger, "A", "First observed DRV2 slots, including inactive candidates");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_rpmh_extra, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED,
    nullptr, 3, readLedger, "A", "RPMh GPU, Iris and camera requests and last checked values");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_rpmh_db, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED,
    nullptr, 4, readLedger, "A", "RPMh cmd-db target metadata, aliases and parse diagnostics");
} // namespace

extern "C" void tb710fu_rpmh_first(unsigned source, uintptr_t rsc) {
    if (!rsc || source>=TbRpmhSourceCount || !claim(firstState)) return;
    initial.writesBefore=__atomic_load_n(&attempts,__ATOMIC_ACQUIRE);
    initial.sample(source,[rsc](unsigned off) {
        return *reinterpret_cast<volatile uint32_t *>(rsc+off);
    });
    initial.writesAfter=__atomic_load_n(&attempts,__ATOMIC_ACQUIRE);
    __atomic_store_n(&firstState,2u,__ATOMIC_RELEASE);
}

extern "C" void tb710fu_rpmh_catalog(const uint8_t *db, size_t bytes) {
    if (!claim(catalogState)) return;
    const bool ok=catalog.read(db,bytes);
    if (!ok) memset(&catalog,0,sizeof(catalog));
    __atomic_store_n(&catalogState,ok ? 2u : 0u,__ATOMIC_RELEASE);
}

extern "C" uint32_t tb710fu_rpmh_fast_addr(unsigned which) {
    return __atomic_load_n(&catalogState,__ATOMIC_ACQUIRE)==2 ? catalog.fast(which) : 0u;
}

extern "C" unsigned tb710fu_rpmh_begin(unsigned source, const uint32_t *addr,
                                       const uint32_t *value, unsigned count) {
    __atomic_fetch_add(&attempts,1u,__ATOMIC_RELEASE);
    Access writer;
    if (!writer.ok) return 0;
    Ledger &owner=source<TbRpmhGpu ? book : extra;
    const unsigned ticket=owner.begin(source,addr,value,count);
    if (ticket) book.serial=extra.serial=ticket;
    return ticket;
}

extern "C" void tb710fu_rpmh_end(unsigned ticket, unsigned receipt) {
    if (!ticket) return;
    Access writer;
    if (writer.ok) book.end(ticket,receipt,&extra);
}

extern "C" void tb710fu_rpmh_prepare(unsigned seq) {
    Access writer;
    if (writer.ok) { book.prepare(seq); extra.prepare(seq); }
}

extern "C" void tb710fu_rpmh_capture(unsigned seq, const TbRpmhPlan *plan, uint32_t known,
                                     unsigned count) {
    Access writer;
    if (writer.ok) book.capture(seq,plan,known,count);
}

extern "C" void tb710fu_rpmh_complete(unsigned seq, unsigned veto, unsigned undo) {
    Access writer;
    if (writer.ok && !(book.seq==seq && extra.seq==seq && book.complete && extra.complete)) {
        book.finish(seq,veto,undo);
        extra.finish(seq,veto,undo);
    }
}

#include "Tb710fuRpmhExperiment.h"
// Non-blocking, also used by the final boot-core check.
extern "C" int tb710fu_rpmh_exp_votes(unsigned seq,unsigned level,TbExp::Votes *out) {
    if (!out || __atomic_load_n(&catalogState,__ATOMIC_ACQUIRE)!=2) return 0;
    const First *boot=level==5 && __atomic_load_n(&firstState,__ATOMIC_ACQUIRE)==2 ? &initial : nullptr;
    Access guard(false);
    return guard.ok && !__atomic_load_n(&missed,__ATOMIC_ACQUIRE) &&
           TbExp::snapshot(catalog,book,extra,seq,level,*out,boot);
}
