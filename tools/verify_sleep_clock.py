"""Verify RPMh timestamps or Hall debounce counter reads in a TB710FU arm64e Mach-O."""
import argparse
import json
from pathlib import Path
import struct

from verify_storage_integration import load_audit, require


EVENT = '_tb710fu_cpu_sleep_event'
ISB = 0xd5033fdf
CNTFRQ = 0xd53be000  # MRS Xt, CNTFRQ_EL0
CNTVCT = 0xd53be040  # MRS Xt, CNTVCT_EL0


COVER = '8WakePort10stableOpenEv'


def event_code(data, symbol=EVENT):
    macho = load_audit().MachO
    image = macho(data)
    if image.kind == 12:  # MH_FILESET uses absolute file offsets, including in the inner image.
        require('com.apple.kernel' in image.entries, 'Missing com.apple.kernel')
        image = macho(data, image.entries['com.apple.kernel'][1])
        require(image.kind == 2, 'Expected embedded MH_EXECUTE')
    require(image.kind in (1, 2) and image.subtype & 0xffffff == 2, 'Expected arm64e object or kernel')

    # STABS may contain the same name with a stale address from before prelink.
    symbols = [s for s in image.nlists() if not s['kind'] & 0xe0 and s['kind'] & 0x0e == 0x0e]
    if symbol == COVER:
        # Private namespace may be encoded differently in object and kernel.
        matches = [s for s in symbols if s['name'].startswith('__ZNK') and s['name'].endswith(COVER)]
    else:
        matches = [s for s in symbols if s['name'] == symbol]
    require(len(matches) == 1, f'Expected one definition of {symbol}, found {len(matches)}')
    index, start = matches[0]['section'], matches[0]['value']
    require(1 <= index <= len(image.sections), f'Invalid section for {symbol}')
    section = image.sections[index - 1]
    end = section['va'] + section['size']
    require(section['name'] == '__text' and section['va'] <= start < end, f'{symbol} outside __text')
    stop = min((s['value'] for s in symbols if s['section'] == index and start < s['value'] < end),
               default=end)
    offset = image.offset(start, stop - start)
    require(not (offset | start | stop) & 3 and offset + stop - start <= len(data),
            f'Misaligned or truncated {symbol}')
    return offset, data[offset:offset + stop - start]


def check_reads(code):
    words = struct.unpack(f'<{len(code) // 4}I', code)

    def reads(opcode, name):
        indices = [i for i, op in enumerate(words) if op & ~31 == opcode]
        require(len(indices) == 2, f'{EVENT}: expected two {name} reads, found {len(indices)}')
        return indices

    def destination(i, width):
        # STR Wt/Xt, [Xn, #imm]. Follow the MRS result, independent of register allocation.
        reg = words[i] & 31
        opcode = 0xf9000000 if width == 8 else 0xb9000000
        require(i + 1 < len(words) and reg != 31 and words[i + 1] & 0xffc0001f == opcode | reg,
                f'{EVENT}+{i * 4:#x}: expected STR of the {width * 8}-bit MRS result')
        store = words[i + 1]
        return (store >> 5) & 31, ((store >> 10) & 0xfff) * width

    first, last = reads(CNTVCT, 'CNTVCT_EL0')
    hz1, hz2 = reads(CNTFRQ, 'CNTFRQ_EL0')
    require(hz1 < first < hz2 < last, f'{EVENT}: expected one timestamp per snapshot')
    destinations = []
    for hz, clock in ((hz1, first), (hz2, last)):
        require(words[clock - 1] == ISB, f'{EVENT}+{clock * 4:#x}: missing ISB before CNTVCT_EL0')
        base, offset = destination(clock, 8)
        # Snapshot::clockHz immediately follows the 64-bit Snapshot::clock.
        require(destination(hz, 4) == (base, offset + 8), f'{EVENT}: mismatched clock and frequency')
        destinations.append((base, offset))
    require(destinations[0] != destinations[1], f'{EVENT}: both reads overwrite the same timestamp')
    return first * 4, last * 4


def verify(data):
    start, code = event_code(data)
    first, last = check_reads(code)
    return {'symbol': EVENT, 'prepare_cntvct_offset': start + first, 'resume_cntvct_offset': start + last}


def check_cover_clock(code):
    words = struct.unpack(f'<{len(code) // 4}I', code)
    hz = [i for i, op in enumerate(words) if op & ~31 == CNTFRQ]
    reads = [i for i, op in enumerate(words) if op & ~31 == CNTVCT]
    require(len(hz) == 1 and len(reads) == 2 and hz[0] < reads[0] and words[hz[0]] & 31 != 31,
            'Expected one frequency read and two counter reads in WakePort::stableOpen')
    for i in reads:
        require(words[i - 1] == ISB and words[i] & 31 != 31,
                'Missing serialized Hall debounce timestamp')
    return tuple(i * 4 for i in reads)


def verify_cover(data):
    start, code = event_code(data, COVER)
    begin, sample = check_cover_clock(code)
    return {'symbol': COVER, 'begin_cntvct_offset': start + begin, 'sample_cntvct_offset': start + sample}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cover', action='store_true', help='check the P1 Hall sensor debounce')
    parser.add_argument('image', type=Path, help='arm64e driver .o or uncompressed kernel.macho')
    args = parser.parse_args()
    try:
        print(json.dumps((verify_cover if args.cover else verify)(args.image.read_bytes())))
    except (ValueError, AssertionError, struct.error) as exc:
        parser.error(f'{args.image}: sleep clock verification failed: {exc}')
