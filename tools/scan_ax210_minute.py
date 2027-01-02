#!/usr/bin/env python3
import signal
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from robot.network.monitor_minute import main, interrupt

if __name__ == '__main__':
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, interrupt)
    try:
        mode = sys.argv[1] if len(sys.argv) == 2 else 'once'
        inline = False
        purpose = "measurement"
        if mode == 'once' and not sys.stdin.isatty():
            import select
            if select.select([sys.stdin], [], [], 0.2)[0]:
                marker = sys.stdin.readline(32).strip()
                inline = marker == 'move2scan-v1'
                if marker == 'warmup-v1':
                    purpose = 'warmup'
        if inline:
            signal.signal(signal.SIGALRM, interrupt)
            signal.alarm(38)
        raise SystemExit(main(mode, inline=inline, purpose=purpose))
    except KeyboardInterrupt:
        raise SystemExit(130)
