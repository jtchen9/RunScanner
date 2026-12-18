# Robot networking and recovery

[Operations](Operations.md) · [Scan and traffic coordination](Scanning_and_Traffic.md)

## Identify the correct radio

On the native-control image, brcmfmac supplies the robot identity and control
connection. The Intel iwlwifi AX210 carries survey and traffic work. AP identity
uses WAN. Interface names may change with a cloned SD card; verify by driver.

    cd /opt/_RunScanner
    python3 -c "from config import get_reg_iface,get_ax210_iface; print(get_reg_iface(),get_ax210_iface())"
    python3 tools/scanner_control_wifi.py
    nmcli device status
    nmcli -f NAME,UUID,DEVICE connection show --active
    ip -4 route

Investigate missing or ambiguous hardware before changing profiles. Do not infer
the control path from payload association or the legacy wifi_status display.
Compare the NMS poll source with the native address and route to the NMS.
The cached nms_base.txt and the site's configured fixed endpoint must agree
with the intended NMS. Verify /health on the correct control network.

For a portable image, bind profiles by driver rather than a donor MAC or fixed
interface name. Use the permanent native MAC. The reference image uses route
metrics 700 for native and 900 for Intel; metrics alone do not enforce binding.
NetworkManager profiles and /etc/scanner/control-wifi-driver are per-device state.

## Install only what the image needs

Have local console access before changing the link carrying SSH. On a native
image, check that the intended native profile is connected and NMS supports
the heartbeat protocol. Inspect the installed selector if present:

    python3 /usr/local/libexec/scanner_control_wifi.py
    systemctl show scanner-agent -p RuntimeDirectory

For native recovery alone use `sudo bash tools/install_wifi_recovery.sh native`.
For the complete control reliability installation use
`sudo bash tools/install_control_reliability.sh`; it invokes recovery setup.
Do not run both routinely. Preserve the backup paths printed by the installers.
Check the selected driver again after installation. An unmigrated image may
still use targeted AX210 recovery; do not switch it remotely without a tested
native profile. A Git update alone does not migrate radio selection.

## Diagnose an outage

- Registration and the running agent hand off a single recovery owner through
  /run/scanner-agent/control-recovery.lock. A busy heartbeat maintains status
  during a command; it does not poll for a second batch or replay commands.
- The recovery worker checks link state first. A disconnected interface goes to
  paced recovery. A connected one still needs a control-bound NMS probe.
  Association alone does not establish restored NMS connectivity.
- Check `journalctl -b -u scanner-agent --no-pager` for CONTROL_RECOVERY and
  CONTROL_HEARTBEAT. Inspect IPv4, profile selection and the AP backhaul.
  Check for intentional unmanaged state or /run/robot-network-recovery.pause
  before treating a suspended recovery as a failure.
- For an attended recovery trial arrange an independent reconnect timer and
  console access first. Record outage, worker activation and first restored
  poll. A backup timer restoring connectivity is not a watchdog pass.
- To roll back, restore the prior helper, driver selector, permissions and service
  drop-ins from the matching installation backup. Reload systemd, restart the
  affected services and check registration and poll source again.
