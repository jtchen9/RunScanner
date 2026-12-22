#!/usr/bin/env python3
"""Read-only preflight, run as pi; opens native-bound HTTP connections only."""
from pathlib import Path
import socket
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import requests
from config import NMS_CACHE_FILE, FIXED_NMS_BASE
from shared.control_http import DeviceAdapter
from tools.scanner_control_wifi import control_selection


def main():
    selected = control_selection('brcmfmac')
    iface = selected['interface']
    if not iface:
        raise RuntimeError(selected['error'])
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, iface.encode() + b'\0')
    try:
        cached = NMS_CACHE_FILE.read_text().strip()
    except OSError:
        cached = ''
    bases = list(dict.fromkeys(b for b in (cached, FIXED_NMS_BASE) if b))
    errors = []
    with requests.Session() as session:
        session.trust_env = False
        for scheme in ('http://', 'https://'):
            session.mount(scheme, DeviceAdapter(iface))
        for base in bases:
            try:
                with session.get(base + '/health', timeout=(3, 3)) as response:
                    response.raise_for_status()
                with session.get(base + '/cmd/control-capabilities', timeout=(3, 3)) as response:
                    response.raise_for_status()
                    result = response.json()
                if result.get('protocol') != 'native-control-v1' or result.get('heartbeat_consumes_commands') is not False:
                    raise RuntimeError('NMS control heartbeat patch not active')
                print(f'Ready: native={iface}; device binding permitted; NMS={base}; heartbeat=native-control-v1')
                return
            except Exception as exc:
                errors.append(f'{base}: {exc}')
    raise RuntimeError('Native-only NMS preflight failed: ' + '; '.join(errors))


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(f'NOT READY: {exc}', file=sys.stderr)
        raise SystemExit(1)
