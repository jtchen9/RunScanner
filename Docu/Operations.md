# RunScanner operations

Use this page as the entry point. Commands below assume an idle Pi and
`cd /opt/_RunScanner`. The same repository also serves OpenWrt/prplOS APs.

| Task | Guide |
|---|---|
| Commission a drivetrain, diagnose I²C, update a fleet profile | [Mobility](Mobility.md) |
| Check radio identity, registration or recovery | [Networking](Networking.md) |
| Run a survey, check reports or start traffic | [Scanning and traffic](Scanning_and_Traffic.md) |
| Diagnose a camera stream, audio or voice | [Media and voice](Media_and_Voice.md) |
| Deploy or diagnose an AP | [AP integration](AP_Integration.md) |

For experiment CSVs, preparation and archiving use the matching site SOP in
RunNMS/Docu/10.AutoLab_Role_Workflows_and_SOP.md. An agent handler existing
here does not mean a command is allowed in a scheduled script.

## Power-on and readiness

1. Check the physical robot, power and camera connections. After boot verify
   the identity in scanner_name.txt against the chassis and NMS roster.
2. Inspect the running installation, including overrides:

       systemctl status scanner-agent scanner-uploader scanner-poller --no-pager
       systemctl cat scanner-agent scanner-uploader scanner-poller
       journalctl -b -u scanner-agent -u scanner-uploader -n 60 --no-pager
       cat scanner_name.txt nms_base.txt

3. Confirm a recent NMS poll from the expected device. During preparation,
   check the static health result, then the initial AprilTag pose for mobility.
   An idle poller can be intentional: scan.start and scan.stop control it.
4. If rebooting or shutting down via a current script, use sta.reboot or
   sta.shutdown. Allow time for fresh registration after reboot. Do not plan
   additional commands for a powered-off robot.

## Launch paths and deployment

| Trigger | Path or responsibility |
|---|---|
| Desktop login | autostart/myscript.desktop → main.py; separate from system services |
| scanner-agent | register_until_ok.sh before agent.py → robot_agent.py |
| scanner-uploader | uploader.py → robot_uploader.py |
| scanner-poller | scan_wifi.sh loop unless a systemd override selects monitor reporting |
| Optional services | scanner-voice, scanner-avstream, scanner-scan-shutdown and scanner-iperf3@ instances |

Before pulling, check git status --short and preserve local calibration changes.
Use git pull --ff-only on an idle robot. Review the actual diff before deciding
which services to restart. A Python restart loads changed imports; a Git pull
does not install service units, desktop entries, NetworkManager profiles,
privileged helpers or sudoers rules.

Compare services/ with the installed units under /etc/systemd/system and
autostart/ with the desktop user's installed entry under ~/.config/autostart.
Check systemctl cat for drop-ins. Use the corresponding installer where available.
After unit changes run sudo systemctl daemon-reload and restart affected services.
Keep the previous code revision and installed-file backups together for rollback.

For a path change, test the real service account, working directory, environment,
shell launchers and child Python processes. Verify cold boot and desktop login
on one pilot Pi. Check registration, idle heartbeats, static preflight and one
scan/upload before fleet rollout. Check the explicit make_bundle.sh file list
against production imports before relying on a bundle for a fresh installation.
Do not replace the fleet registry or local identity as a side effect of deployment.
