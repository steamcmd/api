"""
WebSocket transport for the steam library, which only supports raw TCP itself.
"""

import logging
import requests
import websocket
from gevent import socket, ssl
from steam.client import SteamClient
from steam.core.connection import Connection


class WebSocketConnection(Connection):
    """One binary frame per message; TLS replaces Steam's channel encryption."""

    def _new_socket(self):
        self.socket = None

    def _connect(self, server_addr):
        raw = None
        try:
            # gevent sockets, because the API does not monkey-patch: a stdlib
            # socket would block the hub and gevent.Timeout would never fire.
            raw = socket.create_connection(server_addr, timeout=5)
            # ssl.create_default_context() would return a blocking stdlib context.
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.load_default_certs()
            raw = context.wrap_socket(raw, server_hostname=server_addr[0])
            self.socket = websocket.create_connection(
                "wss://%s:%d/cmsocket/" % server_addr, timeout=5, socket=raw
            )
            self.socket.settimeout(None)
        except Exception as err:
            if raw is not None:
                raw.close()
            logging.debug("connect to %s failed: %r", server_addr, err)
            raise OSError(str(err))

    def _writer_loop(self):
        while True:
            message = self.send_queue.get()
            try:
                self.socket.send_binary(message)
            except Exception:
                self.disconnect()
                return

    def _reader_loop(self):
        while True:
            try:
                data = self.socket.recv()
            except Exception:
                data = None
            if not data:
                self.disconnect()
                return
            self.recv_queue.put(data)


class WebSocketSteamClient(SteamClient):
    """SteamClient that connects to the Steam servers over WebSocket."""

    def __init__(self):
        super().__init__()
        self.connection = WebSocketConnection()
        self.cm_servers.bootstrap_from_webapi = self._bootstrap
        self.cm_servers.bootstrap_from_dns = lambda: False

    def connect(self, *args, **kwargs):
        connected = super().connect(*args, **kwargs)
        if connected:
            # TLS already secures the channel, so there is no Steam handshake
            self.channel_secured = True
        return connected

    def _bootstrap(self, cell_id=0):
        try:
            response = requests.get(
                "https://api.steampowered.com/ISteamDirectory/GetCMList/v1/",
                params={"cellid": cell_id, "format": "json"},
                timeout=3,
            )
            servers = response.json()["response"]["serverlist_websockets"]
        except Exception as err:
            logging.error("Failed to fetch Steam server list: %s", err)
            return False
        addresses = []
        for server in servers[:20]:
            host, port = server.rsplit(":", 1)
            addresses.append((host, int(port)))
        self.cm_servers.clear()
        self.cm_servers.merge_list(addresses)
        return bool(addresses)
