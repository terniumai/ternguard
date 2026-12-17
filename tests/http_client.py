"""Small HTTP client for dashboard tests served through tests.http_server."""

import json
from urllib.parse import urlencode


class Reply:
    def __init__(self, status, headers, body):
        self.status, self.headers, self.raw = status, headers, body

    @property
    def text(self):
        return self.raw.decode("utf-8")

    @property
    def json(self):
        return json.loads(self.raw)


class Client:
    def __init__(self, app, server):
        self.app, self.server = app, server

    def send(self, method, path, body=None, headers=None):
        connection = self.server.connection()
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return Reply(response.status, {k.lower(): v for k, v in response.getheaders()}, response.read())
        finally:
            connection.close()

    def get(self, path, *, json_mode=False):
        return self.send("GET", path, headers={"Accept": "application/json"} if json_mode else {})

    def form(self, path, data=None, *, csrf=True, json_mode=False):
        data = dict(data or {})
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        if csrf:
            data["_csrf"] = self.app.csrf_token
            headers["Cookie"] = f"ternguard_csrf={self.app.csrf_token}"
        if json_mode:
            headers["Accept"] = "application/json"
        return self.send("POST", path, urlencode(data, doseq=True).encode(), headers)
