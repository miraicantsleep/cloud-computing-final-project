"""Small client for the vdc cloud API and its container service (standard library only).

Environment variables read by Vdc.from_env():
    VDC_API         cloud API, e.g. http://host:36100
    VDC_CONTAINERS  container service; default: the host of VDC_API on port 8091
    VDC_USER, VDC_PASS  tenant credentials
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

CONTAINERS_PREFIX = "/addon/containers"
DONE_STATES = ("finished", "failed", "unknown")


class ApiError(Exception):
    def __init__(self, status, detail):
        super().__init__(f"{status} {detail}")
        self.status = status
        self.detail = detail


def containers_base():
    """the container service: VDC_CONTAINERS, else the host of VDC_API on port 8091"""
    if os.environ.get("VDC_CONTAINERS"):
        return os.environ["VDC_CONTAINERS"].rstrip("/")
    api = urllib.parse.urlsplit(os.environ["VDC_API"])
    return f"{api.scheme}://{api.hostname}:8091"


class Vdc:
    def __init__(self, api, containers, user, password):
        self.bases = {"api": api.rstrip("/"), "containers": containers.rstrip("/")}
        self.user, self.password, self.token = user, password, None

    @classmethod
    def from_env(cls):
        return cls(os.environ["VDC_API"], containers_base(), os.environ["VDC_USER"], os.environ["VDC_PASS"])

    def api(self, method, path, body=None):
        return self._call("api", method, path, body)

    def containers(self, method, path="", body=None):
        return self._call("containers", method, CONTAINERS_PREFIX + path, body)

    def wait(self, job_reply, service, interval=2):
        status_url = job_reply["status_url"]
        while True:
            job = self._call(service, "GET", status_url)
            if job["state"] in DONE_STATES:
                break
            time.sleep(interval)
        if job["state"] != "finished":
            raise ApiError(409, job.get("error") or f"job {job['state']}")
        return job

    def _call(self, service, method, path, body=None):
        if self.token is None:
            self._login()
        try:
            return self._send(service, method, path, body)
        except ApiError as e:
            if e.status != 401:
                raise
        self._login()
        return self._send(service, method, path, body)

    def _login(self):
        form = urllib.parse.urlencode({"username": self.user, "password": self.password}).encode()
        reply = self._request("api", "POST", "/auth/token", form,
                              {"Content-Type": "application/x-www-form-urlencoded"})
        self.token = reply["access_token"]

    def _send(self, service, method, path, body):
        data = None if body is None else json.dumps(body).encode()
        headers = {"Authorization": "Bearer " + self.token}
        if data is not None:
            headers["Content-Type"] = "application/json"
        return self._request(service, method, path, data, headers)

    def _request(self, service, method, path, data, headers):
        req = urllib.request.Request(self.bases[service] + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            raise ApiError(e.code, _detail(e)) from None


def _detail(error):
    with error:
        raw = error.read()
    try:
        return json.loads(raw).get("detail")
    except (ValueError, AttributeError):
        return raw[:200].decode(errors="replace")
