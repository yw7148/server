#!/usr/bin/env python3
"""Exercise the inherited-input path with two private Unix TLS fixtures only."""
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from http.client import parse_headers
import importlib.util
import json
import os
from pathlib import Path
import signal
import socket
import stat
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
CODE = ROOT / "apps/devhub-home/prepare/serendipity/vault-sync"
ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


worker = load(CODE / "isolated.py")
fixtures = load(ROOT / "scripts/validate-serendipity-home.py")
sync = worker.sync


def credentials(folder, role):
    cert, key = folder / (role + ".crt"), folder / (role + ".pem")
    config = folder / (role + ".cnf")
    config.write_text("[req]\ndistinguished_name=dn\nx509_extensions=test\n[dn]\n[test]\n"
                      "basicConstraints=critical,CA:TRUE\nextendedKeyUsage=serverAuth\n"
                      "subjectAltName=DNS:" + worker.HOSTS[role] + "\n")
    subprocess.run(["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-config", str(config), "-subj", "/CN=" + worker.HOSTS[role], "-days", "1",
                    "-keyout", str(key), "-out", str(cert)], check=True, timeout=20,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=ENV)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(str(cert), str(key))
    return context, cert.read_text()


def check_fixture_response(raw, previous):
    """Check only the local mock's synthetic response, never a live PATCH body."""
    reply = json.loads(raw, object_pairs_hook=sync.unique_fields)
    sync.exact_object(reply, {"apiVersion", "kind", "metadata"})
    sync.require(reply["apiVersion"] == "meta.k8s.io/v1" and reply["kind"] == "PartialObjectMetadata")
    metadata = reply["metadata"]
    sync.exact_object(metadata, {"name", "namespace", "uid", "resourceVersion"})
    sync.require(all(metadata[field] == previous[field] for field in ("name", "namespace", "uid")))
    version = metadata["resourceVersion"]
    sync.require(type(version) is str and version and version != previous["resourceVersion"])


class Mock:
    def __init__(self, folder, role, context, plan, case):
        self.role, self.context, self.plan, self.case = role, context, plan, case
        self.address = str(folder / (role + ".sock"))
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(self.address)
        self.listener.listen(1)
        self.listener.settimeout(0.1)
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.requests = self.connections = 0
        self.error = False
        self.document = fixtures.empty_secret()
        if case == "conflict":
            self.document["metadata"]["resourceVersion"] += "-new"
        if case == "populated":
            self.document["data"][sync.DESTINATION_KEY] = "already-set"
        self.before = deepcopy(self.document)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.stop.set()
        self.thread.join(4)
        self.listener.close()
        if self.thread.is_alive() or self.error:
            raise AssertionError("Mock handler or cleanup failed")

    def serve(self):
        while not self.stop.is_set():
            try:
                raw, _ = self.listener.accept()
            except socket.timeout:
                continue
            self.connections += 1
            try:
                with raw:
                    raw.settimeout(3)
                    with self.context.wrap_socket(raw, server_side=True) as conn:
                        with conn.makefile("rb") as request:
                            first = request.readline(4096)
                            if not first:
                                continue
                            self.requests += 1
                            method, path, _ = first.decode("ascii").split()
                            headers = parse_headers(request)
                            status, body = self.handle(method, path, headers, request)
                            mime = sync.METADATA if self.role == "target" else "application/json"
                            if self.case == "wrong-media" and self.role == "target":
                                mime = "text/html"
                            location = "Location: https://third.test.invalid/\r\n" if status == 302 else ""
                            conn.sendall((f"HTTP/1.1 {status} fixture\r\n{location}Content-Type: {mime}\r\n"
                                          f"Connection: close\r\nContent-Length: {len(body)}\r\n\r\n").encode() + body)
            except (ssl.SSLError, ConnectionError):
                # Early rejection or a failed certificate check can close the stream before HTTP.
                continue
            except Exception:
                self.error = True
                break

    def handle(self, method, path, headers, request):
        if self.role == "source":
            sync.require(method == "GET" and path == worker.SOURCE_PATH and "Authorization" not in headers)
            if self.case == "redirect":
                return 302, b""
            bundle = fixtures.bundle_fixture(version=2 if self.case == "wrong-version" else 1)
            return 200, json.dumps(bundle).encode()
        sync.require(method == "PATCH" and path == sync.DESTINATION and headers["Accept"] == sync.METADATA)
        sync.require(headers["Content-Type"] == "application/json-patch+json")
        sync.require(headers["Authorization"] == "Bearer " + self.plan["token"])
        if self.case == "target-redirect":
            return 302, b""
        length = int(headers["Content-Length"])
        sync.require(0 < length < 8192)
        patch = json.loads(request.read(length))
        sync.require(patch == sync.make_patch(fixtures.bundle_fixture(), worker.SOURCE, self.plan["approval"]))
        try:
            self.document = fixtures.atomic_patch(self.document, patch)
        except ValueError:
            return 409, b""
        self.document["metadata"]["resourceVersion"] += "-changed"
        raw = json.dumps({"apiVersion": "meta.k8s.io/v1", "kind": "PartialObjectMetadata",
                          "metadata": self.document["metadata"]}).encode()
        check_fixture_response(raw, self.before["metadata"])
        return 200, raw


