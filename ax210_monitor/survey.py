"""One bounded passive survey with native-control preflight and AX210 restoration."""
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import tempfile
import time
from urllib.parse import urlparse
import zipfile

from ax210_radio import RadioLease
from robot.network.sta_wifi import desired_state
from shared.control_http import request as control_request
from tools.scanner_control_wifi import control_selection
from .capture import Collector, enabled_frequencies, run, utc, save_json
from .results import analyze

BASE = Path(__file__).resolve().parents[1]
NET = Path('/sys/class/net')


def validate(cfg):
    cfg = dict(cfg)
    if not 1 <= cfg['dwell_seconds'] <= 10:
        raise ValueError('Use dwell_seconds between 1 and 10')
    if not 5 <= cfg['monitor_seconds'] <= 180:
        raise ValueError('Use a monitor_seconds budget between 5 and 180')
    if not 16 <= cfg['session_mb'] <= 256 or cfg['min_free_mb'] < 512:
        raise ValueError('Use 16..256 MiB capture limit and at least 512 MiB free reserve')
    plan = cfg['profiles']
    if not isinstance(plan, list) or not 1 <= len(plan) <= 64:
        raise ValueError('Provide 1..64 explicit receiver profiles')
    seen = set()
    for p in plan:
        required = {'primary_mhz', 'width_mhz', 'center_mhz'}
        if (not required <= p.keys() or p.keys() - required - {'controller_primary'}
                or any(type(p[k]) is not int for k in required)):
            raise ValueError('Each profile requires integer primary_mhz, width_mhz, center_mhz')
        f, w, c = p['primary_mhz'], p['width_mhz'], p['center_mhz']
        if w not in (20, 40, 80, 160) or f not in range(c - w // 2 + 10, c + w // 2, 20):
            raise ValueError('Invalid primary / width / center combination')
        if 'controller_primary' in p and (p['controller_primary'] is not True
                or not 5000 < f < 5925 or w != 20 or c != f):
            raise ValueError('Invalid controller-primary capture profile')
        key = (f, w, c)
        if key in seen:
            raise ValueError('Duplicate capture profile')
        seen.add(key)
    if cfg['monitor_seconds'] < len(plan) * cfg['dwell_seconds']:
        raise ValueError('Capture time budget is smaller than total dwell time')
    cfg['root'] = Path(cfg['root']).resolve()
    return cfg


def ipv4_addresses(collector, iface):
    rows = json.loads(collector.checked(['ip', '-j', '-4', 'addr', 'show', 'dev', iface]))
    return [a['local'] for r in rows for a in r.get('addr_info', [])
            if a.get('family') == 'inet' and a.get('scope') == 'global']


def nm_snapshot(collector):
    iface = collector.iface
    text = collector.checked(['nmcli', '-g', 'GENERAL.STATE', 'device', 'show', iface])
    match = re.match(r'\s*(\d+)', text)
    if not match:
        raise RuntimeError('Cannot determine NetworkManager state')
    managed = int(match[1]) != 10
    link = collector.checked(['iw', 'dev', iface, 'link'])
    connected = re.search(r'Connected to ([0-9a-f:]{17})', link, re.I)
    active = collector.checked(['nmcli', '-t', '-f', 'UUID,DEVICE', 'connection', 'show', '--active'])
    uuids = [line.split(':', 1)[0] for line in active.splitlines()
             if ':' in line and line.split(':', 1)[1] == iface]
    if len(uuids) > 1 or (connected and (not managed or len(uuids) != 1)):
        raise RuntimeError('AX210 active connection cannot be restored unambiguously')
    return {'nm_managed': managed, 'connection_uuid': uuids[0] if uuids else None,
            'connected': bool(connected), 'bssid': connected[1].lower() if connected else None,
            'up': bool(int((NET / iface / 'flags').read_text(), 16) & 1),
            'addresses': ipv4_addresses(collector, iface),
            'info': collector.checked(['iw', 'dev', iface, 'info'])}


def control_preflight(collector):
    names = [p.name for p in NET.iterdir() if (p / 'device/driver').resolve().name == 'brcmfmac']
    if len(names) != 1:
        raise RuntimeError('Expected exactly one native brcmfmac control interface')
    iface = names[0]
    link = collector.checked(['iw', 'dev', iface, 'link'])
    if not re.search(r'Connected to ', link):
        raise RuntimeError('Native control Wi-Fi is not associated; AX210 left unchanged')
    addresses = ipv4_addresses(collector, iface)
    if not addresses:
        raise RuntimeError('Native control Wi-Fi has no IPv4; AX210 left unchanged')
    url = urlparse((BASE / 'nms_base.txt').read_text().strip())
    if url.scheme not in ('http', 'https') or not url.hostname:
        raise RuntimeError('Cannot read the current NMS endpoint')
    # Current robots register to the NMS LAN IPv4 literal. Never guess a route
    # or substitute a cached endpoint when registration is still in progress.
    host = str(ipaddress.IPv4Address(url.hostname))
    port = url.port or (443 if url.scheme == 'https' else 80)
    if control_selection()['interface'] != iface:
        raise RuntimeError('NMS control client is not configured to use native Wi-Fi')
    health_url = f'{url.scheme}://{host}:{port}/health'
    try:
        with control_request('GET', health_url, timeout=(3, 3), allow_redirects=False) as response:
            if response.status_code != 200:
                raise RuntimeError(f'NMS health check returned HTTP {response.status_code}')
    except Exception as exc:
        raise RuntimeError(f'NMS health check failed over {iface}: {exc}') from exc
    return {'iface': iface, 'mac': (NET / iface / 'address').read_text().strip(),
            'addresses': addresses, 'nms_host': host, 'nms_port': port,
            'control_probe': 'native_bound_http_health', 'link': link}


class SurveyCollector(Collector):
    @property
    def recovery_path(self):
        # Shared by manual and periodic surveys, outside raw-capture retention.
        return BASE / '.cache' / 'ax210-scan-recovery.json'

    def save(self, report):
        if getattr(self, 'recovery_intent', None) is not None:
            self.recovery_intent['monitor_interface'] = report.get('monitor_interface')
            self.write_recovery()
        super().save(report)

    def write_recovery(self):
        self.recovery_path.parent.mkdir(parents=True, exist_ok=True)
        save_json(self.recovery_path, self.recovery_intent)
        self.recovery_path.chmod(0o600)
        fd = os.open(self.recovery_path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def recover_pending(self, report):
        if not self.recovery_path.exists():
            return False
        # Fail closed on malformed/stale intent; never replace it with a new
        # disconnected baseline. This is called under the exclusive radio lease.
        intent = json.loads(self.recovery_path.read_text(encoding='utf-8'))
        original = intent.get('original') if isinstance(intent, dict) else None
        if (not isinstance(original, dict) or intent.get('schema') != 1
                or intent.get('iface') != self.iface):
            raise RuntimeError('Pending AX210 restoration does not match this adapter')
        # PHY numbers can change between boots. Schema 1 already saved the
        # interface MAC in its iw snapshot, so older records can be verified too.
        info = original.get('info')
        saved_mac = re.search(r'^\s*addr[ \t]+((?:[0-9a-f]{2}:){5}[0-9a-f]{2})[ \t]*$',
                              info, re.I | re.M) if isinstance(info, str) else None
        live_mac = (NET / self.iface / 'address').read_text().strip().lower()
        if not saved_mac or saved_mac[1].lower() != live_mac:
            raise RuntimeError('Pending AX210 restoration does not match this adapter MAC')
        # restore_connection checks any leftover monitor against the live PHY.
        intent['phy'] = self.phy
        self.recovery_intent = intent
        report['connection_before'] = intent['original']
        report['monitor_interface'] = intent.get('monitor_interface')
        report['recovery_only'] = True
        self.restore_connection(report, intent['original'])
        report['status'] = 'recovery_complete' if report['restore_ok'] else 'restore_failed'
        return True

    def preserve_recovery_diagnostics(self, report):
        intent = self.recovery_intent
        if intent.get('diagnostics_saved'):
            return
        try:
            root = BASE / 'monitor_reports' / 'recovery'
            root.mkdir(parents=True, exist_ok=True)
            root.chmod(0o700)
            folder = Path(tempfile.mkdtemp(prefix='incident_', dir=root))
            # Read existing normal-level logs. Never request/show NM secrets or
            # turn on verbose supplicant key logging.
            journal = run(['journalctl', '--since', '5 minutes ago', '-n', '500',
                           '--no-pager', '-o', 'short-iso',
                           '-u', 'NetworkManager.service', '-u', 'wpa_supplicant.service',
                           '-u', 'scanner-poller.service'], timeout=5)
            kernel = run(['journalctl', '-k', '--since', '5 minutes ago', '-n', '200',
                          '--no-pager', '-o', 'short-iso'], timeout=5)
            save_json(folder / 'diagnostics.json', {'journal': journal, 'kernel': kernel})
            save_json(folder / 'restoration.json', report)
            intent['diagnostics_saved'] = str(folder)
            for old in sorted(root.glob('incident_*'), key=lambda p: p.stat().st_mtime,
                              reverse=True)[10:]:
                if old.is_dir():
                    shutil.rmtree(old)
        except Exception as exc:
            report['recovery_diagnostics_error'] = str(exc)

    def command(self, args, **kwargs):
        result = run(args, **kwargs)
        try:
            with self.events.open('a') as output:
                output.write(json.dumps({'time_utc': utc(), **result}) + '\n')
        except OSError as exc:
            # A failed diagnostic write must never prevent radio restoration.
            if not hasattr(self, 'log_errors'):
                self.log_errors = []
            self.log_errors.append(str(exc))
        return result

    def disconnect_and_capture(self, report):
        original = report['connection_before']
        touched = False
        try:
            # Persist restoration information before the first mutating command.
            report['phase'] = 'disconnecting_ax210'
            if self.recovery_path.exists():
                raise RuntimeError('Pending AX210 restoration must complete before capture')
            self.recovery_intent = {'schema': 1, 'iface': self.iface, 'phy': self.phy,
                                    'original': original, 'started_utc': utc(), 'attempts': 0}
            self.save(report)
            touched = True
            if original['nm_managed']:
                self.checked(['nmcli', 'device', 'set', self.iface, 'managed', 'no'])
            # The existing capture engine requires a disconnected managed netdev.
            for _ in range(15):
                if 'Not connected.' in self.checked(['iw', 'dev', self.iface, 'link']):
                    break
                time.sleep(.2)
            else:
                raise RuntimeError('AX210 did not disconnect in time')
            report['phase'] = 'capturing'
            self.save(report)
            super().monitor(report)
        finally:
            if touched:
                previous = {s: signal.signal(s, signal.SIG_IGN) for s in (signal.SIGINT, signal.SIGTERM)}
                try:
                    self.restore_connection(report, original)
                finally:
                    for sig, handler in previous.items():
                        signal.signal(sig, handler)

    def restore_connection(self, report, original):
        report['phase'] = 'restoring_ax210'
        report['restore_ok'] = False
        results = []
        # The engine normally removes its monitor in finally. Retry deletion if
        # it still exists; never remove another interface or reload a driver.
        mon = report.get('monitor_interface')
        if mon and (NET / mon).exists():
            if (not mon.startswith('axcap') or
                    (NET / mon / 'phy80211').resolve().name != self.phy):
                raise RuntimeError('Refusing to remove a monitor on another adapter')
            results.append(self.command(['iw', 'dev', mon, 'del']))
        results.append(self.command(['ip', 'link', 'set', 'dev', self.iface,
                                     'up' if original['up'] else 'down']))
        if original['nm_managed']:
            results.append(self.command(['nmcli', 'device', 'set', self.iface, 'managed', 'yes']))
        if original['connected']:
            results.append(self.command(['nmcli', '--wait', '20', 'connection', 'up',
                                         'uuid', original['connection_uuid'], 'ifname', self.iface], timeout=25))
        report['connection_restore_commands'] = results
        report['restore_ok'] = False
        try:
            after = nm_snapshot(self)
            report['connection_after'] = after
            report['restore_ok'] = (all(r['rc'] == 0 for r in results)
                                    and after['nm_managed'] == original['nm_managed']
                                    and after['up'] == original['up']
                                    and after['connected'] == original['connected']
                                    and re.search(r'^\s*type managed\s*$', after['info'], re.M) is not None
                                    and (not mon or not (NET / mon).exists())
                                    and (not original['connected'] or
                                         (after['connection_uuid'] == original['connection_uuid'] and bool(after['addresses']))))
        except Exception as exc:
            report['restore_error'] = str(exc)
        intent = getattr(self, 'recovery_intent', None)
        if intent is not None:
            intent['attempts'] += 1
            report['recovery_attempt'] = intent['attempts']
            if report['restore_ok']:
                self.recovery_path.unlink(missing_ok=True)
                self.recovery_intent = None
            else:
                self.preserve_recovery_diagnostics(report)
            print(f"AX210_RECOVERY attempt={intent['attempts']} restored={report['restore_ok']}", flush=True)
        self.save(report)


def archive(folder):
    path = Path(str(folder) + '.zip')
    with zipfile.ZipFile(path, 'x', zipfile.ZIP_DEFLATED) as output:
        for file in sorted(folder.iterdir()):
            if file.is_file():
                output.write(file, file.name)
    if os.environ.get('SUDO_UID') and os.geteuid() == 0:
        os.chown(path, int(os.environ['SUDO_UID']), int(os.environ['SUDO_GID']))
    return path


def run_survey(cfg, *, details=False, make_archive=True):
    cfg = validate(cfg)
    if os.geteuid() != 0:
        raise RuntimeError('Run this manual monitor survey with sudo')
    for tool in ('ip', 'iw', 'nmcli', 'tcpdump'):
        if not shutil.which(tool):
            raise RuntimeError(f'Required tool missing: {tool}')
    cfg['root'].mkdir(parents=True, exist_ok=True)
    report = None
    with RadioLease('scan') as lease:
        collector = SurveyCollector({**cfg, 'pass_fds': lease.pass_fds})
        collector.session = Path(tempfile.mkdtemp(prefix='monitor_' + socket.gethostname() + '_', dir=cfg['root']))
        collector.events = collector.session / 'commands.jsonl'
        report = {'schema': 'ax210-monitor-survey-1', 'hostname': socket.gethostname(),
                  'iface': collector.iface, 'phy': collector.phy, 'started_utc': utc(),
                  'status': 'preflight', 'phase': 'preflight', 'captures': [],
                  'requested_profiles': cfg['profiles'], 'plan': [], 'skipped_profiles': [],
                  'attempted_profiles': 0, 'restore_ok': None,
                  'normalization_applied': False, 'config': {k: str(v) if isinstance(v, Path) else v for k, v in cfg.items()}}
        start_epoch, start_mono = time.time(), time.monotonic()
        try:
            if collector.recover_pending(report):
                # One bounded activation per survey slot. No capture during a
                # recovery-only slot, even when this attempt succeeds.
                collector.save(report)
                if details:
                    return {'report': report, 'session': str(collector.session),
                            'measurements': {'schema': 'ax210-monitor-survey-1',
                                             'normalization_applied': False,
                                             'entries': [], 'counts': {}, 'errors': []}}
                return False
            if shutil.disk_usage(cfg['root']).free < cfg['min_free_mb'] * 1024**2:
                raise RuntimeError('Insufficient free disk space')
            report['control_before'] = control_preflight(collector)
            report['ax210_mac'] = (NET / collector.iface / 'address').read_text().strip()
            try:
                report['robot_name'] = (BASE / 'scanner_name.txt').read_text().strip()
            except OSError:
                report['robot_name'] = None
            report['connection_before'] = nm_snapshot(collector)
            sta_mode = desired_state().get('mode')
            if sta_mode == 'associated':
                raise RuntimeError('AX210 reserved for scripted association; disassociate before scanning')
            if sta_mode == 'unassociated':
                before = report['connection_before']
                if before['nm_managed'] or before['connected'] or before['addresses']:
                    raise RuntimeError('AX210 must be unmanaged and unassociated for RSSI capture')
            elif cfg.get('require_connection') and (not report['connection_before']['connected']
                    or not report['connection_before']['addresses']):
                raise RuntimeError('AX210 must be associated with IPv4 before periodic capture')
            collector.ensure_dedicated()
            phy = collector.checked(['iw', 'phy', collector.phy, 'info'])
            (collector.session / 'phy_before.txt').write_text(phy)
            (collector.session / 'reg_before.txt').write_text(collector.checked(['iw', 'reg', 'get']))
            enabled = enabled_frequencies(phy)
            for p in cfg['profiles']:
                c, w = p['center_mhz'], p['width_mhz']
                if all(f in enabled for f in range(c - w // 2 + 10, c + w // 2, 20)):
                    report['plan'].append(p)
                else:
                    report['skipped_profiles'].append({**p, 'reason': 'disabled_or_unreported_subchannel'})
            if not report['plan']:
                raise RuntimeError('No requested profiles are permitted by the driver')
            print(f"Native control: {report['control_before']['iface']}; AX210: {collector.iface}", flush=True)
            collector.disconnect_and_capture(report)
            report['control_after'] = control_preflight(collector)
            complete = (not report['skipped_profiles'] and not report.get('stop_reason')
                        and len(report['captures']) == len(report['plan'])
                        and all(c.get('tuning_verified') and c.get('capture_rc') == 0
                                and not c.get('stop_reason') for c in report['captures']))
            report['status'] = 'completed' if complete else 'partial'
        except BaseException as exc:
            report['status'] = 'interrupted' if isinstance(exc, KeyboardInterrupt) else 'failed'
            report['error'] = f'{type(exc).__name__}: {exc}'
        finally:
            report['elapsed_seconds'] = time.monotonic() - start_mono
            report['wall_clock_delta_error_seconds'] = (time.time() - start_epoch) - report['elapsed_seconds']
            report['completed_utc'] = utc()
            report['log_errors'] = getattr(collector, 'log_errors', [])
            report['phase'] = 'capture_finished'
            if report['restore_ok'] is False:
                report['status'] = 'restore_failed'
            collector.save(report)
    # Decode and compress only after AX210 has been restored and its lease released.
    measurements = {'schema': 'ax210-monitor-survey-1', 'normalization_applied': False,
                    'entries': [], 'counts': {}, 'errors': []}
    try:
        measurements = analyze(collector.session, report)
        report['analysis_counts'] = measurements['counts']
        report['analysis_errors'] = measurements['errors']
        if measurements['errors'] and report['status'] == 'completed':
            report['status'] = 'partial'
        if not measurements['counts'].get('accepted_frames') and report['status'] == 'completed':
            report['status'] = 'no_usable_frames'
    except Exception as exc:
        report['analysis_error'] = str(exc)
        if report['status'] == 'completed':
            report['status'] = 'analysis_failed'
    collector.save(report)
    output = archive(collector.session) if make_archive else None
    print(f"Status: {report['status']}; AX210 restored: {report['restore_ok']}", flush=True)
    if output:
        print(f'Results archive: {output}', flush=True)
    if details:
        return {'report': report, 'measurements': measurements, 'session': str(collector.session)}
    return report['status'] == 'completed' and report['restore_ok'] is True
