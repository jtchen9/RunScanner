#!/usr/bin/env python3
"""Experimental IPv4 dual-Wi-Fi routing. Default action is read-only inspection.

No production module imports this file. No NetworkManager profile is changed.
"""
import argparse
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
BASE = ROOT.parents[1]
TABLE = 18100
PREFS = (1700, 1701, 1702)
NFT = 'ax210_control_test'
MARK = '0x80000/0xff0000'
STATE = Path('/run/ax210-control-test.json')
UNIT = 'ax210-control-test.service'


def run(args, *, check=True, data=None):
    p = subprocess.run(args, input=data, text=True, capture_output=True, timeout=15,
                       env={**os.environ, 'LC_ALL': 'C'})
    if check and p.returncode:
        raise RuntimeError(f'{args[0]} failed ({p.returncode}): {p.stderr.strip()}')
    return p


def jrun(args):
    command = list(args)
    if Path(command[0]).name == 'ip' and not any(
            flag in command for flag in ('-j', '-json')):
        command.insert(1, '-j')
    output = run(command).stdout
    try:
        return json.loads(output)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f'Expected JSON from {command!r}; received {output[:160]!r}') from exc


def device(driver):
    found = []
    for p in Path('/sys/class/net').iterdir():
        if ((p / 'device/driver').resolve().name == driver
                and (p / 'type').read_text().strip() == '1'):
            found.append(p.name)
    if len(found) != 1:
        raise RuntimeError(f'Expected one {driver} interface, found {found}')
    name = found[0]
    if not re.fullmatch(r'[a-zA-Z0-9_.:-]{1,15}', name):
        raise RuntimeError('Unexpected interface name')
    return name


def endpoint(text):
    u = urlsplit(text.strip())
    if u.scheme not in ('http', 'https') or u.username or u.password:
        raise ValueError('NMS URL must be http(s), without embedded credentials')
    host = str(ipaddress.IPv4Address(u.hostname))
    return host, u.port or (443 if u.scheme == 'https' else 80)


def parse_options(text):
    result = {}
    for line in text.splitlines():
        line = re.sub(r'^\s*DHCP4\.OPTION(?:\[\d+\])?:\s*', '', line)
        if '=' in line:
            key, value = line.split('=', 1)
            result[key.strip()] = value.strip()
    return result


def snapshot():
    native, payload = device('brcmfmac'), device('iwlwifi')
    host, port = endpoint((BASE / 'nms_base.txt').read_text())
    addr = jrun(['ip', '-j', '-4', 'addr', 'show', 'dev', native])
    ips = [a for d in addr for a in d.get('addr_info', [])
           if a.get('family') == 'inet' and a.get('scope') == 'global']
    if len(ips) > 1:
        raise RuntimeError('Multiple native IPv4 addresses; resolve before applying')
    ip = ips[0]['local'] if ips else None
    prefix = ips[0]['prefixlen'] if ips else None
    options = parse_options(run(['nmcli', '-m', 'multiline', '-f', 'DHCP4.OPTION',
                                 'device', 'show', native]).stdout)
    routers = options.get('routers', '').replace(',', ' ').split()
    gateway = str(ipaddress.IPv4Address(routers[0])) if routers else None
    network = str(ipaddress.IPv4Interface(f'{ip}/{prefix}').network) if ip else None
    if gateway and network and ipaddress.IPv4Address(gateway) not in ipaddress.IPv4Network(network):
        raise RuntimeError('DHCP router is not on the native subnet')
    dns = []
    for value in options.get('domain_name_servers', '').replace(',', ' ').split():
        dns.append(str(ipaddress.IPv4Address(value)))
    return dict(native=native, payload=payload, ip=ip, network=network,
                gateway=gateway, dns=dns, nms=host, port=port)


