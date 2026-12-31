"""Regression tests for the Darwin RPMh timestamp code generation check."""
import struct
import unittest

from verify_sleep_clock import check_cover_clock, check_reads, verify


def code(*words):
    return struct.pack(f'<{len(words)}I', *words)


# Prepare and resume excerpts from Apple Clang's Tb710fuCpuFreq.o. The broken
# 7c88b6e build stored x8 after each ISB without reading CNTVCT_EL0.
PREPARE = [0xd53be008, 0xb9012aa8, 0xd5033fdf, 0xd53be048, 0xf90092a8]
RESUME = [0xd53be008, 0xb9019aa8, 0xf94002e8, 0x39418101, 0x9104c2a0,
          0x94000000, 0xd5033fdf, 0xd53be048, 0xf900caa8]
GOOD = code(*PREPARE, *RESUME)
BROKEN = code(*PREPARE[:-2], PREPARE[-1], *RESUME[:-2], RESUME[-1])


def fixture(body, kind):
    """Tiny object, native kernel or fileset. A second function always has valid reads."""
    def header(filetype, size):
        return code(0xfeedfacf, 0x100000c, 0xc0000002, filetype, 2, size, 0, 0)

    def segment(offset, size, sections, va=0x1000):
        return struct.pack('<II16s4Q4I', 0x19, 72 + 80 * sections, b'__TEXT', va,
                           size, offset, size, 5, 5, sections, 0)

    inner = 0x100 if kind == 12 else 0
    start = inner + 32 + 152 + 24
    text = body + GOOD
    names = b'\0_tb710fu_cpu_sleep_event\0_next\0'
    symbols = b''.join(struct.pack('<IBBHQ', name, typ, 1, 0, va) for name, typ, va in
                       [(1, 0x24, 0x9999), (1, 0x0f, 0x1000),
                        (names.index(b'_next'), 0x0f, 0x1000 + len(body))])
    symoff = start + len(text)
    size = symoff + len(symbols) + len(names)
    outer = b''
    if inner:
        entry = struct.pack('<IIQQII24s', 0x80000035, 56, 0x1000, inner, 32, 0, b'com.apple.kernel')
        outer = (header(12, 72 + len(entry)) + segment(0, size, 0) + entry).ljust(inner, b'\0')
    section = struct.pack('<16s16sQQ8I', b'__text', b'__TEXT', 0x1000, len(text),
                          start, 2, 0, 0, 0x80000400, 0, 0, 0)
    symtab = code(2, 24, symoff, 3, symoff + len(symbols), len(names))
    text_segment = segment(0, size, 1, 0x1000 - start) if kind == 2 else segment(start, len(text), 1)
    return (outer + header(2 if inner else kind, 176) + text_segment
            + section + symtab + text + symbols + names)


class SleepClockTests(unittest.TestCase):
    def test_hall_debounce_clock(self):
        words = [0xd53be008, 0xd5033fdf, 0xd53be048, 0xd5033fdf, 0xd53be049]
        self.assertEqual(check_cover_clock(code(*words)), (8, 16))
        for i, op in enumerate(words):
            with self.subTest(i=i), self.assertRaises(ValueError):
                check_cover_clock(code(*words[:i], 0xd503201f, *words[i+1:]))
            if i in (0, 2, 4):
                with self.subTest(zero_register=i), self.assertRaises(ValueError):
                    check_cover_clock(code(*words[:i], op | 31, *words[i+1:]))

    def test_both_samples_at_all_stages(self):
        for kind in (1, 2, 12):
            with self.subTest(kind=kind):
                data = fixture(GOOD, kind)
                result = verify(data)
                start = data.index(GOOD)
                self.assertEqual(result['prepare_cntvct_offset'], start + 12)
                self.assertEqual(result['resume_cntvct_offset'], start + 48)

    def test_old_build_cannot_borrow_reads_from_next_function(self):
        for kind in (1, 2, 12):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, 'CNTVCT_EL0 reads, found 0'):
                verify(fixture(BROKEN, kind))

    def test_missing_or_ambiguous_symbol(self):
        data = fixture(GOOD, 12)
        with self.assertRaisesRegex(ValueError, 'found 0'):
            verify(data.replace(b'_tb710fu', b'_missing'))
        with self.assertRaisesRegex(ValueError, 'found 2'):
            verify(data.replace(code(1, 0x124), code(1, 0x10f)))

    def test_different_register_allocation(self):
        variant = PREPARE.copy()
        variant[3] = 0xd53be04b  # MRS x11, CNTVCT_EL0
        variant[4] = 0xf90092ab  # STR x11
        self.assertEqual(check_reads(code(*variant, *RESUME)), (12, 48))

    def test_bad_instruction_or_store(self):
        for index, word in [(3, 0xd503201f), (12, 0xd53be008), (2, 0xd503201f),
                            (11, 0xd503201f), (3, 0xd53be05f), (4, 0xf90092a9),
                            (13, 0xb9019aa8), (13, 0xf90092a8)]:
            words = PREPARE + RESUME
            words[index] = word
            with self.subTest(index=index, word=hex(word)), self.assertRaises(ValueError):
                check_reads(code(*words))
        with self.assertRaisesRegex(ValueError, 'same timestamp'):
            check_reads(code(*PREPARE, *PREPARE))


if __name__ == '__main__':
    unittest.main()
