import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import monitor


HEADER = 'S   ID  QUANT   RATE    WAIT    BUSY   W/Q   B/Q  ERR FORMAT           NAME '


def row(name, node_id=57, errors=0, state='R', load='0.17', rate=48000, quantum=32):
    return (f'{state} {node_id:4} {quantum:6} {rate:6}    1us     2us '
            f'{load:>5}  0.03  {errors:3} {"S32LE 2 48000":>16} {name}')


class MonitorTests(unittest.TestCase):
    def test_driver_row_keeps_its_own_timing_and_excludes_followers(self):
        drivers, = monitor.frames([
            HEADER,
            row('studio-sink', state='T'),
            row(' + REAPER', node_id=110, errors=40, quantum=64),
            row(' = Bluetooth', node_id=112, errors=10),
            row('capture', node_id=92, state='t', load='+++', rate=44100, quantum=128),
            HEADER,
        ])
        self.assertEqual(drivers[(57, 'studio-sink')], {
            'running': True, 'quantum': 32, 'rate': 48000, 'load': 17.0, 'errors': 0,
        })
        self.assertEqual(drivers[(92, 'capture')]['rate'], 44100)
        self.assertIsNone(drivers[(92, 'capture')]['load'])
        self.assertEqual(len(drivers), 2)

    def test_alerts_log_only_new_errors_across_idle_removal_and_counter_reset(self):
        lines = [HEADER]
        for sample in [
            row('studio-sink', errors=8),
            row('studio-sink', errors=10),
            row('studio-sink', errors=10, state='S', rate=0, quantum=0),
            row('studio-sink', errors=0),
            row('studio-sink', errors=1),
            None,
            row('studio-sink', errors=6),
        ]:
            if sample is not None:
                lines.append(sample)
            lines.append(HEADER)
        events = []
        names = {(57, 'studio-sink'): '<b>Interface</b>'}
        samples = list(monitor.readings(monitor.frames(lines), lambda: names, events.append))
        self.assertEqual([sample['alert'] for sample in samples],
                         [False, True, False, False, True, False, False])
        self.assertEqual(samples[2]['graphs'], [])
        self.assertEqual(samples[0]['graphs'][0]['name'], '<b>Interface</b>')
        self.assertEqual([event['new_errors'] for event in events], [2, 1])
        self.assertEqual(events[0]['quantum'], 32)
        self.assertEqual(events[0]['rate'], 48000)
        self.assertTrue(events[0]['time'].endswith('+00:00'))

    def test_unavailable_metadata_is_retried_and_non_audio_rows_are_ignored(self):
        lines = [HEADER, row('audio'), row('video', node_id=90), HEADER,
                 row('audio'), row('video', node_id=90, errors=4), HEADER]
        lookup = Mock(side_effect=[subprocess.TimeoutExpired('pw-dump', 8), {(57, 'audio'): 'Output'}])
        events = []
        samples = list(monitor.readings(monitor.frames(lines), lookup, events.append))
        self.assertEqual(samples[0]['graphs'], [])
        self.assertEqual([graph['name'] for graph in samples[1]['graphs']], ['Output'])
        self.assertEqual(events, [])

    def test_monitor_process_writes_one_json_event_for_one_increase(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fake_top = root / 'pw-top'
            samples = '\n'.join([HEADER, row('audio'), HEADER, row('audio', errors=2), HEADER])
            fake_top.write_text('#!' + sys.executable + '\nprint(' + repr(samples) + ')\n')
            fake_top.chmod(0o700)
            fake_dump = root / 'pw-dump'
            nodes = [{'id': 57, 'type': 'PipeWire:Interface:Node', 'info': {'props': {
                'node.name': 'audio', 'node.description': 'Test interface', 'media.class': 'Audio/Sink',
            }}}]
            fake_dump.write_text('#!' + sys.executable + '\nprint(' + repr(json.dumps(nodes)) + ')\n')
            fake_dump.chmod(0o700)
            env = {'XDG_STATE_HOME': str(root), 'PATH': str(root) + ':/usr/bin:/bin'}
            with patch.dict('os.environ', env):
                run = subprocess.run([sys.executable, '-B', 'monitor.py'], check=True,
                                     capture_output=True, text=True, timeout=5)
            self.assertEqual([json.loads(line)['alert'] for line in run.stdout.splitlines()], [False, True])
            log = root / 'pipewire-control/xruns.jsonl'
            events = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertEqual([(event['driver'], event['new_errors']) for event in events],
                             [('Test interface', 2)])
