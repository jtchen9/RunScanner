"""Opt-in minute surveys. Durable reports; no HTTP or network configuration here."""
import copy
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import time
import uuid

from shared.timing import MINUTE_SEC, next_survey
from ax210_radio import RadioBusy, _open_lock
from ax210_monitor.capture import save_json
from ax210_monitor.survey import run_survey

ROOT = Path(__file__).resolve().parents[2]
MODE_FILE = Path('/etc/scanner/scan-mode')
CHANNEL_FILE = Path('/run/scanner-agent/scan-channels.json')
PENDING = ROOT / 'monitor_reports/pending'
CAPTURES = ROOT / 'monitor_reports/captures'
LATEST = ROOT / 'monitor_reports/latest.json'
CONFIG = {
    'iface': '', 'root': CAPTURES,
    'profiles': [
        {'primary_mhz': 2412, 'width_mhz': 20, 'center_mhz': 2412},
        {'primary_mhz': 5200, 'width_mhz': 80, 'center_mhz': 5210},
        {'primary_mhz': 6115, 'width_mhz': 160, 'center_mhz': 6185},
    ],
    'dwell_seconds': 3, 'monitor_seconds': 20, 'session_mb': 32, 'min_free_mb': 512,
    'require_connection': True,
}
SCHEMA = 'ax210-minute-report-1'


def update_channels(ttls):
    """Agent and poller share the same monotonic clock and volatile runtime directory."""
    now = time.monotonic()
    expires = {freq: now + ttl for freq, ttl in ttls.items()
               if type(ttl) is int and 0 < ttl <= 30}
    temporary = CHANNEL_FILE.with_suffix('.tmp')
    temporary.write_text(json.dumps(expires), encoding='ascii')
    temporary.replace(CHANNEL_FILE)


def scan_config():
    config = copy.deepcopy(CONFIG)
    try:
        expires = json.loads(CHANNEL_FILE.read_text(encoding='ascii'))
        now = time.monotonic()
        live = sorted({int(freq) for freq, until in expires.items()
                       if type(until) in (int, float) and 0 < until - now <= 30})
    except (OSError, ValueError, AttributeError):
        return config
    bands = ([f for f in live if f in range(2412, 2473, 5) or f == 2484],
             [f for f in live if f in range(5005, 5925, 5)],
             [f for f in live if f in range(5955, 7116, 20)])
    profiles = []
    for default, frequencies in zip(config['profiles'], bands):
        if not frequencies:
            profiles.append(default)
        for f in frequencies:
            profile = dict(primary_mhz=f, width_mhz=20, center_mhz=f)
            if 5000 < f < 5925:
                profile['controller_primary'] = True
            profiles.append(profile)
    if len(profiles) > 12:
        return config
    config['profiles'] = profiles
    config['monitor_seconds'] = max(config['monitor_seconds'], 5 + len(profiles) * config['dwell_seconds'])
    return config


def enabled():
    try:
        return MODE_FILE.read_text().strip() == 'monitor'
    except FileNotFoundError:
        return False


def directories():
    owner = ROOT.stat()
    for path in (PENDING.parent, PENDING, CAPTURES):
        path.mkdir(parents=True, exist_ok=True)
        if os.geteuid() == 0:
            os.chown(path, owner.st_uid, owner.st_gid)
        path.chmod(0o755)


