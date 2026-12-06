"""Stream live audio graph readings and log changes to PipeWire error counters."""

from datetime import datetime, timezone
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import signal
import subprocess
import sys

from control import run


# ////////////////////////////////////////////////////////////////////////////
# PipeWire graph readings
#
# A driver schedules one graph. Read rate, buffer, load and errors from that
# driver together. Follower rows have their own timing and error counters.
# ////////////////////////////////////////////////////////////////////////////

ROW = re.compile(
    r'^([A-Za-z!])\s+(\d+)\s+(\d+)\s+(\d+)\s+\S+\s+\S+\s+'
    r'(\S+)\s+\S+\s+(\d+) .{16} (.+)$'
)
RUNNING = {'R', 't', 'T'}


def frames(lines):
    drivers = {}
    started = False
    for line in lines:
        if line.split()[:4] == ['S', 'ID', 'QUANT', 'RATE']:
            if started:
                yield drivers
            started = True
            drivers = {}
            continue
        match = ROW.match(line)
        if not started or not match:
            continue
        state, node_id, quantum, rate, load, errors, name = match.groups()
        if name.lstrip().startswith(('+ ', '= ')):
            continue
        key = (int(node_id), name.strip())
        drivers[key] = {
            'running': state in RUNNING and int(quantum) > 0 and int(rate) > 0,
            'quantum': int(quantum),
            'rate': int(rate),
            'load': float(load) * 100 if re.fullmatch(r'\d+(\.\d+)?', load) else None,
            'errors': int(errors),
        }


def audio_node_names():
    names = {}
    for node in json.loads(run(['pw-dump'])):
        if node.get('type') != 'PipeWire:Interface:Node':
            continue
        props = (node.get('info') or {}).get('props', {})
        media_class = props.get('media.class', '')
        if media_class.startswith('Audio/') or media_class.endswith('/Audio'):
            label = props.get('node.description') or props.get('node.nick') or 'Audio graph'
            names[(node['id'], props.get('node.name'))] = label[:160]
    return names


# ////////////////////////////////////////////////////////////////////////////
# Error alerts and history
#
# Watch changes within a single pw-top connection. A new node or a smaller
# count establishes a baseline, so reconnects don't replay old errors.
# ////////////////////////////////////////////////////////////////////////////

def error_increases(previous, current):
    for key, driver in current.items():
        if key in previous and driver['errors'] > previous[key]['errors']:
            yield key, driver['errors'] - previous[key]['errors']


def open_error_log():
    state_home = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state')
    if not state_home.is_absolute():
        state_home = Path.home() / '.local/state'
    folder = state_home / 'pipewire-control'
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return RotatingFileHandler(folder / 'xruns.jsonl', maxBytes=256 * 1024,
                               backupCount=1, encoding='utf-8', delay=True)


def readings(all_frames, lookup, log_event):
    previous = {}
    running_keys = None
    names = {}
    for drivers in all_frames:
        keys = {key for key, driver in drivers.items() if driver['running']}
        if keys != running_keys:
            names = {key: name for key, name in names.items() if key in drivers}
            if keys:
                try:
                    names.update(lookup())
                except (OSError, ValueError, subprocess.SubprocessError):
                    pass
                else:
                    running_keys = keys
            else:
                running_keys = keys

        alert = False
        for key, increase in error_increases(previous, drivers):
            if key not in names:
                continue
            driver = drivers[key]
            alert = True
            log_event({
                'time': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                'driver': names[key],
                'node_id': key[0],
                'rate': driver['rate'] or previous[key]['rate'],
                'quantum': driver['quantum'] or previous[key]['quantum'],
                'new_errors': increase,
                'errors': driver['errors'],
            })
        yield {'graphs': [
            {**driver, 'name': names[key]}
            for key, driver in drivers.items() if key in keys and key in names
        ], 'alert': alert}
        previous = drivers


# ////////////////////////////////////////////////////////////////////////////
# Bar monitor process
#
# A single line-buffered pw-top connection supplies readings while the bar is
# present, including when the panel is closed. It exits with the widget.
# ////////////////////////////////////////////////////////////////////////////

def stop(_signum, _frame):
    raise SystemExit


def main():
    signal.signal(signal.SIGTERM, stop)
    log = None
    try:
        try:
            log = open_error_log()
        except OSError as error:
            print(f'PipeWire Control could not open the error log: {error}', file=sys.stderr)

        def log_event(event):
            if log is not None:
                record = logging.LogRecord('pipewire-control', logging.WARNING, '', 0,
                                           json.dumps(event), (), None)
                log.emit(record)

        with subprocess.Popen(['stdbuf', '-oL', 'pw-top', '-b'], stdout=subprocess.PIPE,
                              text=True, errors='replace',
                              env={**os.environ, 'LC_ALL': 'C'}) as top:
            try:
                for reading in readings(frames(top.stdout), audio_node_names, log_event):
                    print(json.dumps(reading), flush=True)
            finally:
                if top.poll() is None:
                    top.terminate()
    finally:
        if log is not None:
            log.close()


if __name__ == '__main__':
    try:
        main()
    except BrokenPipeError:
        sys.exit(0)
