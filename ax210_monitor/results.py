"""Offline beacon/probe-response extraction; missing chain readings stay missing."""
import collections
import csv
import json
import math
from pathlib import Path
import statistics
import struct

from .radiotap import decode
from .capture import save_json


def records(stream):
    header = stream.read(24)
    fmt = {b'\xd4\xc3\xb2\xa1': ('<', 1e6), b'\xa1\xb2\xc3\xd4': ('>', 1e6),
           b'\x4d\x3c\xb2\xa1': ('<', 1e9), b'\xa1\xb2\x3c\x4d': ('>', 1e9)}.get(header[:4])
    if len(header) != 24 or not fmt:
        raise ValueError('Invalid PCAP header')
    endian, scale = fmt
    if struct.unpack_from(endian + 'I', header, 20)[0] & 65535 != 127:
        raise ValueError('Expected Radiotap PCAP (linktype 127)')
    while header := stream.read(16):
        if len(header) != 16:
            raise ValueError('Incomplete PCAP record header')
        sec, frac, n, original = struct.unpack(endian + 'IIII', header)
        if n > 262144 or frac >= scale:
            raise ValueError('Invalid PCAP record size or timestamp')
        packet = stream.read(n)
        if len(packet) != n:
            raise ValueError('Incomplete PCAP record data')
        yield sec + frac / scale, packet, n < original


def information_elements(data):
    offset = 0
    while offset < len(data):
        if offset + 2 > len(data):
            raise ValueError('Incomplete information-element header')
        tag, size = data[offset:offset + 2]
        offset += 2
        if offset + size > len(data):
            raise ValueError('Incomplete information element')
        yield tag, data[offset:offset + size]
        offset += size


def advertised_profiles(elements, transmitter):
    """Decode complete nontransmitted profiles carried in this frame."""
    address = int(transmitter.replace(':', ''), 16)
    profiles, conflicts = {}, set()
    for element in elements:
        if not element or not 1 <= element[0] <= 8:
            continue
        mask = (1 << element[0]) - 1
        try:
            subelements = list(information_elements(element[1:]))
        except ValueError:
            continue
        for tag, profile in subelements:
            if tag != 0:
                continue
            try:
                fields = list(information_elements(profile))
            except ValueError:
                continue
            indices = [value for key, value in fields if key == 85]
            ssids = [value for key, value in fields if key == 0]
            if (len(indices) != 1 or len(indices[0]) not in (1, 3)
                    or not 1 <= indices[0][0] <= mask
                    or len(ssids) != 1 or len(ssids[0]) > 32):
                continue
            index = indices[0][0]
            bssid = ((address & ~mask) | ((address + index) & mask)).to_bytes(6, 'big').hex(':')
            ssid = ssids[0]
            identity = {'bssid': bssid, 'ssid_hex': ssid.hex(),
                        'ssid': ssid.decode('utf-8', errors='backslashreplace'),
                        'mbssid_index': index, 'mbssid_max_indicator': element[0]}
            if bssid in profiles and profiles[bssid] != identity:
                conflicts.add(bssid)
            profiles[bssid] = identity
    return [profile for bssid, profile in profiles.items() if bssid not in conflicts]


def management_metadata(packet, row):
    mac = packet[row['radiotap_bytes']:]
    if row['fcs_included']:
        mac = mac[:-4]
    if len(mac) < 36:
        raise ValueError('Short beacon/probe-response body')
    if row.get('transmitter') != row.get('bssid') or row.get('to_ds') or row.get('from_ds'):
        raise ValueError('Unsupported management address mapping')
    row['beacon_timestamp_us'], row['beacon_interval_tu'], row['capability'] = struct.unpack_from('<QHH', mac, 24)
    ies = collections.defaultdict(list)
    for tag, value in information_elements(mac[36:]):
        ies[tag].append(value)
    row['advertised_profiles'] = advertised_profiles(ies.get(71, []), row['transmitter'])
    ssids = ies.get(0, [])
    if len(ssids) != 1 or len(ssids[0]) > 32:
        raise ValueError('Missing or ambiguous SSID element')
    row['ssid_hex'] = ssids[0].hex()
    row['ssid'] = ssids[0].decode('utf-8', errors='backslashreplace')
    row['advertised_channel'] = None
    channels = [v[0] for tag in (3, 61) for v in ies.get(tag, []) if v]
    if channels:
        if len(set(channels)) != 1:
            raise ValueError('Conflicting advertised primary channels')
        row['advertised_channel'] = channels[0]
    # Preserve operation IEs for later AP configuration / width validation.
    row['operation_ies'] = {str(tag): [v.hex() for v in ies.get(tag, [])]
                            for tag in (3, 61, 192, 255) if tag in ies}


