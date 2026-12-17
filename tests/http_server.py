"""HTTP test transport that also works when sandbox policy forbids bind()."""

import errno
import http.client
import socket
import threading
from http.server import HTTPServer


class _SocketPairConnection(http.client.HTTPConnection):
    def __init__(self, server):
        super().__init__("127.0.0.1", timeout=5)
        self._server = server

    def connect(self):
        self.sock, peer = socket.socketpair()
        self._server.handle_socket(peer)

    def send(self, data):
        try:
            super().send(data)
        except BrokenPipeError:
            # A handler may reject Content-Length before reading the body.
            # A socketpair has less buffering than TCP; getresponse() still
            # reads the rejection, or raises if no response was sent.
            pass


class HttpTestServer:
    """Use loopback normally; preserve HTTP handler coverage without bind in sandbox."""

    def __init__(self, handler):
        self._threads = []
        self._socketpair = False
        try:
            self.server = HTTPServer(("127.0.0.1", 0), handler)
        except PermissionError as exc:
            if exc.errno != errno.EPERM:
                raise
            self._socketpair = True
            self.server = HTTPServer(("127.0.0.1", 0), handler, bind_and_activate=False)
            self.server.socket.close()
            self.server.server_name = "localhost"
            self.server.server_port = 0
        else:
            # Default 0.5s poll makes every shutdown() wait up to half a second.
            self._thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01},
                                            daemon=True)
            self._thread.start()

    def connection(self):
        if self._socketpair:
            return _SocketPairConnection(self)
        return http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)

    def handle_socket(self, peer):
        def serve():
            try:
                self.server.finish_request(peer, ("127.0.0.1", 0))
            finally:
                self.server.shutdown_request(peer)

        thread = threading.Thread(target=serve, daemon=True)
        self._threads.append(thread)
        thread.start()

    def close(self):
        if self._socketpair:
            for thread in self._threads:
                thread.join(timeout=5)
        else:
            self.server.shutdown()
            self._thread.join(timeout=5)
        self.server.server_close()