def plan_for(case, certificates):
    now = int(time.time())
    approval = deepcopy(fixtures.FIXTURE_APPROVAL)
    approval["expires_at"] = now + 120
    if case == "expired":
        approval["expires_at"] = now - 1
    if case == "missing-proof":
        del approval["verified"]["audit_and_logs"]
    expiry = now - 1 if case == "expired-token" else now + 120
    return {"binding": fixtures.fixture_binding(), "approval": approval,
            "token": fixtures.fixture_token(iat=now-2, nbf=now-2, exp=expiry),
            "source_ca": certificates["source"][1],
            "target_ca": certificates["source" if case == "shared-trust" else "target"][1]}


def prepare(folder, plan, case):
    expected = {}
    for name, data in (("plan", json.dumps(plan).encode()), ("marker", worker.MARKER)):
        path = folder / name
        with path.open("xb") as output:
            output.write(data)
        path.chmod(0o400)
        info = path.stat()
        expected[name] = [info.st_dev, info.st_ino]
    if case == "wrong-file":
        expected["marker"][1] += 1
    if case == "writable":
        (folder / "marker").chmod(0o600)
    if case == "bad-marker":
        (folder / "marker").chmod(0o600)
        (folder / "marker").write_bytes(b"different")
        (folder / "marker").chmod(0o400)
    return expected


def consume(folder):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        sync.consume_approval(fd)
    finally:
        os.close(fd)


def paths(folder, case):
    names = {name: folder / name for name in ("plan", "marker")}
    names.update({role: folder / (role + ".sock") for role in worker.HOSTS})
    if case == "swapped":
        names["source"], names["target"] = names["target"], names["source"]
    if case == "third":
        names["target"] = folder / "third.sock"
    return names


def portable_child():
    # The portable suite cannot start a dynamic system account. Test the same
    # file checks, channel binding, TLS and transaction in a clean subprocess.
    folder, identity, mapping, case = sys.argv[2:]
    handles = json.loads(mapping)
    try:
        def forbid_new_connections(event, args):
            if event in ("socket.connect", "socket.getaddrinfo", "socket.bind"):
                raise PermissionError("No dialer in the fixture worker")
        sys.addaudithook(forbid_new_connections)
        # Advance both synthetic clocks after a valid source response, before PATCH.
        offset = 0
        read = sync.read_bundle

        def after_read(*args):
            nonlocal offset
            result = read(*args)
            if case == "expires-after-get":
                offset = 121
            return result

        with patch.object(sync, "read_bundle", after_read):
            problem = worker.exercise(handles, Path(folder), os.getuid(), json.loads(identity),
                                      lambda: time.time() + offset, lambda: time.monotonic() + offset)
        print(problem or "Synthetic transfer confirmed")
        return int(problem is not None)
    finally:
        for fd in handles.values():
            os.close(fd)


def portable(folder, identities, case):
    with ExitStack() as stack:
        handles = {}
        for name, path in paths(folder, case).items():
            if name in worker.HOSTS:
                stream = stack.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
                stream.connect(str(path))
                handles[name] = stream.fileno()
            else:
                handles[name] = stack.enter_context(path.open("rb")).fileno()
        extra = [stack.enter_context((folder / "marker").open("rb")).fileno()] if case == "extra" else []
        result = subprocess.run([sys.executable, "-I", "-B", __file__, "--child", str(folder),
                                 json.dumps(identities), json.dumps(handles), case], env=ENV,
                                pass_fds=(*handles.values(), *extra), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                stdin=subprocess.DEVNULL, timeout=12, text=True)
    return result


