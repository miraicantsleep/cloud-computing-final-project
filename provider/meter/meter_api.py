"""What the meter's command metrics share: calls to the cloud API and the container service, and clean errors.

The meter runs each command with VDC_API and VDC_TOKEN (its provider login) in the environment.
The container service address follows ../vdc_client.py (VDC_CONTAINERS, else VDC_API's host, port 8091).
"""
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from vdc_client import CONTAINERS_PREFIX, containers_base  # noqa: E402


def get_json(url):
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + os.environ["VDC_TOKEN"]})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def containers(path):
    return get_json(containers_base() + CONTAINERS_PREFIX + path)


def all_containers():
    """every tenant's containers, with "state" as their host reports it now"""
    return containers("?state=true")


def is_running(c):
    """running by the service's record and confirmed by its host; a host that does not answer gives no state"""
    return c["status"] == "running" and c.get("state") == "running"


def running_containers():
    return [c for c in all_containers() if is_running(c)]


def cloud_api(path):
    return get_json(os.environ["VDC_API"].rstrip("/") + path)


def run(prog, main):
    """main() with a failure as one line on stderr and exit 1, no traceback"""
    try:
        main()
    except KeyError as e:
        sys.exit(f"{prog}: missing {e.args[0]} (an environment variable or a field in an API reply)")
    except (OSError, ValueError) as e:
        sys.exit(f"{prog}: {e}")
