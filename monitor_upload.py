"""Upload immutable monitor reports; delete only an explicit matching receipt."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PENDING = ROOT / 'monitor_reports/pending'


def upload_pending(nms_base, scanner, request, log, limit=10):
    count = 0
    for path in sorted(PENDING.glob('*.json'), key=lambda p: p.stat().st_mtime)[:limit]:
        try:
            body = path.read_bytes()
            report = json.loads(body)
            response = request('POST', nms_base.rstrip('/') + '/ingest_monitor/' + scanner,
                               data=body, headers={'Content-Type': 'application/json'}, timeout=10)
            response.raise_for_status()
            receipt = response.json()
            if receipt.get('status') != 'accepted' or receipt.get('report_id') != report['report_id']:
                raise ValueError('NMS receipt does not match report')
            path.unlink()
            count += 1
            log(f"MONITOR_UPLOAD ok report_id={report['report_id']} status={report['status']}")
        except Exception as exc:
            log(f'MONITOR_UPLOAD retained {path.name}: {exc}')
            break
    return count
