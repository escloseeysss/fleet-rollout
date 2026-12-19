"""Run real Ansible tasks against loopback hosts with a miniature supervisor."""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != "/restart":
            self.send_error(404)
            return
        host = self.server
        host.version = (host.root / "current").read_text()
        host.restarts.append(host.version)
        self.send_response(204)
        self.end_headers()

    def do_GET(self):
        if self.path != "/ready":
            self.send_error(404)
            return
        host = self.server
        ready = host.version != "broken"
        version = "stale" if host.version == "v3" and host.name == "node2" else host.version
        self.send_response(200 if ready else 503)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"ready": ready, "version": version}).encode())


def create_host(root, name, stack):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    stack.callback(server.server_close)
    server.name = name
    server.root = root / name
    server.restarts = []
    server.version = "v1"
    releases = server.root / "releases"
    releases.mkdir(parents=True)
    (releases / "v1").write_text("v1")
    (releases / "v1").chmod(0o555)
    (server.root / "current").symlink_to(releases / "v1")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stack.callback(server.shutdown)
    return server


def drill(root, hosts):
    inventory = root / "inventory.yml"
    inventory.write_text(json.dumps({"fleet": {
        "vars": {
            "ansible_connection": "local",
            "ansible_python_interpreter": sys.executable,
            "ansible_become": False,
            "release_unit": "demo.service",
            "release_test_mode": True,
            "release_retries": 1,
            "release_delay": 0,
        },
        "hosts": {h.name: {"release_root": str(h.root), "release_port": h.server_port}
                  for h in hosts},
    }}))
    artifact = root / "service"
    env = dict(
        os.environ,
        ANSIBLE_HOME=str(root / "ansible"),
        ANSIBLE_REMOTE_TMP=str(root / "remote"),
        ANSIBLE_NOCOLOR="1",
        ANSIBLE_STDOUT_CALLBACK="default",
        ANSIBLE_CONFIG=str(Path("ansible.cfg").resolve()),
    )

    def run(label, version, expected, *, failure=None, payload=None, digest=None, locked=None):
        print(f"Testing {label} ...", flush=True)
        artifact.write_text(payload or version)
        params = {
            "release_file": str(artifact),
            "release_id": version,
            "release_sha256": digest or hashlib.sha256(artifact.read_bytes()).hexdigest(),
        }
        proc = subprocess.run(
            ["ansible-playbook", "-i", str(inventory), "deploy.yml", "-e", json.dumps(params)],
            env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180,
        )
        try:
            if failure:
                assert proc.returncode != 0 and failure in proc.stdout
            else:
                assert proc.returncode == 0
            assert [(h.root / "current").resolve().name for h in hosts] == expected
            assert [h.version for h in hosts] == expected
            assert all((h.root / ".rollout.lock").exists() == (h is locked) for h in hosts)
        except AssertionError:
            print(proc.stdout)
            print("Restart history:", [h.restarts for h in hosts])
            raise
        return proc.stdout

    run("incorrect SHA-256", "v2", ["v1"] * 4, failure="failed_when_result", digest="0" * 64)
    assert all(not (h.root / "releases/v2").exists() for h in hosts)

    run("unsafe version", "../v2", ["v1"] * 4, failure="Assertion failed")
    assert not (hosts[0].root / "v2").exists()

    lock = hosts[0].root / ".rollout.lock"
    lock.mkdir()
    run("competing rollout", "v2", ["v1"] * 4, failure="Batch aborted", locked=hosts[0])
    assert all(not (h.root / "releases/v2").exists() for h in hosts)
    lock.rmdir()

    run("canary and batches", "v2", ["v2"] * 4)
    assert all(h.restarts == ["v2"] for h in hosts)
    result = run("idempotent replay", "v2", ["v2"] * 4)
    assert len(re.findall(r"changed=0\s", result)) == 4, result
    assert all(h.restarts == ["v2"] for h in hosts)

    run("immutable version", "v2", ["v2"] * 4, failure="Batch aborted", payload="tampered")
    assert all((h.root / "releases/v2").read_text() == "v2" for h in hosts)

    run("HTTP 503 on canary", "broken", ["v2"] * 4, failure="Batch aborted")
    assert hosts[0].restarts == ["v2", "broken", "v2"]
    assert all(not (h.root / "releases/broken").exists() for h in hosts[1:])

    run("wrong version on one peer", "v3", ["v3", "v2", "v2", "v2"], failure="Batch aborted")
    assert all(h.restarts == ["v2", "v3", "v2"] for h in hosts[1:3])
    assert not (hosts[3].root / "releases/v3").exists()
    print("PASS   Canary retained, both peers restored, final batch untouched.")


if __name__ == "__main__":
    if not __debug__:
        sys.exit("Run the drill with Python assertions enabled")
    with tempfile.TemporaryDirectory(prefix="rollout-") as tmp, ExitStack() as stack:
        root = Path(tmp).resolve()
        drill(root, [create_host(root, f"node{i}", stack) for i in range(4)])
