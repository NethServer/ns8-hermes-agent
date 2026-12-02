"""TLS and sign-in fixtures for the fresh, disposable node in kickstart.robot."""

import argparse
import base64
import hashlib
import http.cookiejar
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path


def run(cmd, **kwargs):
    return subprocess.run(cmd, check=True, **kwargs)


def action(module, name, data):
    run(
        ["api-cli", "run", f"module/{module}/{name}", "--data", "-"],
        input=json.dumps(data).encode(),
        stdout=subprocess.DEVNULL,
    )


def trust_paths(name):
    if shutil.which("update-ca-trust"):
        return Path("/etc/pki/ca-trust/source/anchors") / (name + ".crt"), ["update-ca-trust", "extract"]
    return Path("/usr/local/share/ca-certificates") / (name + ".crt"), ["update-ca-certificates"]


def install(args):
    # Only the test CA's public half is shared with the rootless gateway.
    # The CA and leaf private keys never leave this root-owned test directory.
    os.chdir(args.work)
    os.umask(0o077)
    openssl = ["openssl", "req", "-new", "-nodes", "-newkey", "rsa:2048"]
    run(
        [
            *openssl,
            "-x509",
            "-days",
            "1",
            "-subj",
            "/CN=Hermes fixture CA",
            "-addext",
            "basicConstraints=critical,CA:TRUE",
            "-keyout",
            "ca.key",
            "-out",
            "ca.crt",
        ],
        stderr=subprocess.DEVNULL,
    )
    run(
        [*openssl, "-subj", f"/CN={args.host}", "-keyout", "server.key", "-out", "server.csr"],
        stderr=subprocess.DEVNULL,
    )
    Path("ext.cnf").write_text(f"subjectAltName=DNS:{args.host},DNS:{args.idp}\nextendedKeyUsage=serverAuth\n")
    run(
        [
            "openssl",
            "x509",
            "-req",
            "-in",
            "server.csr",
            "-CA",
            "ca.crt",
            "-CAkey",
            "ca.key",
            "-CAcreateserial",
            "-days",
            "1",
            "-extfile",
            "ext.cnf",
            "-out",
            "server.crt",
        ],
        stderr=subprocess.DEVNULL,
    )
    anchor, update = trust_paths(args.work.name)
    with anchor.open("xb") as file:
        file.write(Path("ca.crt").read_bytes())
    anchor.chmod(0o644)
    run(update, stdout=subprocess.DEVNULL)
    action(
        args.traefik,
        "upload-certificate",
        {
            "certFile": base64.b64encode(Path("server.crt").read_bytes()).decode(),
            "keyFile": base64.b64encode(Path("server.key").read_bytes()).decode(),
        },
    )
    # Chromium pins this isolated fixture's leaf public key. All other TLS checks retain their defaults.
    pub = subprocess.check_output(["openssl", "x509", "-in", "server.crt", "-pubkey", "-noout"])
    der = subprocess.check_output(["openssl", "pkey", "-pubin", "-outform", "DER"], input=pub)
    print(base64.b64encode(hashlib.sha256(der).digest()).decode())


def cleanup(args):
    if not (args.work / "ca.crt").exists():
        return
    anchor, update = trust_paths(args.work.name)
    if anchor.exists() and anchor.read_bytes() == (args.work / "ca.crt").read_bytes():
        anchor.unlink()
        run(update, stdout=subprocess.DEVNULL)
    action(args.traefik, "delete-certificate", {"type": "custom", "path": f"custom_certificates/{args.host}.crt"})


class LoginForm(HTMLParser):
    action = ""

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "form" and values.get("id") == "kc-form-login":
            self.action = values["action"]