@contextmanager
def servers(folder, certificates, plan, case):
    with ExitStack() as stack:
        endpoints = {}
        for role in (("source", "target", "third") if case == "third" else ("source", "target")):
            identity = "source" if role == "third" else role
            if case == "wrong-cert" and role == "source":
                identity = "target"
            if case == "wrong-target-cert" and role == "target":
                identity = "source"
            endpoints[role] = stack.enter_context(Mock(folder, role, certificates[identity][0], plan, case))
        yield endpoints


def unit_options(folder, name, endpoints):
    options = [
        "DynamicUser=yes", "User=" + name, "NoNewPrivileges=yes", "CapabilityBoundingSet=",
        "AmbientCapabilities=", "ProtectHome=yes", "ProtectSystem=strict", "PrivateTmp=yes",
        "PrivateNetwork=yes", "PrivateDevices=yes", "ProtectProc=invisible", "ProtectKernelTunables=yes",
        "ProtectControlGroups=yes", "ProtectKernelModules=yes", "RestrictNamespaces=yes",
        "RestrictRealtime=yes", "RestrictSUIDSGID=yes", "LockPersonality=yes", "LimitCORE=0", "UMask=0077",
        "TemporaryFileSystem=/run:ro", "BindReadOnlyPaths=" + str(folder / "code") + ":/run/check104",
        "InaccessiblePaths=-/etc/rancher -/var/lib/rancher",
        # Only I/O on existing streams is needed. No creation, dial, listener or receipt of new FDs.
        "SystemCallFilter=~socket socketpair connect bind listen accept accept4 recvmsg recvmmsg io_uring_setup @mount",
        "SystemCallErrorNumber=EPERM", "SystemCallArchitectures=native",
        "RuntimeMaxSec=20s", "TimeoutStartSec=10s", "TimeoutStopSec=4s", "Restart=no", "TasksMax=8", "MemoryMax=96M",
    ]
    sync.require(endpoints == paths(folder, "ok"))
    for role, path in endpoints.items():
        flags = "" if role in worker.HOSTS else ":read-only"
        options.append(f"OpenFile={path}:{role}{flags}")
    return options


def clean_service_result(result):
    return (result.returncode == 0 and result.stdout == b"Synthetic transfer confirmed\n"
            and result.stderr == b"")