def publish(report):
    path = PENDING / (report['report_id'] + '.json')
    save_json(path, report)
    path.chmod(0o644)
    save_json(LATEST, report)
    LATEST.chmod(0o644)
    # Persist the directory entry before the next scan can begin.
    fd = os.open(PENDING, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def collect(scheduled_epoch=None, config=None, *, inline=False, slot=None, purpose="measurement"):
    config = CONFIG if config is None else config
    directories()
    if len(list(PENDING.glob('*.json'))) >= 2000:
        raise RuntimeError('Monitor report queue full; capture paused, unsent reports retained')
    started = time.time()
    report = {'schema': SCHEMA, 'report_id': uuid.uuid4().hex,
              'scheduled_epoch': scheduled_epoch or started, 'started_epoch': started,
              'capture_interval_sec': MINUTE_SEC, 'status': 'failed', 'restore_ok': None,
              'requested_profiles': copy.deepcopy(config['profiles']),
              'measurements': {'schema': 'ax210-monitor-survey-1', 'normalization_applied': False,
                               'entries': [], 'counts': {}, 'errors': []}}
    if not inline:
        # Survey cadence is not a counter integration window.
        report['trigger'] = 'periodic' if slot else 'once'
        if not slot:
            report['purpose'] = purpose
        if slot:
            report['survey_timing'] = slot
    session = None
    interrupted = False
    try:
        result = run_survey(config, details=True, make_archive=False)
        manifest = result['report']
        session = result['session']
        report.update(status=manifest['status'], restore_ok=manifest['restore_ok'],
                      iface=manifest.get('iface', ''), ax210_mac=manifest.get('ax210_mac'),
                      measurements=result['measurements'],
                      capture_manifest=manifest)
    except RadioBusy:
        report.update(status='skipped_busy', detail='AX210 occupied by traffic or another scan')
    except KeyboardInterrupt:
        interrupted = True
        report.update(status='interrupted', detail='Survey cancelled')
    except Exception as exc:
        report['detail'] = f'{type(exc).__name__}: {exc}'
    report['completed_epoch'] = time.time()
    report['time'] = dt.datetime.fromtimestamp(started).strftime('%Y-%m-%d-%H:%M:%S')
    if inline:
        # No pending file: the independent uploader must never race the pose decision.
        report['capture_interval_sec'] = 0
        report['trigger'] = 'move2scan'
        report['generated_epoch'] = time.time()
        print('M2S:' + json.dumps(report, separators=(',', ':'), allow_nan=False), flush=True)
    else:
        report['generated_epoch'] = time.time()
        publish(report)
    # Keep the latest three capture directories for pilot diagnostics. Raw
    # per-chain summary statistics stay in every queued/uploaded report.
    folders = sorted(CAPTURES.glob('monitor_*'), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in folders[3:]:
        if old.is_dir():
            shutil.rmtree(old)
    print(json.dumps({'report_id': report['report_id'], 'status': report['status'],
                      'restore_ok': report['restore_ok'],
                      'entries': len(report['measurements']['entries'])}), flush=True)
    if (interrupted or report['status'] == 'interrupted'
            or report.get('capture_manifest', {}).get('error', '').startswith('KeyboardInterrupt:')):
        raise KeyboardInterrupt()
    return report


def main(mode, *, inline=False, purpose="measurement"):
    if purpose not in ("measurement", "warmup") or (purpose == "warmup" and (mode != "once" or inline)):
        raise ValueError("Warm-up requires a standalone one-shot scan")
    if mode not in ('once', 'loop'):
        raise ValueError('Use once or loop')
    if os.geteuid() != 0:
        raise RuntimeError('Monitor capture requires the installed root runner')
    # Shared singleton with the legacy poller; never produce duplicate surveys.
    fd = _open_lock(ROOT / '.cache/scanner-poller.lock')
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('SCAN_DEFERRED: scanner-poller already running', flush=True)
            return 75
        if mode == 'once':
            report = collect(time.time(), scan_config(), inline=inline, purpose=purpose)
            return 0 if report['status'] == 'completed' else 75 if report['status'] == 'skipped_busy' else 1
        previous = None
        while True:
            slot = next_survey(previous)
            previous = slot['scheduled_epoch']
            report = collect(previous, scan_config(), slot=slot)
            if report['restore_ok'] is False:
                print('AX210_RECOVERY pending; next slot retries restoration without capture', flush=True)
    finally:
        os.close(fd)


def interrupt(signum, frame):
    raise KeyboardInterrupt()
