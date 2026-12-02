"""Drive the stock Apache gateway through a signed OIDC code flow and two Unix backends."""

import base64
import datetime
import hashlib
import http.client
import json
import os
import re
import shutil
import signal
import socket
import socketserver
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "imageroot/pypkg"))
from hermes_gateway import render_gateway
from probe_private_bridge import AppHandler, SMTPHandler, node_service

try:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
except ImportError:
    x509 = None

AGENTS = [
    {
        "id": 2,
        "status": "start",
        "dashboard_token": "a" * 64,
        "allowed_user": "alice",
        "owner_uuid": "00112233-0000-0000-bbbb-222222222222",
    },
    {
        "id": 20,
        "status": "start",
        "dashboard_token": "b" * 64,
        "allowed_user": "bob",
        "owner_uuid": "00112233-0000-0000-bbbb-333333333333",
    },
    {"id": 3, "status": "stop", "allowed_user": "carol", "owner_uuid": "00112233-0000-0000-bbbb-444444444444"},
]
HOST = "dashboard.example.test"
CLIENT = "hermes1"
CLIENT_SECRET = "test-client-secret"
PASSPHRASE = "a-config-test-only-long-random-oidc-passphrase"
IMAGE = os.environ.get("TEST_GATEWAY_IMAGE", "")
RELAY_IMAGE = os.environ.get("TEST_RELAY_IMAGE")
HAPROXY = os.environ.get("TEST_HAPROXY") or shutil.which("haproxy")
HERMES_IMAGE = os.environ.get("TEST_HERMES_IMAGE")
REAL_AGENT = {
    "id": 4,
    "status": "start",
    "dashboard_token": "c" * 64,
    "allowed_user": "dana",
    "owner_uuid": "00112233-0000-0000-bbbb-666666666666",
}
MODULE = Path(os.environ.get("TEST_OPENIDC_MODULE", "/usr/lib/apache2/modules/mod_auth_openidc.so"))


