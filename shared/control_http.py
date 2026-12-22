"""Robot control HTTP: device-bound sockets, no unbound retry or proxy detour.

One Session per request deliberately avoids retaining sockets across DHCP/device
changes. Streamed callers must close the returned response, as with requests.
AP callers opt into shared_request; robot-only callers always use request.
"""
from pathlib import Path
import ipaddress
import socket
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection



class ControlUnavailable(requests.exceptions.ConnectionError):
    pass


class DeviceAdapter(HTTPAdapter):
    def __init__(self, iface):
        if not hasattr(socket, 'SO_BINDTODEVICE'):
            raise ControlUnavailable('SO_BINDTODEVICE is unavailable; no control fallback')
        self.device_options = list(HTTPConnection.default_socket_options) + [
            (socket.SOL_SOCKET, socket.SO_BINDTODEVICE, iface.encode() + b'\0')]
        super().__init__(max_retries=0)

    def init_poolmanager(self, connections, maxsize, block=False, **kwargs):
        kwargs['socket_options'] = self.device_options
        return super().init_poolmanager(connections, maxsize, block=block, **kwargs)

    def proxy_manager_for(self, *args, **kwargs):
        raise ControlUnavailable('Proxies are not supported for robot control HTTP')

    def send(self, request, **kwargs):
        # The deployed NMS URLs use numeric IPs. System DNS has its own routing,
        # so do not silently let a hostname lookup escape through AX210. Check
        # every redirect too. Native-scoped hostname resolution is not added here.
        try:
            ipaddress.ip_address(urlsplit(request.url).hostname or '')
        except ValueError as exc:
            raise ControlUnavailable('Control URL must use a numeric IP; unbound DNS is disabled') from exc
        return super().send(request, **kwargs)


def request(method, url, **kwargs):
    from tools.scanner_control_wifi import control_selection
    selected = control_selection()
    iface = selected['interface']
    if not iface:
        raise ControlUnavailable(selected['error'] or 'Control interface unavailable')
    if kwargs.get('proxies'):
        raise ControlUnavailable('Explicit control proxies are not supported')
    # No default-route fallback when the device is missing, down or unbindable.
    with requests.Session() as session:
        session.trust_env = False
        session.mount('http://', DeviceAdapter(iface))
        session.mount('https://', DeviceAdapter(iface))
        return session.request(method, url, **kwargs)


def shared_request(method, url, **kwargs):
    """Preserve AP networking; use the same WAN discriminator as config.py."""
    if Path('/sys/class/net/wan').exists():
        return requests.request(method, url, **kwargs)
    return request(method, url, **kwargs)
