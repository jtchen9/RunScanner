#!/usr/bin/env python3
"""Monitor collector, derived from the tested TestAX210 capture engine.

No third-party Python dependencies. Legacy scanner/report publication and standalone entry points removed.
No packet-field assumptions or transmit-power estimates are made here.
"""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import struct
import subprocess as sp
import sys
import tempfile
import time

NET = Path('/sys/class/net')

def utc():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def save_json(path, value):
    tmp = path.with_suffix(path.suffix + '.tmp')
    with tmp.open('w') as output:
        output.write(json.dumps(value, indent=2) + '\n')
        output.flush()
        os.fsync(output.fileno())
    tmp.replace(path)


def stop_process(p):
    if p.poll() is None:
        try:
            os.killpg(p.pid, signal.SIGINT)
        except ProcessLookupError:
            pass
        try:
            p.wait(timeout=3)
        except sp.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            p.wait()


def run(args, timeout=15, stdin=None, stdout=None):
    """Bound subprocesses, including on cancellation; never invoke a shell."""
    try:
        p = sp.Popen(args, stdin=stdin, stdout=stdout or sp.PIPE,
                     stderr=sp.PIPE, start_new_session=True, env={**os.environ, 'LC_ALL': 'C'})
    except OSError as exc:
        return {'command': args, 'rc': 127, 'stdout': '', 'stderr': str(exc)}
    try:
        out, err = p.communicate(timeout=timeout)
        return {'command': args, 'rc': p.returncode,
                'stdout': (out or b'').decode(errors='replace'),
                'stderr': (err or b'').decode(errors='replace')}
    except sp.TimeoutExpired:
        stop_process(p)
        out, err = p.communicate()
        return {'command': args, 'rc': 124,
                'stdout': (out or b'').decode(errors='replace'),
                'stderr': (err or b'').decode(errors='replace') + '\nTIMEOUT'}
    finally:
        stop_process(p)


def choose_iface(explicit):
    names = []
    for p in NET.iterdir():
        if p.name == 'lo':
            continue
        if (p / 'device/driver').resolve().name == 'iwlwifi':
            info = run(['iw', 'dev', p.name, 'info'])
            if re.search(r'^\s*type managed\s*$', info['stdout'], re.M):
                names.append(p.name)
    if explicit:
        if explicit not in names:
            raise RuntimeError('IFACE must be a managed iwlwifi interface')
        return explicit
    if len(names) != 1:
        raise RuntimeError(f'Expected one dedicated Intel interface; found {names}. Set IFACE explicitly.')
    return names[0]


def enabled_frequencies(phy):
    return {int(m[0]) for m in re.findall(r'^\s*\*\s+(\d+)(?:\.0+)?\s+MHz\s+\[\d+\]([^\n]*)', phy, re.M)
            if 'disabled' not in m[1]}


def parse_tuning(text):
    match = re.search(r'channel\s+\d+\s+\((\d+)(?:\.0+)?\s+MHz\),\s*width:\s+(\d+)\s+MHz', text)
    center = re.search(r'center1:\s*(\d+)(?:\.0+)?\s+MHz', text)
    return (int(match[1]), int(match[2]), int(center[1])) if match and center else None


def radiotap_header_ok(packet):
    """Structural header check only; individual PHY fields still need decoding."""
    if len(packet) < 8 or packet[0] != 0 or packet[1] != 0:
        return False
    length = int.from_bytes(packet[2:4], 'little')
    if not 8 <= length <= len(packet):
        return False
    offset = 4
    while offset + 4 <= length:
        word = int.from_bytes(packet[offset:offset + 4], 'little')
        offset += 4
        if not word & (1 << 31):
            return True
    return False


def pcap_info(path):
    """Count saved records without interpreting optional Radiotap fields."""
    result = {'file': path.name, 'bytes': path.stat().st_size, 'packets': 0,
              'truncated_packets': 0, 'incomplete_tail': False,
              'radiotap_headers': 0, 'invalid_radiotap_records': 0}
    digest = hashlib.sha256()
    with path.open('rb') as src:
        for block in iter(lambda: src.read(1024 * 1024), b''):
            digest.update(block)
        src.seek(0)
        header = src.read(24)
        magic = {b'\xd4\xc3\xb2\xa1': '<', b'\xa1\xb2\xc3\xd4': '>',
                 b'\x4d\x3c\xb2\xa1': '<', b'\xa1\xb2\x3c\x4d': '>'}
        if len(header) != 24 or header[:4] not in magic:
            result['error'] = 'missing_or_unrecognized_pcap_header'
        else:
            endian = magic[header[:4]]
            result['linktype'] = struct.unpack(endian + 'I', header[20:24])[0] & 0xffff
            while True:
                h = src.read(16)
                if not h:
                    break
                if len(h) != 16:
                    result['incomplete_tail'] = True
                    break
                sec, subsec, captured, original = struct.unpack(endian + 'IIII', h)
                if captured > result['bytes'] - src.tell():
                    result['incomplete_tail'] = True
                    break
                # Radiotap's own length is 16-bit; do not allocate a huge record.
                packet = src.read(min(captured, 65535))
                src.seek(captured - len(packet), 1)
                result['packets'] += 1
                result['truncated_packets'] += captured < original
                if result['linktype'] == 127 and radiotap_header_ok(packet):
                    result['radiotap_headers'] += 1
                else:
                    result['invalid_radiotap_records'] += 1
    result['sha256'] = digest.hexdigest()
    return result