def systemd_check(execute):
    import grp
    import pwd
    import secrets
    import shutil

    if sys.platform != "linux" or (os.geteuid() == 0) != execute:
        raise RuntimeError("Use a regular Linux account for --check-unit and the owner terminal for --systemd")
    if execute and not sys.stdin.isatty():
        raise RuntimeError("An interactive owner terminal is required")
    name = "sdtest104" + secrets.token_hex(6)
    unit = name + ".service"

    def clean():
        listing = subprocess.run(["/usr/bin/systemctl", "list-units", "--all", "--no-legend", "--no-pager", unit],
                                 capture_output=True, timeout=5, env=ENV)
        if listing.returncode or listing.stdout.strip() or Path("/run/systemd/transient", unit).exists():
            return False
        for lookup in (pwd.getpwnam, grp.getgrnam):
            try:
                lookup(name)
                return False
            except KeyError:
                pass
        return True

    def interrupt(*_):
        raise InterruptedError()

    if execute:
        parent = os.lstat("/run")
        sync.require(stat.S_ISDIR(parent.st_mode) and parent.st_uid == 0 and not parent.st_mode & 0o022)
        sync.require(clean())
        for sig in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
            signal.signal(sig, interrupt)
    os.umask(0o077)
    test = TemporaryDirectory(dir="/run" if execute else "/tmp", prefix=name + "-")
    folder = Path(test.name)
    started = False
    try:
        options = unit_options(folder, name, paths(folder, "ok"))
        unitfile = folder / unit
        unitfile.write_text("[Service]\nType=exec\n" + "\n".join(options) +
                            "\nExecStart=/usr/bin/python3 -I -B /run/check104/isolated.py\n")
        result = subprocess.run(["/usr/bin/systemd-analyze", "verify", "--man=no", "--generators=no", str(unitfile)],
                                capture_output=True, timeout=15, env=ENV)
        if result.returncode or unit.encode() in result.stderr:
            raise RuntimeError("unit syntax")
        print("PASS systemd unit syntax", flush=True)
        if not execute:
            return
        code = folder / "code"
        code.mkdir()
        for filename in ("sync.py", "isolated.py"):
            shutil.copyfile(CODE / filename, code / filename)
            (code / filename).chmod(0o444)
        code.chmod(0o555)
        certs = {role: credentials(folder, role) for role in worker.HOSTS}
        plan = plan_for("ok", certs)
        identities = prepare(folder, plan, "ok")
        consume(folder)
        # The unit gets a read-only code mount and four named descriptors.
        # No path to the operator's home is mounted and no secret is an argument.
        cmd = ["/usr/bin/systemd-run", "--system", "--quiet", "--no-ask-password", "--pipe", "--collect",
               "--unit=" + unit, "--service-type=exec"] + ["--property=" + option for option in options]
        cmd += ["/usr/bin/python3", "-I", "-B", "/run/check104/isolated.py", str(folder), json.dumps(identities)]
        with servers(folder, certs, plan, "ok") as endpoints:
            started = True
            result = subprocess.run(cmd, env=ENV, stdin=subprocess.DEVNULL, timeout=38, capture_output=True)
        if not clean_service_result(result):
            # Only a fixed category and counts are safe to report.
            category = {b"Synthetic isolation check blocked": "sandbox",
                        b"Sync blocked: local approval or credential precondition failed": "preflight",
                        b"Sync blocked: the approved source or run window could not be verified": "source",
                        b"Sync unconfirmed: close this run and verify destination metadata": "target"}
            stage = "unexpected stderr" if result.stderr else category.get(result.stdout.rstrip(b"\r\n"), "unit startup or output")
            print("FAIL", stage,
                  "exit", result.returncode, "requests", [s.requests for s in endpoints.values()])
            raise RuntimeError("synthetic service")
        sync.require([s.requests for s in endpoints.values()] == [1, 1])
        sync.require([s.connections for s in endpoints.values()] == [1, 1])
        sync.require(endpoints["target"].document["data"][sync.DESTINATION_KEY] == fixtures.FIXTURE_ENCODED)
        print("PASS dynamic account, synthetic TLS GET=1 PATCH=1 new sockets denied", flush=True)
    finally:
        if execute:
            for sig in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
                signal.signal(sig, signal.SIG_IGN)
        try:
            if started and not clean():
                subprocess.run(["/usr/bin/systemctl", "--no-ask-password", "stop", unit],
                               capture_output=True, timeout=8, env=ENV)
        finally:
            test.cleanup()
        if started:
            for _ in range(30):
                if clean():
                    break
                time.sleep(0.1)
        sync.require(not folder.exists() and (not started or clean()))
        print("PASS cleanup", flush=True)


