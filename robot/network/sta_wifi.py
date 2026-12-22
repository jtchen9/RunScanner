"""RunNMS commands for the robot's dedicated AX210 payload interface."""
import json
import os
from pathlib import Path
import re
import subprocess

from ax210_radio import RadioLease
from tools.scanner_control_wifi import control_selection

STATE = Path(__file__).resolve().parents[2] / '.cache' / 'sta-ax210.json'
RECOVERY = STATE.with_name('ax210-scan-recovery.json')
MAC = re.compile(r'(?:[0-9a-f]{2}:){5}[0-9a-f]{2}', re.I)
UUID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', re.I)


def run(argv, timeout=5, pass_fds=()):
    result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                            pass_fds=pass_fds)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip()
                           or f'{argv[0]} exited with status {result.returncode}')
    return result.stdout.strip()


def ipv4_addresses(iface):
    rows = json.loads(run(['ip', '-j', '-4', 'addr', 'show', 'dev', iface]))
    return [addr['local'] for row in rows for addr in row.get('addr_info', [])
            if addr.get('scope') == 'global' and addr.get('family') == 'inet']


def link(iface):
    data = run(['iw', 'dev', iface, 'link'])
    bssid = re.search(r'^Connected to ([0-9a-f:]{17})', data, re.I | re.M)
    freq = re.search(r'^\s*freq:\s*(\d+)', data, re.M)
    if not bssid and data != 'Not connected.':
        raise RuntimeError('Could not verify Wi-Fi link state')
    return {'bssid': bssid[1].lower() if bssid else None,
            'freq_mhz': int(freq[1]) if freq else None,
            'ipv4': ipv4_addresses(iface)}


def desired_state():
    try:
        return json.loads(STATE.read_text())
    except FileNotFoundError:
        return {}


def save_state(state):
    temporary = STATE.with_suffix('.tmp')
    temporary.write_text(json.dumps(state) + '\n')
    os.replace(temporary, STATE)


def ax210_interface():
    control = control_selection()
    iface = control_selection('iwlwifi')['interface']
    if control['driver'] != 'brcmfmac' or not control['interface'] or not iface:
        raise RuntimeError('expected unambiguous native control and AX210 payload interfaces')
    if control['interface'] == iface:
        raise RuntimeError('refusing to change the control interface')
    return iface, control['interface']


def require_ax210_profile(profile, iface):
    if not isinstance(profile, str) or not UUID.fullmatch(profile):
        raise ValueError('profile_uuid must identify a dedicated AX210 profile')
    kind = run(['nmcli', '-g', 'connection.type', 'connection', 'show', 'uuid', profile])
    if kind != '802-11-wireless':
        raise ValueError('profile must be a Wi-Fi connection')
    bound = run(['nmcli', '-g', 'connection.interface-name',
                 'connection', 'show', 'uuid', profile])
    if bound != iface:
        raise ValueError(f'profile must be bound to the AX210 interface {iface}')


def execute(action, raw):
    result = {}
    try:
        args = json.loads(raw or '{}')
        associate = action == 'sta.ap.associate'
        keys = {'interface', '_experiment', 'bssid', 'profile_uuid'} if associate else {
            'interface', '_experiment'}
        if not isinstance(args, dict) or args.keys() - keys:
            raise ValueError('invalid STA command arguments')
        if args.get('interface', 'ax210') != 'ax210':
            raise ValueError('interface must be ax210')
        bssid = args.get('bssid')
        profile = args.get('profile_uuid')
        if associate:
            if not isinstance(bssid, str) or not MAC.fullmatch(bssid):
                raise ValueError('bssid must be a MAC address')
            if int(bssid[:2], 16) & 1 or bssid == '00:00:00:00:00:00':
                raise ValueError('bssid must be a nonzero unicast address')
            if not isinstance(profile, str) or not UUID.fullmatch(profile):
                raise ValueError('profile_uuid must identify a dedicated AX210 profile')
            bssid = bssid.lower()
        desired = {'mode': 'associated' if associate else 'unassociated', 'bssid': bssid}
        result['requested'] = desired
        iface, control_iface = ax210_interface()
        result['interface'] = iface
        with RadioLease('scan') as lease:
            if RECOVERY.exists():
                raise RuntimeError('pending scan recovery must complete before changing AX210')
            native = link(control_iface)
            if not native['bssid'] or not native['ipv4']:
                raise RuntimeError('native control Wi-Fi must be associated with IPv4')

            def nm(*args):
                return run(['/usr/bin/sudo', '-n', '/usr/bin/nmcli', '--wait', '15', *args],
                           timeout=18, pass_fds=lease.pass_fds)

            if associate:
                require_ax210_profile(profile, iface)
                active = run(['nmcli', '-g', 'GENERAL.CON-UUID', 'device', 'show', iface])
                current = link(iface)
                # Set the exact BSSID before enabling managed mode or activating.
                nm('connection', 'modify', 'uuid', profile, 'connection.autoconnect', 'no',
                   '802-11-wireless.bssid', bssid)
                unchanged = desired_state() == desired
                save_state(desired)
                nm('device', 'set', iface, 'autoconnect', 'no')
                if not unchanged or current['bssid'] != bssid or active.lower() != profile.lower():
                    if current['bssid']:
                        nm('device', 'disconnect', iface)
                    nm('device', 'set', iface, 'managed', 'yes', 'autoconnect', 'no')
                    nm('connection', 'up', 'uuid', profile, 'ifname', iface)
            else:
                save_state(desired)
                nm('device', 'set', iface, 'autoconnect', 'no')
                active = run(['nmcli', '-g', 'GENERAL.CON-UUID', 'device', 'show', iface])
                if UUID.fullmatch(active):
                    nm('device', 'disconnect', iface)
                nm('device', 'set', iface, 'managed', 'no')
                observed = link(iface)
                result['observed'] = observed
                state = run(['nmcli', '-g', 'GENERAL.STATE', 'device', 'show', iface])
                if state.split(maxsplit=1)[:1] != ['10'] or observed['bssid']:
                    raise RuntimeError('AX210 must be unmanaged and disconnected before IPv4 cleanup')
                if observed['ipv4']:
                    run(['/usr/bin/sudo', '-n', '/usr/sbin/ip', '-4', 'address', 'flush',
                         'dev', iface, 'scope', 'global'], pass_fds=lease.pass_fds)
            observed = link(iface)
            result['observed'] = observed
            result['ipv4_ready'] = bool(observed['ipv4'])
            if observed['bssid'] != bssid or (not associate and observed['ipv4']):
                raise RuntimeError('observed AX210 state differs from requested state')
        return 'ok', json.dumps(result)
    except (ValueError, TypeError, OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        result['error'] = str(exc)
        return 'error', json.dumps(result)
