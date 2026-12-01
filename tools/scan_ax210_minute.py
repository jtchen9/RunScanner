#!/usr/bin/env python3
import signal
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from monitor_minute import main, interrupt

if __name__ == '__main__':
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, interrupt)
    try:
        raise SystemExit(main(sys.argv[1] if len(sys.argv) == 2 else 'once'))
    except KeyboardInterrupt:
        raise SystemExit(130)