def firewall(s, exists=False):
    # A dedicated table coexists with UFW. accept here never overrides a later
    # UFW drop. Tailscale's own overlay traffic is not matched by these rules.
    n, a, h, p = s['native'], s['payload'], s['nms'], s['port']
    return (f'delete table inet {NFT}\n' if exists else '') + f'''table inet {NFT} {{
 chain output {{
  type filter hook output priority -5; policy accept;
  oifname "lo" accept
  ip daddr {h} tcp dport {p} oifname != "{n}" counter reject
  meta mark & 0xff0000 == 0x80000 oifname != "{n}" counter reject
  oifname "{n}" ip daddr {h} tcp dport {p} accept
  oifname "{n}" meta mark & 0xff0000 == 0x80000 accept
  oifname "{n}" udp sport 68 udp dport 67 accept
  oifname "{n}" udp sport 546 udp dport 547 accept
  oifname "{n}" meta l4proto ipv6-icmp accept
  oifname "{n}" ct direction reply tcp sport 22 accept
  oifname "{n}" meta l4proto {{ tcp, udp }} th dport 53 accept
  oifname "{n}" counter reject
 }}
}}
'''


def desired_rules(s):
    rules = [(1700, ['fwmark', MARK]),
             (1701, ['to', s['nms'] + '/32', 'ipproto', 'tcp', 'dport', str(s['port'])])]
    if s['ip']:
        rules.append((1702, ['from', s['ip'] + '/32']))
    return rules


def write_state(value):
    temp = STATE.with_suffix('.tmp')
    temp.write_text(json.dumps(value, indent=2) + '\n')
    os.chmod(temp, 0o600)
    temp.replace(STATE)


def owned():
    return json.loads(STATE.read_text()) if STATE.exists() else None


def assert_free():
    if owned():
        return
    for family in ('-4', '-6'):
        rules = jrun(['ip', family, '-j', 'rule', 'show'])
        if any(int(r.get('priority', -1)) in PREFS for r in rules):
            raise RuntimeError('Reserved rule priority is already in use; nothing changed')
        # ip returns an error if this table does not exist yet.
        r = run(['ip', family, '-j', 'route', 'show', 'table', str(TABLE)], check=False)
        if r.returncode == 0 and json.loads(r.stdout or '[]'):
            raise RuntimeError('Reserved routing table is already in use; nothing changed')
    if run(['nft', 'list', 'table', 'inet', NFT], check=False).returncode == 0:
        raise RuntimeError('Firewall table exists without our state; inspect before continuing')


def remove_rules():
    for family in ('-4', '-6'):
        for pref in PREFS:
            for _ in range(8):
                p = run(['ip', family, 'rule', 'del', 'priority', str(pref),
                         'lookup', str(TABLE)], check=False)
                if p.returncode:
                    break


def apply(s):
    if s['ip'] and not s['gateway']:
        raise RuntimeError('Native DHCP gateway was not discovered; no policy changes made')
    for cmd in ('ip', 'nmcli', 'nft'):
        if not shutil.which(cmd):
            raise RuntimeError(f'Required command missing: {cmd}')
    assert_free()
    exists = run(['nft', 'list', 'table', 'inet', NFT], check=False).returncode == 0
    batch = firewall(s, exists)
    # Validate the complete transaction before the first mutation.
    run(['nft', '--check', '-f', '-'], data=batch)
    old = owned()
    if not old:
        write_state({'snapshot': None, 'starting': True})
    # Block cross-interface fallback before changing routes.
    run(['nft', '-f', '-'], data=batch)
    # A terminating route prevents RPDB fall-through when native Wi-Fi is down.
    for family in ('-4', '-6'):
        run(['ip', family, 'route', 'replace', 'unreachable', 'default',
             'table', str(TABLE), 'metric', '32760'])
    for family in ('-4', '-6'):
        run(['ip', family, 'route', 'flush', 'table', str(TABLE), 'type', 'unicast'])
    if s['ip']:
        run(['ip', '-4', 'route', 'add', 'table', str(TABLE), s['network'],
             'dev', s['native'], 'src', s['ip'], 'metric', '10'])
        if s['gateway']:
            run(['ip', '-4', 'route', 'add', 'table', str(TABLE), 'default',
                 'via', s['gateway'], 'dev', s['native'], 'src', s['ip'], 'metric', '10'])
    remove_rules()
    for pref, selector in desired_rules(s):
        run(['ip', '-4', 'rule', 'add', 'priority', str(pref), *selector,
             'lookup', str(TABLE)])
    # Native control is IPv4-only in this first package. Do not let Tailscale's
    # IPv6 underlay escape over AX210; the daemon must establish an IPv4 path.
    run(['ip', '-6', 'rule', 'add', 'priority', '1700', 'fwmark', MARK,
         'lookup', str(TABLE)])
    write_state({'snapshot': s, 'applied_at': time.time()})


