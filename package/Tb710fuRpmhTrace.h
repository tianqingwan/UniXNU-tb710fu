// SPDX-License-Identifier: BSD-2-Clause-Patent
#ifndef TB710FU_RPMH_TRACE
#define TB710FU_RPMH_TRACE 1

#include <stddef.h>
#include <stdint.h>

// A ticket marks an attempted hardware request, not a client ownership grant.
// Distinguish normal CPU policy from its temporary sleep and recovery writes.
enum TbRpmhSource {
    TbRpmhCpu, TbRpmhPark, TbRpmhResume, TbRpmhAdsp, TbRpmhHandoff,
    TbRpmhUsb, TbRpmhWcn, TbRpmhGpu, TbRpmhIris, TbRpmhIrisBoot, TbRpmhCamera, TbRpmhSourceCount
};
enum TbRpmhReceipt {
    TbRpmhPending, TbRpmhDelay, TbRpmhIrqBit, TbRpmhIrqIdle,
    TbRpmhTimeout, TbRpmhCleanup, TbRpmhRefused, TbRpmhInvalidIrq,
    TbRpmhIrqCmd, TbRpmhIrqIdleCmd, TbRpmhReceiptCount
};

#ifdef __cplusplus
extern "C" {
#endif
// USB, DSP and Bluetooth can also be built without the services archive.
#if defined(TB_RPMH_OPTIONAL) && defined(__APPLE__)
#define TB_RPMH_IMPORT __attribute__((weak_import))
#else
#define TB_RPMH_IMPORT
#endif
void tb710fu_rpmh_first(unsigned source, uintptr_t rsc) TB_RPMH_IMPORT;
unsigned tb710fu_rpmh_begin(unsigned source, const uint32_t *addr, const uint32_t *value,
                            unsigned count) TB_RPMH_IMPORT;
void tb710fu_rpmh_end(unsigned ticket, unsigned receipt) TB_RPMH_IMPORT;
#undef TB_RPMH_IMPORT

void tb710fu_rpmh_catalog(const uint8_t *bytes, size_t count);
// Immutable, validated BCM lookup. 0 selects MC4, 1 selects SH5. Zero address means unknown.
uint32_t tb710fu_rpmh_fast_addr(unsigned which);
void tb710fu_rpmh_prepare(unsigned seq);
void tb710fu_rpmh_complete(unsigned seq, unsigned veto, unsigned undo);
struct TbRpmhPlan { uint32_t addr, sleep, wake; };
void tb710fu_rpmh_capture(unsigned seq, const struct TbRpmhPlan *plan, uint32_t known,
                          unsigned count);
#ifdef __cplusplus
}

// The snapshot is taken only after successful TCS readback. Templates retain
// their original layout, values and order. No global dependency on LPM types.
template<class Vote>
static inline void tb710fu_rpmh_armed(unsigned seq, const Vote *votes,
                                      const uint32_t *wake, uint32_t known, unsigned count)
{
    if (!count || count > 32u) return;
    TbRpmhPlan plan[32];
    for (unsigned i=0; i<count; ++i)
        plan[i]={votes[i].addr, votes[i].sleepVal, wake[i]};
    tb710fu_rpmh_capture(seq, plan, known, count);
}
#endif
#endif