def rejection(row, truncated, profile):
    if row.get('phy_only') or not (row.get('beacon') or row.get('probe_response')):
        return 'not_beacon_or_probe_response'
    if truncated:
        return 'truncated_packet'
    if row.get('bad_fcs_flag') or row.get('fcs_crc_matches') is False:
        return 'bad_fcs'
    if row.get('fcs_crc_matches') is not True:
        return 'unverified_fcs'
    if row.get('reported_frequency_mhz') != profile['primary_mhz']:
        return 'wrong_or_missing_frequency'
    if row.get('retry'):
        return 'retry'
    channel = row.get('advertised_channel')
    freq = profile['primary_mhz']
    expected = ((freq - 2407) // 5 if 2412 <= freq <= 2472 else 14 if freq == 2484
                else (freq - 5000) // 5 if 5000 < freq < 5925
                else (freq - 5950) // 5 if 5955 <= freq <= 7115 else None)
    if (channel is not None and expected is not None and channel != expected
            and not profile.get('controller_primary')):
        return 'advertised_channel_mismatch'
    if row.get('chain0_dbm') is None and row.get('chain1_dbm') is None:
        return 'missing_both_chain_signals'
    return ''


def signal_stats(values):
    return {'samples': len(values),
            'mean_power_dbm': 10 * math.log10(statistics.mean(10 ** (v / 10) for v in values)) if values else None,
            'median_dbm': statistics.median(values) if values else None,
            'std_db': statistics.stdev(values) if len(values) > 1 else None,
            'min_dbm': min(values) if values else None, 'max_dbm': max(values) if values else None}


COLUMNS = ('file', 'record', 'timestamp_epoch', 'profile_primary_mhz', 'profile_width_mhz',
           'bssid', 'transmitter', 'mbssid_index', 'mbssid_max_indicator', 'ssid', 'ssid_hex', 'subtype', 'sequence_number',
           'beacon_timestamp_us', 'beacon_interval_tu', 'reported_frequency_mhz',
           'advertised_channel', 'phy', 'legacy_rate_mbps', 'mcs', 'nss', 'bandwidth_mhz',
           'rssi_dbm', 'chain0_dbm', 'chain1_dbm', 'signal_observations',
           'fcs_included', 'fcs_crc_matches', 'bad_fcs_flag', 'retry', 'operation_ies', 'exclusion')
GROUP_FIELDS = ('bssid', 'transmitter', 'mbssid_index', 'mbssid_max_indicator', 'ssid_hex', 'reported_frequency_mhz', 'subtype', 'phy',
                'legacy_rate_mbps', 'mcs', 'nss', 'bandwidth_mhz',
                'profile_primary_mhz', 'profile_width_mhz', 'advertised_channel')


def analyze(folder, manifest):
    folder = Path(folder)
    counts, groups, errors = collections.Counter(), collections.defaultdict(list), []
    with (folder / 'frames.csv').open('w', newline='', encoding='utf-8') as output:
        writer = csv.DictWriter(output, fieldnames=COLUMNS, extrasaction='ignore')
        writer.writeheader()
        for capture in manifest['captures']:
            for info in capture.get('files', []):
                name = info['file']
                if Path(name).name != name:
                    raise ValueError('PCAP filename must be local to the session')
                try:
                    with (folder / name).open('rb') as source:
                        for index, (epoch, packet, truncated) in enumerate(records(source), 1):
                            counts['pcap_records'] += 1
                            try:
                                row = decode(packet, capture)
                            except (ValueError, IndexError, struct.error):
                                counts['decode_error'] += 1
                                continue
                            if not (row.get('beacon') or row.get('probe_response')):
                                counts['not_beacon_or_probe_response'] += 1
                                continue
                            reason = rejection(row, truncated, capture)
                            # Avoid interpreting corrupted MAC bodies as real SSIDs.
                            if reason not in ('bad_fcs', 'unverified_fcs', 'truncated_packet'):
                                try:
                                    management_metadata(packet, row)
                                    reason = rejection(row, truncated, capture)
                                except ValueError:
                                    reason = 'invalid_management_body'
                            if not capture.get('tuning_verified'):
                                reason = 'unverified_tuning'
                            row.update(file=name, record=index, timestamp_epoch=epoch, exclusion=reason)
                            counts[reason or 'accepted_frames'] += 1
                            observations = [row]
                            if not reason:
                                profiles = row.get('advertised_profiles', [])
                                counts['accepted_mbssid_profiles'] += len(profiles)
                                observations.extend({**row, **profile} for profile in profiles)
                            for observation in observations:
                                if not reason:
                                    groups[tuple(observation.get(k) for k in GROUP_FIELDS)].append(observation)
                                csv_row = {**observation}
                                for key in ('signal_observations', 'operation_ies'):
                                    if key in csv_row:
                                        csv_row[key] = json.dumps(csv_row[key], separators=(',', ':'))
                                writer.writerow(csv_row)
                except ValueError as exc:
                    errors.append({'file': name, 'error': str(exc)})
    entries = []
    for key, rows in sorted(groups.items(), key=lambda item: repr(item[0])):
        entry = dict(zip(GROUP_FIELDS, key))
        entry.update(ssid=rows[0]['ssid'], frames=len(rows),
                     first_epoch=min(r['timestamp_epoch'] for r in rows),
                     last_epoch=max(r['timestamp_epoch'] for r in rows),
                     paired_samples=sum(r.get('chain0_dbm') is not None and r.get('chain1_dbm') is not None for r in rows))
        for chain in (0, 1):
            values = [r[f'chain{chain}_dbm'] for r in rows if r.get(f'chain{chain}_dbm') is not None]
            entry[f'rssi_{chain}'] = signal_stats(values)
        entries.append(entry)
    result = {'schema': 'ax210-monitor-survey-1', 'counts': dict(counts), 'errors': errors,
              'normalization_applied': False, 'entries': entries}
    save_json(folder / 'measurements.json', result)
    return result
