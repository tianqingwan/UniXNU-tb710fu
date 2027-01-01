#!/usr/bin/env python3
"""PL380 daily-use comparison. Read-only probes, bounded single-worker load."""
import argparse
import datetime
import json
import hashlib
import platform
import plistlib
import random
import re
import statistics
import subprocess
import sys
import time
import zlib
from pathlib import Path


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def run(*args):
    return subprocess.check_output(args, timeout=5, stderr=subprocess.DEVNULL)


def ctl(key):
    return run('/usr/sbin/sysctl', '-n', key).decode().strip()


def fields(text):
    return {k: int(v) for k, v in re.findall(r'(?:^|\s)(\w+)=(-?\d+)(?=\s|$)', text)}


def signed32(value):
    return ((value + 2**31) % 2**32) - 2**31 if value is not None else None


def power(row):
    # Only signed battery-terminal readings. USB input and system load differ.
    ma = signed32(row.get('InstantAmperage', row.get('Amperage')))
    mv = row.get('Voltage')
    net = (ma * mv / 1000 if row.get('Tb710fuBatteryPowerValid') and
           ma is not None and mv and mv > 0 else None)
    temp = signed32(row.get('Temperature'))
    return dict(external=row.get('ExternalConnected'), charging=row.get('IsCharging'),
                capacity_pct=row.get('CurrentCapacity') if row.get('MaxCapacity') == 100 else None,
                temperature_c=temp / 100 if temp is not None else None,
                cycle=row.get('Tb710fuPowerCycle'), usb_events=row.get('Tb710fuNotifyUsbCount'),
                sample_continuous_ms=row.get('Tb710fuPowerSampleContinuousMs'),
                battery_net_mw=net)


def snapshot():
    rows = plistlib.loads(run('/usr/sbin/ioreg', '-a', '-r', '-c', 'Tb710fuBattery', '-d', '1'))
    require(len(rows) == 1, 'expected exactly one TB710FU power service')
    vm = run('/usr/bin/vm_stat').decode()
    page = int(re.search(r'page size of (\d+) bytes', vm)[1])
    mem = {k: int(v) for k, v in re.findall(r'^([\w ]+):\s*(\d+)', vm, re.M)}
    panel = fields(ctl('hw.tb710fu_panel_status'))
    standby = fields(ctl('kern.tb710fu_standby_status'))
    boot = ctl('kern.bootsessionuuid')
    require(bool(boot), 'missing boot identity')
    return dict(kernel=ctl('kern.uuid'), boot=hashlib.sha256(boot.encode()).hexdigest(),
                board_mode=int(ctl('kern.tb710fu_power_mode')),
                brightness=int(ctl('kern.tb710fu_brightness')),
                hz=int(ctl('kern.tb710fu_panel_hz')),
                promotion=int(ctl('kern.tb710fu_promotion')),
                attached=int(ctl('kern.tb710fu_pogo_attached')),
                power=power(rows[0]),
                panel={k: panel[k] for k in ('retired', 'mapfail', 'missed8')},
                standby={k: standby[k] for k in ('off', 'edges', 'entries', 'will')},
                vm=dict(compressed_mib=round(page * mem['Pages occupied by compressor'] / 2**20, 2),
                        pageouts=mem['Pageouts'], swapouts=mem['Swapouts'], swapins=mem['Swapins']),
                pressure=int(ctl('kern.memorystatus_vm_pressure_level')))


def condition(s):
    return [s[k] for k in ('kernel', 'boot', 'brightness', 'hz', 'promotion', 'attached')] + [
        s['power'][k] for k in ('external', 'charging', 'usb_events')]


def safe(s, mode):
    require(s['kernel'] and s['boot'] and s['board_mode'] == mode, 'kernel mode or identity mismatch')
    require(s['pressure'] == 1, 'memory pressure changed')
    require(s['brightness'] > 0 and not s['standby']['off'], 'panel is off')
    require(s['hz'] in (60, 120, 144), 'panel refresh unavailable')
    p = s['power']
    require(p['external'] in (True, False) and p['charging'] in (True, False), 'power state unknown')
    require(p['temperature_c'] is not None and 0 < p['temperature_c'] < 45, 'battery temperature guard')


def status():
    # The governor uses a try-lock; retry transient EAGAIN without busy polling.
    for attempt in range(4):
        try:
            perf = fields(ctl('kern.tb710fu_perf_status'))
            break
        except subprocess.CalledProcessError:
            if attempt == 3:
                raise
            time.sleep(0.1)
    require(perf['v'] == 1 and 0 <= perf['age_ms'] <= 2500, 'missing or stale governor')
    require(0 < perf['governor_dc'] < 820, 'missing or hot governor temperature')
    require(not perf['gpu_valid'] or perf['gpu_dc'] < 820, 'GPU temperature guard')
    return perf


def payload():
    # Local, deterministic data. Keep both working set and compression window small.
    generator = random.Random(380)
    return b''.join(generator.randbytes(4096) * 2 for _ in range(32))