def parse_tcpdump_stats(text):
    stats = {}
    for key, label in [('captured', 'packets captured'), ('received_by_filter', 'packets received by filter'),
                       ('dropped_by_kernel', 'packets dropped by kernel'), ('dropped_by_interface', 'packets dropped by interface')]:
        match = re.search(r'(?m)^\s*(\d+) ' + label + r'\s*$', text)
        stats[key] = int(match[1]) if match else None
    return stats


class Collector:
    def __init__(self, cfg):
        self.cfg = cfg
        self.iface = choose_iface(cfg['iface'])
        self.phy = (NET / self.iface / 'phy80211').resolve().name
        self.session = None
        self.events = None

    def command(self, args, **kw):
        r = run(args, **kw)
        with self.events.open('a') as out:
            out.write(json.dumps({'time_utc': utc(), **r}) + '\n')
        return r

    def checked(self, args):
        r = self.command(args)
        if r['rc']:
            raise RuntimeError(f"Command failed: {args}: {r['stderr']}")
        return r['stdout']

    def space_ok(self):
        return shutil.disk_usage(self.cfg['root']).free >= self.cfg['min_free_mb'] * 1024**2

    def ensure_dedicated(self):
        devs = self.checked(['iw', 'dev'])
        block = next((b for b in re.split(r'(?=phy#\d+)', devs)
                      if b.startswith('phy#' + self.phy.removeprefix('phy') + '\n')), '')
        if not block:
            raise RuntimeError('Cannot verify interfaces sharing the selected PHY')
        others = set(re.findall(r'Interface (\S+)', block)) - {self.iface}
        if others:
            raise RuntimeError(f'Other interfaces share {self.phy}: {sorted(others)}')

    def monitor(self, report):
        if not report['plan']:
            raise RuntimeError('No capture channels parsed; inspect phy_before.txt and iw_scan.txt. Capture was not started.')
        radio = self.iface
        iface = radio
        info = self.checked(['iw', 'dev', iface, 'info'])
        if not re.search(r'^\s*type managed\s*$', info, re.M):
            raise RuntimeError('Selected interface must start in managed mode')
        link = self.checked(['iw', 'dev', iface, 'link'])
        if 'Not connected.' not in link:
            raise RuntimeError('Monitor capture requires a disconnected dedicated Intel adapter')
        # Shared-phy operation may retune or disrupt another interface.
        self.ensure_dedicated()
        up = bool(int((NET / iface / 'flags').read_text(), 16) & 1)
        nm = self.command(['nmcli', '-g', 'GENERAL.STATE', 'device', 'show', iface])
        nm_restore = nm['rc'] == 0 and not nm['stdout'].strip().startswith('10 ')
        # Record intent before touching the interface, for recovery after power loss.
        report['original_interface'] = {'type': 'managed', 'up': up, 'nm_managed': nm_restore}
        mon = f'axcap{os.getpid():x}'
        if (NET / mon).exists():
            raise RuntimeError(f'Monitor interface name already exists: {mon}')
        report['monitor_interface'] = mon
        created = False
        self.save(report)
        try:
            if nm_restore:
                self.checked(['nmcli', 'device', 'set', iface, 'managed', 'no'])
            # Use a new netdev, with no inherited IPv4 address or old multicast sockets.
            self.checked(['iw', 'phy', self.phy, 'interface', 'add', mon, 'type', 'monitor'])
            created = True
            iface = mon
            # Ask for control/other-BSS and erroneous frames. Log fallbacks explicitly.
            report['monitor_flags'] = None
            for flags in (['control', 'otherbss', 'fcsfail', 'plcpfail'], ['control', 'otherbss'], []):
                r = self.command(['iw', 'dev', iface, 'set', 'monitor', *flags])
                if r['rc'] == 0:
                    report['monitor_flags'] = flags
                    break
            self.checked(['ip', 'link', 'set', 'dev', iface, 'up'])
            # Bring the monitor up first to avoid stopping the radio between roles.
            self.checked(['ip', 'link', 'set', 'dev', radio, 'down'])
            for name, args in [('reg_monitor', ['iw', 'reg', 'get']),
                               ('phy_monitor', ['iw', 'phy', self.phy, 'info']),
                               ('ip_monitor', ['ip', '-details', 'addr', 'show', 'dev', iface])]:
                r = self.command(args)
                (self.session / (name + '.txt')).write_text(r['stdout'] + r['stderr'])
            self.command(['tcpdump', '-i', iface, '-L'])
            deadline = time.monotonic() + self.cfg['monitor_seconds']
            for i, setting in enumerate(report['plan']):
                if time.monotonic() >= deadline or not self.space_ok():
                    report['stop_reason'] = 'time_budget_or_free_space'
                    break
                if sum(p.stat().st_size for p in self.session.glob('*.pcap*')) >= self.cfg['session_mb'] * 1024**2:
                    report['stop_reason'] = 'session_size_limit'
                    break
                report['attempted_profiles'] += 1
                f, width, center = (setting[k] for k in ('primary_mhz', 'width_mhz', 'center_mhz'))
                print(f"Profile {i + 1}/{len(report['plan'])}: primary={f} MHz width={width} MHz center={center} MHz", flush=True)
                args = ['iw', 'dev', iface, 'set', 'freq', str(f)]
                args += ['HT20'] if width == 20 else [str(width), str(center)]
                r = self.command(args)
                item = {**setting, 'tune_rc': r['rc'], 'start_utc': utc()}
                report['captures'].append(item)
                if r['rc']:
                    self.save(report)
                    continue
                item['interface_before'] = self.command(['iw', 'dev', iface, 'info'])['stdout']
                actual = parse_tuning(item['interface_before'])
                item['tuning_verified'] = actual == (f, width, center)
                if not item['tuning_verified']:
                    item['error'] = 'Observed tuning differs from requested profile; capture skipped'
                    self.save(report)
                    continue
                stem = f'{i:03d}_{f}MHz_{width}MHz'
                filename = self.session / (stem + '.pcap')
                cmd = ['tcpdump', '-i', iface, '-y', 'IEEE802_11_RADIO', '-s', '262144',
                       '-Q', 'in', '--immediate-mode', '-B', '4096', '-U', '-n',
                       '-Z', 'root', '-C', '8', '-w', str(filename),
                       'type mgt and (subtype beacon or subtype probe-resp)']
                item['command'] = cmd
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    item['stop_reason'] = 'time_budget'
                    self.save(report)
                    break
                if remaining < self.cfg['dwell_seconds']:
                    item['stop_reason'] = 'time_budget'
                until = min(deadline, time.monotonic() + self.cfg['dwell_seconds'])
                item['capture_start_epoch'] = time.time()
                with (self.session / (stem + '.tcpdump.log')).open('wb') as log:
                    p = sp.Popen(cmd, stdout=log, stderr=log, start_new_session=True,
                                 pass_fds=self.cfg.get('pass_fds', ()),
                                 env={**os.environ, 'LC_ALL': 'C'})
                    try:
                        while p.poll() is None and time.monotonic() < until:
                            size = sum(x.stat().st_size for x in self.session.glob('*.pcap*'))
                            if not self.space_ok() or size >= self.cfg['session_mb'] * 1024**2:
                                item['stop_reason'] = 'storage_limit'
                                break
                            time.sleep(0.2)
                    finally:
                        stop_process(p)
                    item['capture_rc'] = p.returncode
                item['end_utc'] = utc()
                item['capture_end_epoch'] = time.time()
                item['interface_after'] = self.command(['iw', 'dev', iface, 'info'])['stdout']
                item['tuning_verified'] = item['tuning_verified'] and parse_tuning(item['interface_after']) == (f, width, center)
                item['tcpdump_statistics'] = parse_tcpdump_stats((self.session / (stem + '.tcpdump.log')).read_text(errors='replace'))
                item['files'] = [pcap_info(x) for x in sorted(self.session.glob(stem + '.pcap*'))]
                self.save(report)
        finally:
            # Ignore repeated stop signals while restoring the dedicated adapter.
            old = {s: signal.signal(s, signal.SIG_IGN) for s in (signal.SIGINT, signal.SIGTERM)}
            try:
                restore = []
                if up:
                    restore.append(self.command(['ip', 'link', 'set', 'dev', radio, 'up']))
                if created:
                    restore.append(self.command(['iw', 'dev', mon, 'del']))
                if nm_restore:
                    restore.append(self.command(['nmcli', 'device', 'set', radio, 'managed', 'yes']))
                report['restore_ok'] = all(r['rc'] == 0 for r in restore)
                report['restored_interface'] = self.command(['iw', 'dev', radio, 'info'])
                report['restore_ok'] = bool(report['restore_ok'] and
                    report['restored_interface']['rc'] == 0 and
                    re.search(r'^\s*type managed\s*$', report['restored_interface']['stdout'], re.M))
                self.save(report)
            finally:
                for s, handler in old.items():
                    signal.signal(s, handler)

    def save(self, report):
        save_json(self.session / 'manifest.json', report)






if __name__ == "__main__":
    raise SystemExit("Run tools/scan_ax210_monitor.py instead.")
