# PL383 · SM8650 UFS AHB retention

## What the previous run established

PL382 returned through the inline path. Its first failure was step 18, lane 8,
GCC UFS page +0x024, 0x80000003. Both masks were 0xff. The last frame
reported zero EXIT attempts and link undo. The display was garbled and disk
I/O failed. This localizes the software stop before REF_CLK restoration. It
cannot distinguish a broken clock from an idle HW-controlled branch. There
was no measured system-wide low-power residency in that run.

## References and scope

* [TB710FU dev](https://github.com/limingerf/UniXNU-tb710fu/blob/7103b17ddaa5dc6f8ddebaf5589e3e7b3de6bd79/package/Tb710fuSleepLpm.cpp#L675-L742)
  supplies the SM8650 register map, symbol muxes, Hibern8 and reference-clock
  ordering. Keep PL382's bounded UIC, rollback and first-error handling.
* [OnePlus clocks](https://github.com/yzddmr6/onepluspad-2pro-macos/blob/58fbb28c3de8e10b79753f79461ecf30169f9f17/drivers/soc/ufs/UfsSleepClocks.h#L51-L86)
  separate HW-controlled clocks from static halt polling. Its
  [root controller](https://github.com/yzddmr6/onepluspad-2pro-macos/blob/58fbb28c3de8e10b79753f79461ecf30169f9f17/drivers/soc/ufs/RootPower.h#L349-L362)
  records HCE, both UTRLBA halves and UTRLRSR. The three relevant files
  including the clock test agree with 9a7f8d0d.
* [GT13 source credits](https://github.com/liub33960-svg/xiaoxin-gt13-tb378fc-macos/blob/dd73ff5d4f12fef738b4fe76d2b16618c1d16229/source/UPSTREAM_CREDITS.md)
  lead to the SM8750 family. See the [bus eligibility check](https://github.com/PickaxeHit/zhiyu-macos/blob/a5f9f424c9ae5cdeafd4b48fdf96b5b767e65053/third_party/sm8750/drivers/soc/ufs/NativeUfs.cpp#L907-L943)
  and the [0x88000003 test](https://github.com/PickaxeHit/zhiyu-macos/blob/a5f9f424c9ae5cdeafd4b48fdf96b5b767e65053/third_party/sm8750/drivers/soc/ufs/tests/sleep_clocks.cpp#L180-L187).
  SM8650 power savings still require a separate measurement.
* Linux v6.19 [branch logic](https://github.com/torvalds/linux/blob/v6.19/drivers/clk/qcom/clk-branch.c#L62-L87),
  [UFS PHY domain](https://github.com/torvalds/linux/blob/v6.19/drivers/clk/qcom/gcc-sm8650.c#L3477-L3484)
  and [GDSCR bits](https://github.com/torvalds/linux/blob/v6.19/drivers/clk/qcom/gdsc.c#L20-L28).
  Keep this board's offsets. No PHY_AUX, TCSR, rail, GDSC or HWCG writes added.

## Board-layer policy

1. In mode 2 snapshot the same eight branches. Observe AHB throughout and
   never write its CBCR, including partial entry and retry. When all votes
   started enabled, expect masks 0x7f and 0x7f. The energy cost of retaining
   the shared software enable is unknown.
2. With both original AHB control bits set, require GDSCR PWR_ON and no
   SW_COLLAPSE, original enabled AXI and AGGRE votes with stable low bits,
   and ON, FSM_ON or HWCG for each feed. Re-read AHB low bits. Reject
   all-ones reads. Check these conditions before the entry witness and on
   every unwind pass before any HCI read. A confirmed HWCG branch may be
   idle even with CLK_OFF set. For other AHB modes retain physical ON/FSM
   polling with a fresh control comparison on every sample.
3. On the automatic path preflight HCE.EN, UTRLRSR.RUN and the nonzero
   64-bit transfer list address before changing IE/AHIT. Check those enable
   bits and both original address halves on return, then recheck the bus
   before writing CFG1. Do not publish DMA addresses. A failed preflight
   returns -14 before ENTER. An unproven return is -7, with no REF_CLK write
   or EXIT on that pass. The existing bounded second unwind must qualify
   independently. A fatal undo still poisons subsequent attempts.
4. The existing PL381/382 CDC layout is unchanged. The journal adds
   ahb_before (snapshot), ahb_resume (last AHB read during unwind) and
   ahb_checks. Values mean 0 for no automatic proof, 1 for entry retained,
   2 for return bus accepted before final proof, 3 for controller and final
   bus accepted. Each new unwind clears this progress. First failure stays
   in ufs_step and related fields. A failed address comparison records
   a boolean mismatch only. On an unclean wake CDC may be the only evidence.
   See [observer behavior](PL383_OBSERVER.md).

## Acceptance

The MMIO model exercises the real masked owner. It cannot guarantee a real
MMIO transaction completes. A normal boot leaves the transition untested.
Use a separate attended short open-cover run with external CDC, UFS 2,
RPMh 1 and default Wi-Fi. Require normal display, input, root I/O and
unchanged boot, valid wake evidence, no veto/undo/poison/first error, matching
clock masks, REF_CLK, one successful EXIT, controls and HCS. Check both AHB
samples and the proof above. Reject a recovered retry as a clean baseline.
Only then consider isolated Wi-Fi endpoint sleep. Report APSS, CXSD, DDR
and AOSD separately. Battery savings need a longer controlled comparison.