class IsolatedTransfer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as directory:
            cls.certificates = {name: credentials(Path(directory), name) for name in worker.HOSTS}

    def run_case(self, case, expected, counts):
        with TemporaryDirectory(dir="/tmp", prefix="sd104-") as directory:
            folder = Path(directory)
            plan = plan_for(case, self.certificates)
            identities = prepare(folder, plan, case)
            consume(folder)
            with self.assertRaises(FileExistsError):
                consume(folder)
            with servers(folder, self.certificates, plan, case) as endpoints:
                result = portable(folder, identities, case)
            self.assertEqual(result.returncode, int(expected != "Synthetic transfer confirmed"))
            self.assertTrue(result.stdout.strip() == expected and not result.stderr, "Unexpected child output")
            self.assertEqual(tuple(endpoints[k].requests if k in endpoints else 0
                                   for k in ("source", "target", "third")), counts)
            self.assertTrue(all(server.connections <= 1 for server in endpoints.values()))
            target = endpoints["target"]
            if case in ("ok", "wrong-media"):
                self.assertTrue(target.document["data"][sync.DESTINATION_KEY] == fixtures.FIXTURE_ENCODED)
            else:
                self.assertTrue(target.before == target.document)
        self.assertFalse(folder.exists())

    def test_real_tls_to_two_distinct_local_mocks(self):
        self.run_case("ok", "Synthetic transfer confirmed", (1, 1, 0))

    def test_service_requires_only_the_fixed_success_line_and_empty_stderr(self):
        line = b"Synthetic transfer confirmed\n"
        self.assertTrue(clean_service_result(subprocess.CompletedProcess([], 0, line, b"")))
        for status, out, err in [(1, line, b""), (0, line, b"warning"), (0, line, b"\n"),
                                 (0, b"extra\n" + line, b""), (0, line + b"\n", b""), (0, b"", b"")]:
            self.assertFalse(clean_service_result(subprocess.CompletedProcess([], status, out, err)))

    def test_mock_rejects_full_objects_and_unexpected_metadata_even_with_json_headers(self):
        original = fixtures.empty_secret()["metadata"]
        updated = {**original, "resourceVersion": "next"}
        response = {"apiVersion": "meta.k8s.io/v1", "kind": "PartialObjectMetadata", "metadata": updated}
        check_fixture_response(json.dumps(response), original)
        for change in ({"data": {}}, {"stringData": {}}, {"kind": "Secret"}, {"apiVersion": "v1"},
                       {"metadata": original}, {"metadata": {**updated, "uid": "different"}},
                       {"metadata": {**updated, "annotations": {"example": "fixture"}}}):
            with self.assertRaises(ValueError):
                check_fixture_response(json.dumps({**response, **change}), original)

    def test_preflight_denials_send_no_requests(self):
        for case in ("third", "swapped", "wrong-file", "writable", "bad-marker", "extra", "expired",
                     "expired-token", "missing-proof", "shared-trust"):
            with self.subTest(case=case):
                self.run_case(case, "Sync blocked: local approval or credential precondition failed", (0, 0, 0))

    def test_wrong_peer_and_unapproved_responses_never_patch(self):
        for case, requests in (("wrong-cert", 0), ("redirect", 1), ("wrong-version", 1), ("expires-after-get", 1)):
            with self.subTest(case=case):
                self.run_case(case, "Sync blocked: the approved source or run window could not be verified", (requests, 0, 0))

    def test_conflict_and_ambiguous_result_stop_without_retry(self):
        for case in ("conflict", "populated", "wrong-media", "target-redirect", "wrong-target-cert"):
            with self.subTest(case=case):
                wanted = 0 if case == "wrong-target-cert" else 1
                self.run_case(case, "Sync unconfirmed: close this run and verify destination metadata", (1, wanted, 0))

    def test_launcher_rejects_other_endpoints_before_start(self):
        folder = Path("/run/sdtest104-synthetic")
        options = unit_options(folder, "sdtest104", paths(folder, "ok"))
        self.assertIn("DynamicUser=yes", options)
        self.assertIn("PrivateNetwork=yes", options)
        self.assertIn("ProtectHome=yes", options)
        self.assertIn("NoNewPrivileges=yes", options)
        self.assertIn("Restart=no", options)
        self.assertEqual(sum(value.startswith("OpenFile=") for value in options), 4)
        self.assertFalse(any("third" in value for value in options))
        for case in ("third", "swapped"):
            with self.assertRaises(ValueError):
                unit_options(folder, "sdtest104", paths(folder, case))

    def test_descriptor_names_are_exact(self):
        env = {"LISTEN_PID": str(os.getpid()), "LISTEN_FDS": "4", "LISTEN_FDNAMES": "source:target:marker:plan"}
        self.assertEqual(worker.inherited(env), {"source": 3, "target": 4, "marker": 5, "plan": 6})
        for change in ({"LISTEN_PID": "0"}, {"LISTEN_FDS": "5"}, {"LISTEN_FDNAMES": "source:source:marker:plan"},
                       {"LISTEN_FDNAMES": "marker:plan:target:other"}):
            with self.assertRaises(ValueError):
                worker.inherited({**env, **change})


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        sys.exit(portable_child())
    if sys.argv[1:] in (["--check-unit"], ["--systemd"]):
        try:
            systemd_check(sys.argv[1] == "--systemd")
        except (Exception, KeyboardInterrupt) as error:
            print("STOP synthetic check", type(error).__name__)
            sys.exit(1)
    else:
        unittest.main()