def b64(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def serve(stack, server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    stack.callback(server.server_close)
    stack.callback(server.shutdown)


class QuietHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def send_json(self, value):
        body = json.dumps(value).encode()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Marker(QuietHandler):
    def do_GET(self):
        headers = self.headers
        self.server.requests.append((self.path, headers))
        if self.headers.get("Upgrade", "").lower() == "websocket":
            key = self.headers["Sec-WebSocket-Key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
            self.send_response(101)
            self.send_header("Connection", "Upgrade")
            self.send_header("Upgrade", "websocket")
            self.send_header("Set-Cookie", "__Host-hermes-session=backend; Path=/; Secure")
            self.send_header("Sec-WebSocket-Accept", base64.b64encode(hashlib.sha1(key.encode()).digest()).decode())
            self.end_headers()
            return
        self.send_response(200)
        # An agent must never set a cookie for the gateway.
        self.send_header("Set-Cookie", "__Host-hermes-session=backend; Path=/; Secure")
        self.send_json(self.server.number)


class TestIssuer(QuietHandler):
    def do_GET(self):
        issuer = self.server.issuer
        if self.path.endswith("/.well-known/openid-configuration"):
            self.send_response(200)
            self.send_json(
                {
                    "issuer": issuer,
                    "authorization_endpoint": issuer + "/authorize",
                    "token_endpoint": issuer + "/token",
                    "jwks_uri": issuer + "/keys",
                    "end_session_endpoint": issuer + "/logout",
                    "response_types_supported": ["code"],
                    "subject_types_supported": ["public"],
                    "id_token_signing_alg_values_supported": ["RS256"],
                    "token_endpoint_auth_methods_supported": ["client_secret_basic"],
                }
            )
        elif self.path.startswith("/authorize?"):
            params = parse_qs(urlsplit(self.path).query)
            code = str(uuid4())
            self.server.codes[code] = (REAL_AGENT["owner_uuid"], params["nonce"][0], params["code_challenge"][0])
            location = f"https://{HOST}/oidc/callback?" + urlencode({"code": code, "state": params["state"][0]})
            page = f'<a href="{location}">Sign in as Dana</a>'.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(page)
        elif self.path.startswith("/logout?"):
            params = parse_qs(urlsplit(self.path).query)
            if not params.get("id_token_hint") or params.get("post_logout_redirect_uri") != [
                f"https://{HOST}/signed-out"
            ]:
                self.send_error(400)
                return
            self.send_response(302)
            self.send_header("Location", params["post_logout_redirect_uri"][0])
            self.end_headers()
        elif self.path == "/keys":
            self.send_response(200)
            numbers = self.server.key.public_key().public_numbers()
            self.send_json(
                {
                    "keys": [
                        {
                            "kty": "RSA",
                            "alg": "RS256",
                            "use": "sig",
                            "kid": "test-key",
                            "n": b64(numbers.n.to_bytes(256, "big")),
                            "e": b64(numbers.e.to_bytes(3, "big")),
                        }
                    ]
                }
            )
        else:
            self.send_error(404)

    def do_POST(self):
        params = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
        uuid, nonce, challenge = self.server.codes.pop(params["code"][0])
        if self.path != "/token" or b64(hashlib.sha256(params["code_verifier"][0].encode()).digest()) != challenge:
            self.send_error(400)
            return
        now = int(time.time())
        payload = {
            "iss": self.server.issuer,
            "sub": "subject-" + uuid,
            "aud": CLIENT,
            "iat": now,
            "exp": now + 300,
            "nonce": nonce,
            "ldap_uuid": uuid,
        }
        head = b64(b'{"alg":"RS256","kid":"test-key"}')
        message = head + "." + b64(json.dumps(payload).encode())
        sig = self.server.key.sign(message.encode(), padding.PKCS1v15(), hashes.SHA256())
        self.send_response(200)
        self.send_json(
            {
                "access_token": "fixture-access-token",
                "token_type": "Bearer",
                "expires_in": 300,
                "id_token": message + "." + b64(sig),
            }
        )


class PolicyTest(unittest.TestCase):
    def test_invalid_assignments_and_endpoints(self):
        for extra in [AGENTS[0], dict(AGENTS[0], id=42), dict(AGENTS[0], owner_uuid="missing")]:
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                render_gateway(HOST, "https://idp.example.test", CLIENT, CLIENT_SECRET, PASSPHRASE, [*AGENTS, extra])
        for issuer in ["http://idp.example.test", "https://idp.example.test/\nInclude secret"]:
            with self.assertRaises(ValueError):
                render_gateway(HOST, issuer, CLIENT, CLIENT_SECRET, PASSPHRASE, AGENTS)


@unittest.skipUnless(
    (IMAGE or (shutil.which("apache2") and MODULE.is_file())) and (RELAY_IMAGE or HAPROXY) and x509,
    "requires Apache, mod_auth_openidc, HAProxy and cryptography",
)
class ApacheGatewayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        directory = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        sockets = directory / "sockets"
        sockets.mkdir(mode=0o770)
        sockets.chmod(0o770)
        cls.sockets = sockets
        cls.backends = {}
        for agent in AGENTS[:2]:
            backend = ThreadingHTTPServer(("127.0.0.1", 0), Marker)
            backend.number, backend.requests = agent["id"], []
            cls.backends[agent["id"]] = backend
            serve(stack, backend)
            cfg = directory / f"relay-{agent['id']}.cfg"
            address = "10.0.2.2" if RELAY_IMAGE else "127.0.0.1"
            config = (
                (ROOT / "containers/socket/haproxy.cfg")
                .read_text()
                .replace("127.0.0.1:9120", f"{address}:{backend.server_port}")
            )
            if RELAY_IMAGE:
                cfg.write_text(config)
                name = f"hermes-relay-{directory.name}-{agent['id']}"
                subprocess.run(
                    [
                        "podman",
                        "run",
                        "-d",
                        "--rm",
                        "--name",
                        name,
                        "--network=slirp4netns:allow_host_loopback=true",
                        "--read-only",
                        "--cap-drop=ALL",
                        "--security-opt=no-new-privileges",
                        "-e",
                        f"HERMES_AGENT_ID={agent['id']}",
                        "-v",
                        f"{cfg}:/etc/haproxy/haproxy.cfg:ro,Z",
                        "-v",
                        f"{sockets}:/sockets:z",
                        RELAY_IMAGE,
                    ],
                    check=True,
                    stdout=subprocess.DEVNULL,
                )
                stack.callback(subprocess.run, ["podman", "rm", "-ft", "1", name], capture_output=True)
            else:
                cfg.write_text(config.replace("/sockets/", str(sockets) + "/"))
                relay = subprocess.Popen(
                    [HAPROXY, "-db", "-f", str(cfg)], env={**os.environ, "HERMES_AGENT_ID": str(agent["id"])}
                )
                stack.callback(relay.wait, 5)
                stack.callback(relay.terminate)

        if HERMES_IMAGE:
            if not (IMAGE and RELAY_IMAGE):
                raise ValueError("the real Hermes test also requires TEST_GATEWAY_IMAGE and TEST_RELAY_IMAGE")
            pod = "hermes-e2e-" + directory.name
            volume = pod + "-home"

            def podman(*cmd):
                return subprocess.run(["podman", *cmd], check=True, stdout=subprocess.DEVNULL)

            podman("volume", "create", volume)
            stack.callback(subprocess.run, ["podman", "volume", "rm", volume], capture_output=True)
            podman("pod", "create", "--name", pod, "--network=slirp4netns:allow_host_loopback=true")
            stack.callback(subprocess.run, ["podman", "pod", "rm", "-ft", "1", pod], capture_output=True)
            cls.hermes_name = pod + "-hermes"
            podman(
                "run",
                "-d",
                "--name",
                cls.hermes_name,
                "--pod",
                pod,
                "-e",
                "API_SERVER_ENABLED=true",
                "-e",
                "API_SERVER_HOST=127.0.0.1",
                "-e",
                "API_SERVER_KEY=" + "e" * 64,
                "-e",
                "HERMES_DASHBOARD=true",
                "-e",
                "HERMES_DASHBOARD_HOST=127.0.0.1",
                "-e",
                "HERMES_DASHBOARD_PORT=9120",
                "-e",
                f"HERMES_DASHBOARD_PUBLIC_URL=https://{HOST}/hermes-4",
                "-e",
                "HERMES_DASHBOARD_SESSION_TOKEN=" + REAL_AGENT["dashboard_token"],
                "-v",
                f"{volume}:/opt/data",
                HERMES_IMAGE,
                "hermes",
                "gateway",
                "run",
            )
            podman(
                "run",
                "-d",
                "--pod",
                pod,
                "--name",
                pod + "-relay",
                "--read-only",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges",
                "-e",
                "HERMES_AGENT_ID=4",
                "-v",
                f"{sockets}:/sockets:z",
                RELAY_IMAGE,
            )
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        now = datetime.datetime.now(datetime.UTC)
        issuer_host = "test-idp.example.test" if IMAGE else "localhost"
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, issuer_host)])
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(issuer_host), x509.DNSName(HOST)]), False)
            .sign(key, hashes.SHA256())
        )
        cert_file = directory / "cert.pem"
        cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_file = directory / "key.pem"
        key_file.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        )
        cls.issuer = ThreadingHTTPServer(("127.0.0.1", 0), TestIssuer)
        cls.issuer.key, cls.issuer.codes = key, {}
        cls.issuer.issuer = f"https://{issuer_host}:{cls.issuer.server_port}"
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert_file, key_file)
        cls.issuer.socket = tls.wrap_socket(cls.issuer.socket, server_side=True)
        serve(stack, cls.issuer)

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            cls.port = sock.getsockname()[1]
        if os.getenv("TEST_PLAYWRIGHT_MODULE"):
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                cls.https_port = sock.getsockname()[1]
            tls_front = subprocess.Popen(
                [
                    "socat",
                    f"OPENSSL-LISTEN:{cls.https_port},bind=127.0.0.1,fork,reuseaddr,cert={cert_file},key={key_file},verify=0",
                    f"TCP4:127.0.0.1:{cls.port}",
                ],
                start_new_session=True,
                stderr=subprocess.DEVNULL,
            )
            stack.callback(tls_front.wait, 5)
            stack.callback(os.killpg, tls_front.pid, signal.SIGTERM)
            der = key.public_key().public_bytes(
                serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
            )
            cls.spki = base64.b64encode(hashlib.sha256(der).digest()).decode()
        cls.error_log = directory / "error.log"
        policy = render_gateway(
            HOST,
            cls.issuer.issuer,
            CLIENT,
            CLIENT_SECRET,
            PASSPHRASE,
            [*AGENTS, *([REAL_AGENT] if HERMES_IMAGE else [])],
        )
        policy_path = directory / "gateway.conf"
        if IMAGE:
            policy_path.write_text(policy)
            policy_path.chmod(0o600)
            name = "hermes-gateway-test-" + directory.name
            command = [
                "podman",
                "run",
                "--rm",
                "--name",
                name,
                "--userns=keep-id:uid=33,gid=33",
                "--network=slirp4netns:allow_host_loopback=true",
                "--add-host",
                f"{issuer_host}:10.0.2.2",
                "--publish",
                f"127.0.0.1:{cls.port}:9119",
                "--volume",
                f"{policy_path}:/etc/hermes/gateway.conf:ro,Z",
                "--volume",
                f"{cert_file}:/etc/ssl/certs/ca-certificates.crt:ro,Z",
                "--volume",
                f"{sockets}:/sockets:ro,z",
                IMAGE,
            ]
            logfile = stack.enter_context(cls.error_log.open("wb"))
            process = subprocess.Popen(command, stdout=logfile, stderr=logfile)
            stack.callback(process.wait, 15)
            stack.callback(
                subprocess.run,
                ["podman", "stop", "-t", "1", name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            image = ROOT / "containers/auth"
            config = (image / "apache2.conf").read_text().replace("/etc/hermes/gateway.conf", str(policy_path))
            config = config.replace("/usr/lib/apache2/modules/mod_auth_openidc.so", str(MODULE))
            config = config.replace("Listen 9119", f"Listen 127.0.0.1:{cls.port}").replace("/srv/hermes", str(image))
            config = config.replace("/tmp/hermes-httpd.pid", str(directory / "gateway.pid"))
            config = config.replace("ErrorLog /proc/self/fd/2", f'ErrorLog "{cls.error_log}"')
            path = directory / "apache2.conf"
            path.write_text(config)
            policy = (
                policy.replace("*:9119", f"*:{cls.port}")
                .replace("/sockets/", str(sockets) + "/")
                .replace("/srv/hermes", str(image))
            )
            policy_path.write_text(f'OIDCCABundlePath "{cert_file}"\n' + policy)
            process = subprocess.Popen(["apache2", "-f", str(path), "-DFOREGROUND"])
            stack.callback(process.wait, 10)
            stack.callback(process.terminate)
        last_status = None
        for _ in range(1200 if IMAGE else 100):
            if process.poll() is not None:
                raise RuntimeError((directory / "error.log").read_text())
            try:
                status, _, _ = cls.request("/health")
                last_status = status
                if status == 200:
                    break
            except OSError:
                pass
            time.sleep(0.1)
        else:
            raise RuntimeError(f"health never became ready (last response {last_status}); " + cls.error_log.read_text())

    @classmethod
    def request(cls, path, *, method="GET", cookies=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=4)
        request_headers = {"Host": HOST, "Accept": "text/html", **(headers or {})}
        if cookies:
            request_headers["Cookie"] = "; ".join(f"{key}={value}" for key, value in cookies.items())
        try:
            conn.request(method, path, headers=request_headers)
            response = conn.getresponse()
            body = response.read()
            if cookies is not None:
                for value in response.headers.get_all("Set-Cookie", []):
                    for key, item in SimpleCookie(value).items():
                        if item.value:
                            cookies[key] = item.value
                        else:
                            cookies.pop(key, None)
            return response.status, response.headers, body
        finally:
            conn.close()

    def login(self, uuid):
        cookies = {}
        status, headers, _ = self.request("/", cookies=cookies)
        self.assertEqual(status, 302, self.error_log.read_text())
        auth = parse_qs(urlsplit(headers["Location"]).query)
        self.assertEqual(auth["redirect_uri"], [f"https://{HOST}/oidc/callback"])
        self.assertEqual(auth["code_challenge_method"], ["S256"])
        self.issuer.codes["code"] = (uuid, auth["nonce"][0], auth["code_challenge"][0])
        query = urlencode({"code": "code", "state": auth["state"][0]})
        status, _, _ = self.request("/oidc/callback?" + query, cookies=cookies)
        self.assertEqual(status, 302, self.error_log.read_text())
        return cookies

    def test_owner_routes_http_and_websocket_to_their_backend_only(self):
        alice = self.login(AGENTS[0]["owner_uuid"].upper())
        bob = self.login(AGENTS[1]["owner_uuid"])
        for agent, cookies in [(2, alice), (20, bob), (2, alice)]:
            self.assertEqual((self.sockets / f"agent-{agent}.sock").stat().st_mode & 0o777, 0o660)
            prefix = f"/hermes-{agent}"
            status, headers, _ = self.request("/", cookies=cookies)
            self.assertEqual(status, 302, self.error_log.read_text())
            self.assertEqual(urlsplit(headers["Location"]).path, prefix + "/")
            status, headers, _ = self.request("/config", cookies=cookies)
            self.assertEqual(urlsplit(headers["Location"]).path, prefix + "/config")
            self.assertEqual(status, 302)
            status, _, body = self.request(prefix + "/api/auth/me", cookies=cookies)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["display_name"], "alice" if agent == 2 else "bob")
            status, headers, body = self.request(
                prefix + "/api/status?foo=bar",
                cookies=cookies,
                headers={
                    "Authorization": "Bearer private-browser-credential",
                    "X-Hermes-Session-Token": "spoofed",
                    "X-Forwarded-Prefix": "/bad",
                    "X-Hermes-Authenticated-User": "other",
                },
            )
            self.assertEqual(status, 200, self.error_log.read_text())
            self.assertEqual(json.loads(body), agent)
            self.assertNotIn("backend", str(headers.get_all("Set-Cookie")))
            path, upstream = self.backends[agent].requests[-1]
            self.assertEqual(path, "/api/status?foo=bar")
            self.assertEqual(upstream["Host"], "127.0.0.1:9120")
            self.assertEqual(upstream["X-Forwarded-Prefix"], prefix)
            self.assertNotIn("Authorization", upstream)
            self.assertEqual(upstream["X-Hermes-Session-Token"], "a" * 64 if agent == 2 else "b" * 64)
            self.assertFalse(
                any(
                    k.lower() in ("cookie", "x-hermes-authenticated-user") or k.lower().startswith("oidc")
                    for k in upstream
                )
            )
            ws = {
                "Connection": "Upgrade",
                "Upgrade": "websocket",
                "Origin": f"https://{HOST}",
                "Sec-WebSocket-Key": "YXBhY2hlLWhlcm1lcy10ZXN0",
                "Sec-WebSocket-Version": "13",
            }
            status, headers, _ = self.request(prefix + "/api/ws", cookies=cookies, headers=ws)
            self.assertNotIn("backend", str(headers.get_all("Set-Cookie")))
            self.assertEqual(status, 101, self.error_log.read_text())
            self.assertEqual(self.backends[agent].requests[-1][0], "/api/ws")
            self.assertEqual(self.backends[agent].requests[-1][1]["Origin"], "http://127.0.0.1:9120")
            other = 20 if agent == 2 else 2
            count = len(self.backends[other].requests)
            for request_headers in [{}, ws]:
                status, _, _ = self.request(f"/hermes-{other}/api/ws", cookies=cookies, headers=request_headers)
                self.assertEqual(status, 403)
            self.assertEqual(len(self.backends[other].requests), count)

    def test_unauthorized_stopped_and_logout(self):
        unknown = self.login("00112233-0000-0000-bbbb-555555555555")
        self.assertEqual(self.request("/", cookies=unknown)[0], 403)
        self.assertEqual(self.request("/hermes-2/", cookies=unknown)[0], 403)
        stopped = self.login(AGENTS[2]["owner_uuid"])
        self.assertEqual(self.request("/hermes-3/", cookies=stopped)[0], 503)
        self.assertEqual(self.request("/hermes-2/", cookies=stopped)[0], 403)
        owner = self.login(AGENTS[0]["owner_uuid"])
        self.assertEqual(self.request("/hermes-2/", cookies=owner, headers={"Origin": "https://other.example"})[0], 403)
        stolen = owner.copy()
        status, headers, _ = self.request("/hermes-2/auth/logout", method="POST", cookies=owner)
        self.assertEqual(status, 204)
        self.assertEqual(self.request("/signed-out")[0], 200)
        status, headers, _ = self.request("/hermes-2/login", cookies=owner)
        self.assertEqual(status, 303)
        url = urlsplit(headers["Location"])
        status, headers, _ = self.request(url.path + "?" + url.query, cookies=owner)
        self.assertEqual(status, 302)
        endpoint = urlsplit(headers["Location"])
        self.assertEqual(endpoint.path, "/logout")
        self.assertEqual(self.request("/hermes-2/", cookies=stolen)[0], 302)
        self.assertIn("id_token_hint", parse_qs(endpoint.query))
        self.assertEqual(parse_qs(endpoint.query)["post_logout_redirect_uri"], [f"https://{HOST}/signed-out"])

    @unittest.skipUnless(HERMES_IMAGE, "set TEST_HERMES_IMAGE and TEST_RELAY_IMAGE to test the published upstream")
    def test_published_hermes_dashboard(self):
        cookies = self.login(REAL_AGENT["owner_uuid"])
        prefix = "/hermes-4"
        for _ in range(90):
            status, _, page = self.request(prefix + "/", cookies=cookies)
            if status == 200:
                break
            time.sleep(1)
        self.assertEqual(status, 200, self.error_log.read_text()[-1500:])
        self.assertIn(b'__HERMES_BASE_PATH__="/hermes-4"', page)
        self.assertIn(b"__HERMES_AUTH_REQUIRED__=true", page)
        asset = re.search(r'(?:src|href)="(/hermes-4/assets/[^"]+)"', page.decode())
        self.assertIsNotNone(asset)
        self.assertEqual(self.request(asset.group(1), cookies=cookies)[0], 200)
        self.assertEqual(self.request(prefix + "/api/status", cookies=cookies)[0], 200)
        self.assertEqual(self.request(prefix + "/api/auth/me", cookies=cookies)[0], 200)
        self.assertEqual(self.request("/hermes-2/api/status", cookies=cookies)[0], 403)
        status, headers, _ = self.request("/config", cookies=cookies)
        self.assertEqual((status, urlsplit(headers["Location"]).path), (302, prefix + "/config"))
        self.assertEqual(self.request(prefix + "/config", cookies=cookies)[0], 200)
        status, _, body = self.request(prefix + "/api/auth/ws-ticket", method="POST", cookies=cookies)
        self.assertEqual(status, 200, body[:100])
        ticket = json.loads(body)["ticket"]
        status, _, _ = self.request(
            prefix + "/api/ws?" + urlencode({"ticket": ticket}),
            cookies=cookies,
            headers={
                "Connection": "Upgrade",
                "Upgrade": "websocket",
                "Origin": f"https://{HOST}",
                "Sec-WebSocket-Key": base64.b64encode(os.urandom(16)).decode(),
                "Sec-WebSocket-Version": "13",
            },
        )
        self.assertEqual(status, 101)
        with ExitStack() as stack:
            http_port = node_service(stack, ThreadingHTTPServer(("127.0.0.1", 0), AppHandler))
            smtp_port = node_service(stack, socketserver.ThreadingTCPServer(("127.0.0.1", 0), SMTPHandler))
            egress = """import socket, sys, urllib.request
assert urllib.request.urlopen('http://10.0.2.2:' + sys.argv[1], timeout=3).read() == b'hermes-node-http-fixture'
with socket.create_connection(('10.0.2.2', int(sys.argv[2])), timeout=3) as sock:
    assert sock.recv(128).startswith(b'220 hermes-node-fixture')
"""
            subprocess.run(
                ["podman", "exec", self.hermes_name, "python3", "-c", egress, http_port, smtp_port], check=True
            )
        # Read-only API calls go directly to the real pod-local listener here.
        probe = """import http.client
for headers in ({}, {'X-Hermes-Session-Token':'different-agent'}):
    for method, path in [('GET','/api/sessions'),('GET','/api/auth/me'),('POST','/api/auth/ws-ticket')]:
        c = http.client.HTTPConnection('127.0.0.1', 9120)
        c.request(method, path, headers=headers)
        response = c.getresponse()
        assert response.status in (401, 403), (path, response.status)
        response.read()
        c.close()
"""
        subprocess.run(["podman", "exec", self.hermes_name, "python3", "-c", probe], check=True)

    @unittest.skipUnless(
        HERMES_IMAGE and os.getenv("TEST_PLAYWRIGHT_MODULE"), "requires a local Chromium and Playwright"
    )
    def test_upstream_browser_login_and_logout(self):
        subprocess.run(
            [
                "node",
                str(ROOT / "tests/gateway_browser.cjs"),
                os.environ["TEST_PLAYWRIGHT_MODULE"],
                HOST,
                str(self.https_port),
                urlsplit(self.issuer.issuer).hostname,
                str(self.issuer.server_port),
                self.spki,
            ],
            timeout=100,
            check=True,
        )
