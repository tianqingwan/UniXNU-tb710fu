// SPDX-License-Identifier: BSD-2-Clause-Patent
// Included inside the input driver's private namespace. One masked writer
// (the boot CPU) and normal PM edges. Never claim an IRQ or clear a child.
// Readers consume only a completed record through a bounded sequence check.
namespace BoardTrace {
enum Source : unsigned { Unknown, Key, Alarm, Cover, PollKey, PollCover };
struct Record {
    uint32_t seq, entries, initial, event, polls, rejected, finalId, source;
    uint32_t closed, gpio, cfg1, cfg109, pdcValid, gicKey, gicCover;
    uint32_t spmiValid, pon, ponEe, rtc, rtcEe, gpioValid;
};
static Record live, saved;
static unsigned mode, channels, epoch;
static Region pdc;
static struct sysctl_oid nodes[3];

static void begin() {
    if (!mode) return;
    live = {};
    live.seq = __atomic_load_n(&gStandbyWill, __ATOMIC_RELAXED);
    live.entries = armcpu_sleep_stats.entries;
    live.initial = live.event = live.finalId = UINT32_MAX;
    live.closed = unsigned(gStandbyCoverClosed);
    if ((channels & 2) && gCoverPin.va) {
        live.gpio = rd32(gCoverPin,4);
        live.gpioValid = live.gpio != UINT32_MAX;
        live.gicCover = armcpu_gic_spi_status(656);
    }
    if (channels & 1) live.gicKey = armcpu_gic_spi_status(513);
    if (pdc.va) {
        TbWake::Pdc snapshot{};
        snapshot.read([](unsigned off) { return rd32(pdc,off); });
        live.cfg1 = snapshot.cfg1;
        live.cfg109 = snapshot.cfg109;
        live.pdcValid = unsigned(snapshot.layout) >= unsigned(TbWake::Pdc::Layout::Bank);
    }
    if ((mode & TbWake::ReadPic) && gSpmiCore.va && gSpmiCnfg.va) {
        TbWake::Spmi bus{};
        bus.read(gKeys.pon_apid,__atomic_load_n(&gRtcApid,__ATOMIC_ACQUIRE),
            [](unsigned off) { return rd32(gSpmiCore,off); },
            [](unsigned off) { return rd32(gSpmiCnfg,off); });
        live.spmiValid = bus.valid;
        live.pon = unsigned(bus.pon.irq);
        live.ponEe = unsigned(bus.pon.irqEe);
        live.rtc = unsigned(bus.alarm.irq);
        live.rtcEe = unsigned(bus.alarm.irqEe);
    }
}
static void candidate(unsigned id) {
    if (!mode) return;
    if (live.initial == UINT32_MAX) live.initial = id;
    if (id == 27) ++live.polls;
    else if (live.event == UINT32_MAX) live.event = id;
}
static int confirm(unsigned id, Source why) {
    if (mode) { live.finalId = id; live.source = why; }
    return 1;
}
static void finish() {
    if (!mode) return;
    // Store individually so no reader races an ordinary structure copy.
    __atomic_add_fetch(&epoch,1u,__ATOMIC_ACQ_REL);
#define TB_TRACE_FIELDS(X) X(seq) X(entries) X(initial) X(event) X(polls) X(rejected) X(finalId) X(source) \
    X(closed) X(gpio) X(cfg1) X(cfg109) X(pdcValid) X(gicKey) X(gicCover) X(spmiValid) X(pon) X(ponEe) X(rtc) X(rtcEe) X(gpioValid)
#define TB_TRACE_STORE(x) __atomic_store_n(&saved.x,live.x,__ATOMIC_RELAXED);
    TB_TRACE_FIELDS(TB_TRACE_STORE)
#undef TB_TRACE_STORE
    __atomic_add_fetch(&epoch,1u,__ATOMIC_RELEASE);
}
static int readout(struct sysctl_oid *, void *, int which, struct sysctl_req *req) {
    if (req->newptr) return EPERM;
    const unsigned before = __atomic_load_n(&epoch,__ATOMIC_ACQUIRE);
    if (before & 1u) return EBUSY;
    Record a{};
#define TB_TRACE_LOAD(x) a.x = __atomic_load_n(&saved.x,__ATOMIC_RELAXED);
    TB_TRACE_FIELDS(TB_TRACE_LOAD)
#undef TB_TRACE_LOAD
#undef TB_TRACE_FIELDS
    __atomic_thread_fence(__ATOMIC_ACQUIRE);
    if (before != __atomic_load_n(&epoch,__ATOMIC_ACQUIRE)) return EBUSY;
    char buf[512];
    int n;
    if (!which)
        n=snprintf(buf,sizeof(buf),"v=2 seq=%u status=%s mode=%u mask=%u entry=%u first=%u first_irq=%u "
            "final_irq=%u confirmed=%u polls=%u rejected=%u lid_closed=%u",
            a.seq,before?"restored":"init",mode,channels,a.entries,a.initial,a.event,a.finalId,
            a.source,a.polls,a.rejected,a.closed);
    else if (which==1)
        n=snprintf(buf,sizeof(buf),"v=2 seq=%u gpio_valid=%u gpio66=%x pdc_valid=%u pdc1=%x pdc109=%x gic513=%u gic656=%u",
            a.seq,a.gpioValid,a.gpio,a.pdcValid,a.cfg1,a.cfg109,a.gicKey,a.gicCover);
    else
        n=snprintf(buf,sizeof(buf),"v=2 seq=%u valid=%u pon_irq=%d pon_ee=%d alarm_irq=%d alarm_ee=%d",
            a.seq,a.spmiValid,int(a.pon),int(a.ponEe),int(a.rtc),int(a.rtcEe));
    if (n<0 || unsigned(n)>=sizeof(buf)) return EOVERFLOW;
    return SYSCTL_OUT(req,buf,n+1);
}
static void install() {
    unsigned requested=0, mask=0;
    if (!PE_parse_boot_argn("tb710fu-wake-trace",&requested,sizeof(requested)) ||
        !TbWake::enabled(requested) || mode) return;
    (void)PE_parse_boot_argn("tb710fu-w",&mask,sizeof(mask));
    channels=mask & 3u;
    if (requested & TbWake::ReadPdc) {
        IODeviceMemory *mem = IODeviceMemory::withRange(TbWake::PdcBase,TbWake::PdcBytes);
        if (mem) {
            auto *mapping = mem->map(kIOMapAnywhere | kIOMapInhibitCache | kIOMapReadOnly);
            mem->release();
            if (mapping && mapping->getLength() >= TbWake::PdcBytes) {
                pdc.keep = mapping;
                pdc.va = mapping->getVirtualAddress();
            } else if (mapping) mapping->release();
        }
    }
    mode=requested;
    for (int j=0;j<3;++j) {
        auto &o=nodes[j];
        o.oid_parent=&sysctl__kern_children;
        o.oid_number=OID_AUTO;
        o.oid_kind=int(CTLTYPE_STRING|CTLFLAG_RD|CTLFLAG_LOCKED|CTLFLAG_OID2);
        o.oid_name=j==0?"tb710fu_wake_trace":j==1?"tb710fu_wake_routes":"tb710fu_wake_spmi";
        o.oid_arg2=j;
        o.oid_handler=readout;
        o.oid_fmt="A";
        o.oid_descr="TB710FU passive platform wake snapshot";
        o.oid_version=SYSCTL_OID_VERSION;
        sysctl_register_oid(&o);
    }
}
}
