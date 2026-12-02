"""Run as an ordinary user on a disposable NS8 node before selecting a bridge transport.

    python3 tests/probe_private_bridge.py

Creates two temporary isolated Podman networks and three uniquely named containers.
No container port is published. Requires the stock Python and Hermes images below.
Stops before pulling Hermes if the network alone fails its compatibility checks.
"""

import argparse
import contextlib
import json
import os
import secrets
import socketserver
import subprocess
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def podman(*args, check=True, **kwargs):
    return subprocess.run(["podman", *args], check=check, **kwargs)


class AppHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"hermes-node-http-fixture")

    def log_message(self, fmt, *args):
        pass


class SMTPHandler(socketserver.StreamRequestHandler):
    def handle(self):
        self.wfile.write(b"220 hermes-node-fixture ESMTP\r\n")


def node_service(stack, server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stack.callback(server.server_close)
    stack.callback(server.shutdown)
    return str(server.server_address[1])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe-image", default="docker.io/library/python:3.12-alpine")
    parser.add_argument("--hermes-image", default="docker.io/nousresearch/hermes-agent:v0.23.6")
    args = parser.parse_args()
    if os.getuid() == 0:
        raise SystemExit("Run under a rootless Podman account.")
    prefix = "hermes-probe-" + uuid.uuid4().hex[:12]
    with contextlib.ExitStack() as stack:
        smtp_port = node_service(stack, socketserver.ThreadingTCPServer(("127.0.0.1", 0), SMTPHandler))
        http_port = node_service(stack, ThreadingHTTPServer(("127.0.0.1", 0), AppHandler))
        networks = [prefix + "-a", prefix + "-b"]
        for net in networks:
            podman("network", "create", "--opt", "isolate=1", net)
            stack.callback(podman, "network", "rm", net, check=False)

        def launch(name, net, image, *cmd, flags=()):
            podman("run", "-d", "--name", name, "--network", net, *flags, image, *cmd)
            stack.callback(podman, "rm", "-f", name, check=False)

        gateway = prefix + "-gateway"
        launch(
            gateway,
            networks[0],
            args.probe_image,
            "sleep",
            "1800",
            flags=("--sysctl", "net.ipv4.ip_forward=0", "--cap-drop=all"),
        )
        podman("network", "connect", networks[1], gateway)
        names = [prefix + "-agent-a", prefix + "-agent-b"]
        ips = []
        for net, name in zip(networks, names, strict=True):
            launch(name, net, args.probe_image, "python", "-m", "http.server", "9120")
            inspection = json.loads(podman("inspect", name, capture_output=True).stdout)[0]
            ips.append(inspection["NetworkSettings"]["Networks"][net]["IPAddress"])

        # Measure all required properties independently before making the decision.
        failures = []
        connect = "import socket,sys; s=socket.create_connection((sys.argv[1],int(sys.argv[2])),3); s.close()"
        for i, name in enumerate(names):
            other = ips[1 - i]
            if (
                podman(
                    "exec", name, "python", "-c", connect, other, "9120", capture_output=True, check=False
                ).returncode
                == 0
            ):
                failures.append("a sibling connected directly to the other dashboard")
            podman("exec", gateway, "python", "-c", connect, ips[i], "9120")
            http = "import sys,urllib.request; assert urllib.request.urlopen('http://10.0.2.2:'+sys.argv[1], timeout=3).read() == b'hermes-node-http-fixture'"
            smtp = "import socket,sys; s=socket.create_connection(('10.0.2.2',int(sys.argv[1])),3); assert b'hermes-node-fixture' in s.recv(64)"
            for label, script, port in [("HTTP", http, http_port), ("SMTP", smtp, smtp_port)]:
                if podman("exec", name, "python", "-c", script, port, capture_output=True, check=False).returncode:
                    failures.append(f"{name} cannot reach the node-loopback {label} fixture via 10.0.2.2")
        if failures:
            raise SystemExit("\n".join(failures))

        tokens = [secrets.token_hex(32) for _ in names]
        dashboards = []
        for i, net in enumerate(networks):
            name = prefix + "-hermes-" + str(i)
            # Pass the generated token by environment name so it does not appear in argv.
            with contextlib.ExitStack() as env_stack:
                previous = os.environ.get("HERMES_DASHBOARD_SESSION_TOKEN")
                os.environ["HERMES_DASHBOARD_SESSION_TOKEN"] = tokens[i]
                if previous is None:
                    env_stack.callback(os.environ.pop, "HERMES_DASHBOARD_SESSION_TOKEN", None)
                else:
                    env_stack.callback(os.environ.__setitem__, "HERMES_DASHBOARD_SESSION_TOKEN", previous)
                launch(
                    name,
                    net,
                    args.hermes_image,
                    "gateway",
                    "run",
                    flags=(
                        "--env",
                        "HERMES_DASHBOARD=true",
                        "--env",
                        "HERMES_DASHBOARD_HOST=0.0.0.0",
                        "--env",
                        "HERMES_DASHBOARD_PORT=9120",
                        "--env",
                        "HERMES_DASHBOARD_SESSION_TOKEN",
                        "--env",
                        "API_SERVER_HOST=127.0.0.1",
                    ),
                )
            inspection = json.loads(podman("inspect", name, capture_output=True).stdout)[0]
            dashboards.append(inspection["NetworkSettings"]["Networks"][net]["IPAddress"])

        def check_gate(address, own_token, other_token):
            return podman(
                "exec",
                "-i",
                gateway,
                "python",
                "-c",
                GATE_SMOKE,
                address,
                input=json.dumps([own_token, other_token]).encode(),
                check=False,
                capture_output=True,
            )

        for i, address in enumerate(dashboards):
            result = check_gate(address, tokens[i], tokens[1 - i])
            deadline = time.monotonic() + 180
            while result.returncode and time.monotonic() < deadline:
                time.sleep(2)
                result = check_gate(address, tokens[i], tokens[1 - i])
            if result.returncode:
                raise SystemExit(f"Hermes {i + 1} readiness, ownership-token or WebSocket smoke failed")
        print("Private bridges passed node egress, peer isolation and native dashboard HTTP/WS checks.")


GATE_SMOKE = """
import base64,http.client,json,os,sys
token, wrong = json.load(sys.stdin)
def request(path, headers, method='GET'):
    c = http.client.HTTPConnection(sys.argv[1],9120,timeout=3)
    c.request(method,path,headers=headers)
    r = c.getresponse()
    status, data = r.status, r.read()
    c.close()
    return status,data
assert request('/api/auth/me',{'X-Hermes-Session-Token':wrong})[0] == 401
assert request('/api/auth/me',{'X-Hermes-Session-Token':token})[0] == 200
status,data = request('/api/auth/ws-ticket',{'X-Hermes-Session-Token':token},'POST')
assert status == 200
ticket=json.loads(data)['ticket']
status,_=request('/api/ws?ticket='+ticket,{'Connection':'Upgrade','Upgrade':'websocket',
  'Sec-WebSocket-Key':base64.b64encode(os.urandom(16)).decode(),'Sec-WebSocket-Version':'13'})
assert status == 101
"""


if __name__ == "__main__":
    main()