def rollback():
    if not owned():
        print('No owned runtime policy to remove.')
        return
    remove_rules()
    for family in ('-4', '-6'):
        run(['ip', family, 'route', 'flush', 'table', str(TABLE)], check=False)
    if run(['nft', 'list', 'table', 'inet', NFT], check=False).returncode == 0:
        run(['nft', 'delete', 'table', 'inet', NFT])
    STATE.unlink(missing_ok=True)
    print('Removed this package policy; existing manual rules/profiles were retained.')


def watch():
    last = None
    while True:
        try:
            s = snapshot()
            # Compare both discovered state and installed policy, allowing a
            # NetworkManager/nft reload to be repaired without flushing UFW.
            rules = jrun(['ip', '-4', 'rule', 'show'])
            present = {int(r.get('priority', -1)) for r in rules
                       if str(r.get('table')) == str(TABLE)}
            expected = {p for p, _ in desired_rules(s)}
            table_present = run(['nft', 'list', 'table', 'inet', NFT], check=False).returncode == 0
            if s != last or present != expected or not table_present:
                apply(s)
                print(json.dumps({'event': 'policy_applied', **s}), flush=True)
                last = s
        except Exception as exc:
            # Do not remove previously installed guards on an inspection error.
            print(json.dumps({'event': 'policy_error', 'error': str(exc)}), flush=True)
        time.sleep(5)


def install():
    path = Path('/etc/systemd/system') / UNIT
    if path.exists():
        raise RuntimeError('Service already exists; use systemctl restart after updating code')
    if re.search(r'\s', str(ROOT)):
        raise RuntimeError('Install package under a path without whitespace')
    text = f'''[Unit]
Description=Experimental dual-Wi-Fi routing (TestAX210)
After=NetworkManager.service
Wants=NetworkManager.service

[Service]
Type=simple
ExecStart=/usr/bin/python3 {ROOT}/policy.py watch
Restart=on-failure
RestartSec=3
UMask=0077

[Install]
WantedBy=multi-user.target
'''
    # Apply only after DHCP supplies a complete native IPv4 path.
    s = snapshot()
    if not s['ip'] or not s['gateway']:
        raise RuntimeError('Native IPv4 address and DHCP gateway required before installation')
    apply(s)
    path.write_text(text)
    run(['systemctl', 'daemon-reload'])
    run(['systemctl', 'enable', '--now', UNIT])
    print('Installed experimental routing service. Profiles and scanner unchanged.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', nargs='?', default='inspect',
                        choices=['inspect', 'apply', 'watch', 'rollback', 'install', 'uninstall'])
    args = parser.parse_args()
    if args.action == 'inspect':
        s = snapshot()
        rules = jrun(['ip', '-4', 'rule', 'show'])
        bypass_seen = any(str(r.get('fwmark', '')).split('/')[0] in ('0x80000', '524288') for r in rules)
        print(json.dumps({'snapshot': s, 'tailscale_bypass_rule_seen': bypass_seen, 'tools': {c: bool(shutil.which(c)) for c in ('ip','nmcli','nft')},
                          'proposed_rules': desired_rules(s),
                          'control_table': TABLE,
                          'note': 'Read-only. IPv4 control prototype; no profile or route changed.'}, indent=2))
        return
    if os.geteuid() != 0:
        raise RuntimeError('This action requires sudo')
    lock = open('/run/ax210-control-test.lock', 'a')
    # uninstall first stops watch, which holds the lock throughout its lifetime.
    if args.action == 'uninstall':
        run(['systemctl', 'disable', '--now', UNIT], check=False)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if args.action == 'apply':
        apply(snapshot())
        print('Applied temporary routing and guards; inspect before installing.')
    elif args.action == 'watch':
        watch()
    elif args.action == 'install':
        # Release before starting the daemon; systemd may start it immediately.
        fcntl.flock(lock, fcntl.LOCK_UN)
        install()
    elif args.action in ('rollback', 'uninstall'):
        rollback()
        if args.action == 'uninstall':
            (Path('/etc/systemd/system') / UNIT).unlink(missing_ok=True)
            run(['systemctl', 'daemon-reload'])


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        raise SystemExit(f'ERROR: {exc}')