def verify(args):
    # Resolve only the two fixture FQDNs in this process. TLS SNI and the CA check stay active.
    lookup = socket.getaddrinfo
    socket.getaddrinfo = lambda host, *a, **k: lookup("127.0.0.1" if host in (args.host, args.idp) else host, *a, **k)
    context = ssl.create_default_context(cafile=args.work / "ca.crt")
    jar = http.cookiejar.MozillaCookieJar(str(args.work / (args.user + ".cookies")))
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=context),
        urllib.request.HTTPCookieProcessor(jar),
    )
    base = f"https://{args.host}"

    def open_path(path, data=None):
        request = urllib.request.Request(urllib.parse.urljoin(base, path), data=data, headers={"Accept": "text/html"})
        try:
            return opener.open(request, timeout=15)
        except urllib.error.HTTPError as error:
            return error

    if args.command == "recheck":
        jar.load(ignore_discard=True)
        for cookie in list(jar):
            if cookie.domain.lstrip(".") != args.host:
                jar.clear(cookie.domain, cookie.path, cookie.name)
        response = open_path(f"/hermes-{args.other}/api/status")
        assert response.status == 403 or urllib.parse.urlsplit(response.url).hostname == args.idp, response.status
        return
    response = open_path("/")
    assert urllib.parse.urlsplit(response.url).hostname == args.idp, response.status
    form = LoginForm()
    form.feed(response.read().decode())
    assert urllib.parse.urlsplit(form.action).hostname == args.idp, "Missing Keycloak login form"
    response = open_path(
        form.action, urllib.parse.urlencode({"username": args.user, "password": args.password}).encode()
    )
    if not args.agent:
        assert response.status == 403, response.status
        return
    prefix = f"/hermes-{args.agent}"
    assert response.status == 200 and urllib.parse.urlsplit(response.url).path == prefix + "/", response.status
    html = response.read().decode()
    assert f'__HERMES_BASE_PATH__="{prefix}"' in html and f"{prefix}/assets/" in html
    assert "__HERMES_AUTH_REQUIRED__=true" in html
    identity = json.load(open_path(prefix + "/api/auth/me"))
    assert identity["display_name"] == args.user, identity["display_name"]
    assert open_path(f"/hermes-{args.other}/api/status").status == 403
    # Exercise the actual Hermes gate and its one-use browser WebSocket ticket.
    ticket = json.load(open_path(prefix + "/api/auth/ws-ticket", data=b""))["ticket"]
    req = urllib.request.Request(base + prefix + "/api/ws")
    jar.add_cookie_header(req)
    key = base64.b64encode(os.urandom(16)).decode()
    with socket.create_connection(("127.0.0.1", 443), timeout=10) as raw:
        with context.wrap_socket(raw, server_hostname=args.host) as ws:
            path = prefix + "/api/ws?" + urllib.parse.urlencode({"ticket": ticket})
            ws.sendall(
                (
                    f"GET {path} HTTP/1.1\r\nHost: {args.host}\r\nOrigin: {base}\r\n"
                    f"Cookie: {req.get_header('Cookie')}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                    f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
                ).encode()
            )
            assert ws.makefile("rb").readline().startswith(b"HTTP/1.1 101"), "Hermes WebSocket upgrade failed"
    if args.command == "logout":
        old = http.cookiejar.CookieJar()
        for cookie in jar:
            if cookie.domain.lstrip(".") == args.host:
                old.set_cookie(cookie)
        assert open_path(prefix + "/auth/logout", data=b"").status == 204
        signed_out = open_path(prefix + "/login")
        assert urllib.parse.urlsplit(signed_out.url).path == "/signed-out", "IdP logout did not return to Hermes"
        login = open_path("/")
        form = LoginForm()
        form.feed(login.read().decode())
        assert urllib.parse.urlsplit(form.action).hostname == args.idp, "IdP did not prompt after sign-out"
        jar.clear()
        for cookie in old:
            jar.set_cookie(cookie)
        assert urllib.parse.urlsplit(open_path(prefix + "/").url).hostname == args.idp or not any(
            cookie.name == "__Host-hermes-session" for cookie in jar
        ), "Old dashboard session survived logout"
    else:
        jar.save(ignore_discard=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["install", "cleanup", "verify", "recheck", "logout"])
    parser.add_argument("work", type=Path)
    parser.add_argument("module")
    parser.add_argument("host")
    parser.add_argument("idp")
    parser.add_argument("--traefik", default="traefik1")
    parser.add_argument("--user")
    parser.add_argument("--agent", type=int)
    parser.add_argument("--other", type=int)
    parser.add_argument("--password-stdin", action="store_true")
    args = parser.parse_args()
    args.password = sys.stdin.readline().rstrip("\n") if args.password_stdin else ""
    if args.command in ("install", "cleanup"):
        {"install": install, "cleanup": cleanup}[args.command](args)
    else:
        verify(args)
