"""Offline PL380 tests. No command, service or board access is required."""
import copy
import json
import plistlib
import subprocess
import unittest
from unittest.mock import patch

import pl380_daily as daily


def fake_read(*args):
    if args[0] == '/usr/sbin/ioreg':
        return plistlib.dumps([{
            'ExternalConnected': True, 'IsCharging': True, 'Temperature': 3034,
            'Voltage': 4400, 'InstantAmperage': 950,
            'Tb710fuBatteryPowerValid': True, 'Tb710fuPowerCycle': 14,
            'Tb710fuNotifyUsbCount': 7, 'CurrentCapacity': 78, 'MaxCapacity': 100,
            'UnrelatedProperty': 'not included',
        }])
    if args[0] == '/usr/bin/vm_stat':
        return (b'Mach Virtual Memory Statistics: (page size of 16384 bytes)\n'
                b'Pages occupied by compressor:       32768.\nPageouts: 25.\n'
                b'Swapouts: 0.\nSwapins: 0.\n')
    if args[0:2] != ('/usr/sbin/sysctl', '-n'):
        raise AssertionError('unexpected command')
    return {
        'kern.uuid': 'kernel-a',
        'kern.bootsessionuuid': 'boot-a',
        'hw.tb710fu_panel_status': 'direct=12 retired=12 mapfail=0 missed8=2',
        'kern.tb710fu_standby_status': 'v=1 off=0 edges=3 entries=1 will=2',
        'kern.tb710fu_power_mode': '0',
        'kern.tb710fu_brightness': '40',
        'kern.tb710fu_panel_hz': '144',
        'kern.tb710fu_promotion': '1',
        'kern.tb710fu_pogo_attached': '1',
        'kern.memorystatus_vm_pressure_level': '1',
        'kern.tb710fu_perf_status': 'v=1 mode=0 age_ms=5 governor_dc=387 taper_pm=0 gpu_valid=1 gpu_dc=329',
    }[args[2]].encode()


def fixture(mode=0):
    with patch.object(daily, 'run', side_effect=fake_read), \
            patch.object(daily.sys, 'platform', 'darwin'), \
            patch.object(daily.platform, 'machine', return_value='arm64'), \
            patch.object(daily, 'work', side_effect=lambda *_: dict(
                elapsed_s=3.0, blocks=1200, cpu_s=2.6, mib_per_s=100.0)):
        r = daily.sample(0, 9)
    r['mode'] = r['before']['board_mode'] = r['after']['board_mode'] = r['first']['mode'] = mode
    r['sampled'] = 'fake-' + str(mode)
    for row in r['blocks']:
        row['performance']['mode'] = mode
    return r


class Offline(unittest.TestCase):
    def test_sample(self):
        r = fixture()
        self.assertNotIn('UnrelatedProperty', json.dumps(r))
        self.assertNotIn('boot-a', json.dumps(r))
        self.assertEqual(r['before']['vm']['compressed_mib'], 512.0)
        self.assertEqual(r['before']['power']['temperature_c'], 30.34)
        self.assertEqual(r['after']['power']['battery_net_mw'], 4180)
        r['after']['panel']['retired'] += 3
        result = daily.summarize(r)
        self.assertEqual(result['panel_counter_delta']['retired'], 3)
        self.assertFalse(result['battery_life_inferred'])
        self.assertEqual(result['median_mib_s'], 100)
        self.assertFalse(result['battery_cycle_changed'])

    def test_battery(self):
        row = dict(Tb710fuBatteryPowerValid=True, Voltage=4000, Amperage=2**32 - 500)
        self.assertEqual(daily.power(row)['battery_net_mw'], -2000)
        self.assertEqual(daily.power(dict(row, Amperage=-500))['battery_net_mw'], -2000)
        self.assertIsNone(daily.power(dict(row, Tb710fuBatteryPowerValid=False))['battery_net_mw'])
        self.assertIsNone(daily.power({})['temperature_c'])

    def test_rejected_changes(self):
        control = fixture()
        for field, val in [
                ('boot', 'x'), ('kernel', 'y'), ('board_mode', 2), ('pressure', 2),
                ('brightness', 20), ('brightness', 0), ('hz', 60), ('promotion', 2),
                ('attached', 0), ('power.external', False), ('power.charging', False),
                ('power.usb_events', 8), ('power.temperature_c', 45),
                ('power.temperature_c', None), ('standby.entries', 3),
                ('standby.off', 1), ('standby.edges', 5), ('panel.retired', 0),
                ('panel.mapfail', 1), ('vm.pageouts', 0)]:
            r = copy.deepcopy(control)
            endpoint = r['after']
            path = field.split('.')
            if len(path) > 1:
                endpoint = endpoint[path[0]]
            endpoint[path[-1]] = val
            with self.subTest(field=field, value=val), self.assertRaises(ValueError):
                daily.summarize(r)

    def test_work(self):
        data = daily.payload()
        self.assertEqual(len(data), 262144)
        self.assertEqual(data, daily.payload())
        self.assertGreater(daily.work(data, 0.01)['blocks'], 0)

    def test_bad_window(self):
        for key, val in [('mib_per_s', 0), ('blocks', 0), ('elapsed_s', 4)]:
            r = fixture()
            r['blocks'][0][key] = val
            with self.subTest(key=key), self.assertRaises(ValueError):
                daily.summarize(r)

    def test_sensor_guards(self):
        perf = 'v=1 mode=0 age_ms=0 governor_dc=387 taper_pm=0 gpu_valid=1 gpu_dc=329'
        for key, value in [('age_ms=0', 'age_ms=2501'), ('governor_dc=387', 'governor_dc=820'),
                           ('gpu_dc=329', 'gpu_dc=821'), ('governor_dc=387', 'governor_dc=0')]:
            with patch.object(daily, 'ctl', return_value=perf.replace(key, value)), \
                    self.subTest(value=value), self.assertRaises(ValueError):
                daily.status()
        busy = subprocess.CalledProcessError(1, ['sysctl'])
        with patch.object(daily, 'ctl', side_effect=[busy, perf]), patch.object(daily.time, 'sleep'):
            self.assertEqual(daily.status()['governor_dc'], 387)

    def test_compare(self):
        low, auto, high = fixture(1), fixture(), fixture(2)
        self.assertTrue(daily.compare([low, auto, high])['same_boot'])
        high['first']['governor_dc'] += 57
        self.assertTrue(daily.compare([low, auto, high])['repeat_after_cooling'])
        with self.assertRaises(ValueError):
            daily.compare([low, low])
        for field in ('kernel', 'boot', 'brightness', 'attached', 'hz'):
            r = copy.deepcopy(high)
            r['before'][field] = r['after'][field] = {'kernel': 'b', 'boot': 'b',
                                                       'brightness': 42, 'attached': 0,
                                                       'hz': 60}[field]
            with self.subTest(field=field), self.assertRaises(ValueError):
                daily.compare([auto, r])


if __name__ == '__main__':
    unittest.main()
