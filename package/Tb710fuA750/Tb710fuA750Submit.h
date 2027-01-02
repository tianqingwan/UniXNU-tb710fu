// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once

extern "C" int tb710fu_a750_submit_begin(void);
extern "C" void tb710fu_a750_submit_end(void);

// NativeAdrenoSubmit serializes submit/recovery with its existing lock.
// Include preparation and every early return, not just a successful WPTR.
struct TbA750SubmitScope {
    const bool entered;
    TbA750SubmitScope() : entered(tb710fu_a750_submit_begin() != 0) {}
    ~TbA750SubmitScope() { if (entered) tb710fu_a750_submit_end(); }
    TbA750SubmitScope(const TbA750SubmitScope &) = delete;
    TbA750SubmitScope &operator=(const TbA750SubmitScope &) = delete;
};
