#!/usr/bin/env python3
"""Manual entry point; settings live in CONFIG below. No service installation."""
import os
from pathlib import Path
import signal
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ax210_radio import RadioBusy
from ax210_monitor.survey import run_survey


def interrupted(signum, frame):
    raise KeyboardInterrupt(f'signal {signum}')


if __name__ == '__main__':
    CONFIG = {
        'iface': '',  # Auto-detect the unique managed iwlwifi interface.
        'root': ROOT / 'monitor_results',
        # Receiver profiles for the three known DemoRoom/AP3 primary channels.
        # These widths describe tuning, not the bandwidth of a received PPDU.
        'profiles': [
            {'primary_mhz': 2412, 'width_mhz': 20, 'center_mhz': 2412},
            {'primary_mhz': 5180, 'width_mhz': 80, 'center_mhz': 5210},
            {'primary_mhz': 6115, 'width_mhz': 160, 'center_mhz': 6185},
        ],
        'dwell_seconds': 3,
        'monitor_seconds': 30,  # Capture/tuning budget; preflight/restoration are additional.
        'session_mb': 64,
        'min_free_mb': 512,
    }
    os.umask(0o077)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, interrupted)
    try:
        raise SystemExit(0 if run_survey(CONFIG) else 1)
    except RadioBusy:
        print('SCAN_DEFERRED: AX210 busy with traffic or another scan')
        raise SystemExit(75)
    except KeyboardInterrupt:
        print('Interrupted. Check the session manifest before another capture.')
        raise SystemExit(130)
    except Exception as exc:
        print(f'ERROR: {exc}')
        raise SystemExit(1)
