"""Read-only control Wi-Fi selection, shared by the agent and root helper.

No configuration file means the existing AX210 recovery policy. A robot opts
into native recovery with /etc/scanner/control-wifi-driver containing brcmfmac.
Missing/ambiguous hardware or invalid configuration never selects another role.
"""
import json
from pathlib import Path
import sys

CONFIG_FILE = Path('/etc/scanner/control-wifi-driver')
NET_ROOT = Path('/sys/class/net')
ALLOWED_DRIVERS = ('iwlwifi', 'brcmfmac')


def control_selection(driver=None):
    try:
        if driver is None:
            try:
                driver = CONFIG_FILE.read_text(encoding='utf-8').strip()
            except FileNotFoundError:
                driver = 'iwlwifi'
        if driver not in ALLOWED_DRIVERS:
            raise ValueError('invalid control driver; expected iwlwifi or brcmfmac')
        matches = []
        for device in sorted(NET_ROOT.iterdir()):
            try:
                if (device / 'type').read_text().strip() != '1':
                    continue
                if not (device / 'wireless').is_dir():
                    continue
                if (device / 'device/driver').resolve(strict=True).name == driver:
                    matches.append(device.name)
            except (OSError, RuntimeError):
                continue
        return {'driver': driver, 'interface': matches[0] if len(matches) == 1 else None,
                'candidates': matches,
                'error': '' if len(matches) == 1 else 'control interface missing or ambiguous'}
    except (OSError, ValueError, RuntimeError) as exc:
        return {'driver': driver, 'interface': None, 'candidates': [], 'error': str(exc)}


def get_control_iface():
    return control_selection()['interface']


if __name__ == '__main__':
    if len(sys.argv) > 2:
        raise SystemExit('Usage: scanner_control_wifi.py [iwlwifi|brcmfmac] (read-only)')
    result = control_selection(sys.argv[1] if len(sys.argv) == 2 else None)
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(0 if result['interface'] else 1)