def work(data, seconds):
    count = 0
    start = time.monotonic()
    cpu_start = time.process_time()
    while time.monotonic() - start < seconds:
        zlib.compress(data, 1)
        count += 1
    elapsed = time.monotonic() - start
    cpu = time.process_time() - cpu_start
    return dict(blocks=count, elapsed_s=round(elapsed, 6), cpu_s=round(cpu, 6),
                mib_per_s=round(count * len(data) / elapsed / 2**20, 3))


def sample(mode, seconds):
    require(sys.platform == 'darwin' and platform.machine() == 'arm64', 'live samples require arm64 macOS')
    before = snapshot()
    safe(before, mode)
    first = status()
    require(first['mode'] == mode, 'governor mode mismatch')
    data = payload()
    require(zlib.decompress(zlib.compress(data, 1)) == data, 'zlib round trip')
    rows = []
    for _ in range(seconds // 3):
        r = work(data, 3)
        r['performance'] = status()
        require(r['performance']['mode'] == mode, 'governor mode changed')
        require(ctl('kern.memorystatus_vm_pressure_level') == '1', 'memory pressure changed')
        require(fields(ctl('kern.tb710fu_standby_status'))['off'] == 0, 'panel turned off')
        rows.append(r)
    after = snapshot()
    return dict(format='tb710fu.daily.v1', sampled=datetime.datetime.now().astimezone().isoformat(),
                python=platform.python_version(), zlib=zlib.ZLIB_RUNTIME_VERSION, seconds=seconds,
                mode=mode, before=before, first=first, blocks=rows, after=after)


def delta(group, a, b, key):
    diff = b[group][key] - a[group][key]
    require(diff >= 0, group + ' counter reset: ' + key)
    return diff


def summarize(r):
    require(r['format'] == 'tb710fu.daily.v1' and r['mode'] in (0, 1, 2), 'wrong format or mode')
    a, b = r['before'], r['after']
    safe(a, r['mode'])
    safe(b, r['mode'])
    require(condition(a) == condition(b), 'changed display, accessory, boot or power conditions')
    require(a['standby'] == b['standby'], 'power or panel transition')
    require(len(r['blocks']) * 3 == r['seconds'] and 3 <= r['seconds'] <= 30, 'invalid block count')
    snapshots = [r['first']] + [w['performance'] for w in r['blocks']]
    require(all(v['mode'] == r['mode'] and 0 < v['governor_dc'] < 820 for v in snapshots),
            'inconsistent mode or temperature')
    rates = []
    for w in r['blocks']:
        require(3 <= w['elapsed_s'] < 4 and w['blocks'] > 0, 'incomplete CPU window')
        rate = round(w['blocks'] * 0.25 / w['elapsed_s'], 3)
        require(abs(rate - w['mib_per_s']) < 0.01, 'invalid reported throughput')
        rates.append(w['mib_per_s'])
    panel = {k: delta('panel', a, b, k) for k in a['panel']}
    require(panel['mapfail'] == 0, 'new panel mapping failure')
    return dict(mode=r['mode'], seconds=r['seconds'], median_mib_s=statistics.median(rates),
                min_mib_s=min(rates), max_mib_s=max(rates),
                governor_start_c=snapshots[0]['governor_dc'] / 10,
                governor_max_observed_c=max(v['governor_dc'] for v in snapshots) / 10,
                taper_max_observed_pm=max(v['taper_pm'] for v in snapshots),
                panel_counter_delta=panel, pageouts=delta('vm', a, b, 'pageouts'),
                swapouts=delta('vm', a, b, 'swapouts'),
                compressed_delta_mib=round(b['vm']['compressed_mib'] - a['vm']['compressed_mib'], 2),
                external=b['power']['external'], charging=b['power']['charging'],
                battery_cycle_changed=b['power']['cycle'] != a['power']['cycle'],
                battery_life_inferred=False)


def compare(samples):
    require(len(samples) >= 2, 'provide at least two samples')
    summaries = [summarize(r) for r in samples]
    start = samples[0]
    require(all(condition(r['before']) == condition(start['before']) and
                all(r[k] == start[k] for k in ('python', 'zlib', 'seconds')) for r in samples),
            'comparison conditions differ')
    require(len({r['sampled'] for r in samples}) == len(samples), 'duplicate samples')
    starts = [s['governor_start_c'] for s in summaries]
    return dict(samples=summaries, initial_temperature_range_c=round(max(starts) - min(starts), 1),
                repeat_after_cooling=max(starts) - min(starts) > 5,
                same_boot=True, battery_life_inferred=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--mode', type=int, choices=[0, 1, 2], help='expected active governor mode')
    group.add_argument('--compare', type=Path, nargs='+')
    parser.add_argument('--seconds', type=int, choices=range(3, 31, 3), default=9)
    args = parser.parse_args()
    if args.compare:
        result = compare([json.loads(p.read_text(encoding='utf-8')) for p in args.compare])
    else:
        result = sample(args.mode, args.seconds)
        result['summary'] = summarize(result)
    print(json.dumps(result, ensure_ascii=True, indent=2, allow_nan=False))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.SubprocessError, plistlib.InvalidFileException) as e:
        raise SystemExit('daily sample rejected: ' + str(e))
