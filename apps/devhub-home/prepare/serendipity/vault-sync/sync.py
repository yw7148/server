"""Initialize one empty Kubernetes Secret data entry from the approved OCI version."""

import base64
from contextlib import contextmanager
from email.message import Message
import errno
from http.client import HTTPConnection, HTTPResponse
import io
from ipaddress import IPv4Address, IPv4Network
import json
import logging
import os
import pwd
import re
import resource
import select
import signal
import socket
import ssl
import stat
import sys
import time
from uuid import UUID


NAMESPACE = "devhub"
SECRET = "devhub-serendipity"
ACCOUNT = "devhub-serendipity-vault-sync"
DESTINATION = f"/api/v1/namespaces/{NAMESPACE}/secrets/{SECRET}"
DESTINATION_KEY = "SERENDIPITY_OPENAI_SERVICE_KEY"
METADATA = "application/json;as=PartialObjectMetadata;g=meta.k8s.io;v=v1"
REGION = "ap-chuncheon-1"
OCI_HOST = f"secrets.vaults.{REGION}.oci.oraclecloud.com"
KUBE_HOST = "kubernetes.default.svc"
SOURCE_VERSION = 1
MAX_TOKEN_LIFETIME = 600
MIN_RUN_WINDOW = 30
CONTROL = ".serendipity-vault-sync"
PROOFS = {"dedicated_oci_identity", "effective_rbac", "audit_and_logs", "admission_excluded", "patch_metadata_response"}
PRIVATE = tuple(IPv4Network(block) for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def require(ok):
    if not ok:
        raise ValueError("Sync precondition failed")


def locked_environment(environ, isolated):
    require(isolated and set(environ) <= {"PATH", "LC_ALL"})


def relative_path(path):
    parts = path.split("/")
    require(all(part not in ("", ".", "..") for part in parts))
    return parts


@contextmanager
def directory(start, parts, owners, *, private=False):
    fd = os.dup(start)
    try:
        for part in parts:
            new = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = new
            info = os.fstat(fd)
            require(info.st_uid in owners and not info.st_mode & (0o077 if private else 0o022))
        yield fd
    finally:
        os.close(fd)


@contextmanager
def owner_home(uid, path):
    require(path.startswith("/") and not path.startswith("//"))
    root = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        with directory(root, relative_path(path[1:]), {0, uid}) as fd:
            require(os.fstat(fd).st_uid == uid)
            yield fd
    finally:
        os.close(root)


def read_regular(directory_fd, name, uid, limit):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
    with os.fdopen(fd, "rb") as file:
        return read_checked(file, uid, limit)


def read_checked(file, uid, limit):
    info = os.fstat(file.fileno())
    require(stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) in (0o400, 0o600) and 0 < info.st_size <= limit)
    data = file.read(limit + 1)
    end = os.fstat(file.fileno())
    require(len(data) == info.st_size and end.st_mtime_ns == info.st_mtime_ns and end.st_ctime_ns == info.st_ctime_ns)
    return data


def unique_fields(entries):
    fields = dict(entries)
    require(len(fields) == len(entries))
    return fields


def exact_object(document, fields):
    require(type(document) is dict and document.keys() == fields)


def validate_binding(binding, uid, hostname):
    exact_object(binding, {"hostname", "uid", "key_path", "tenancy", "user", "fingerprint", "source"})
    require(type(binding["uid"]) is int and binding["uid"] == uid and binding["hostname"] == hostname)
    require(re.fullmatch(r"ocid1\.vaultsecret\.oc1\.ap-chuncheon-1\.[a-z0-9]{16,128}", binding["source"]))
    for name in ("tenancy", "user"):
        require(re.fullmatch(fr"ocid1\.{name}\.oc1\.\.[a-z0-9]{{16,128}}", binding[name]))
    require(re.fullmatch(r"(?:[a-f0-9]{2}:){15}[a-f0-9]{2}", binding["fingerprint"]))
    key = relative_path(binding["key_path"])
    require(len(key) > 1 and key[0] != CONTROL)
    return key


def validate_approval(approval, now):
    exact_object(approval, {"uid", "resource_version", "api_ip", "api_port", "oci_ip", "token_issuer",
                            "token_audience", "service_account_uid", "expires_at", "verified"})
    for name in ("uid", "service_account_uid"):
        require(str(UUID(approval[name])) == approval[name])
    require(re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", approval["resource_version"]))
    require(approval["resource_version"] != "APPROVAL_REQUIRED")
    require(type(approval["api_ip"]) is str and type(approval["oci_ip"]) is str)
    address = IPv4Address(approval["api_ip"])
    require(any(address in block for block in PRIVATE))
    oci_address = IPv4Address(approval["oci_ip"])
    require(oci_address.is_global and not (oci_address.is_multicast or oci_address.is_reserved))
    require(type(approval["api_port"]) is int and approval["api_port"] in (443, 6443))
    for name in ("token_issuer", "token_audience"):
        require(re.fullmatch(r"[!-~]{1,512}", approval[name]))
    exact_object(approval["verified"], PROOFS)
    require(all(value is True for value in approval["verified"].values()))
    expiry = approval["expires_at"]
    require(type(expiry) is int and MIN_RUN_WINDOW <= expiry - now <= MAX_TOKEN_LIFETIME)


def check_token(token, approval, now):
    # This is a local scope and lifetime check. The TLS-authenticated API verifies the signature.
    require(re.fullmatch(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){2}", token))
    encoded = token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)),
                        object_pairs_hook=unique_fields)
    require(claims["sub"] == f"system:serviceaccount:{NAMESPACE}:{ACCOUNT}")
    require(claims["iss"] == approval["token_issuer"] and claims["aud"] == [approval["token_audience"]])
    issued, valid_from, expires = (claims[key] for key in ("iat", "nbf", "exp"))
    require(all(type(value) is int for value in (issued, valid_from, expires)))
    require(issued <= valid_from <= now and MIN_RUN_WINDOW <= expires - now and expires - issued <= MAX_TOKEN_LIFETIME)
    identity = claims["kubernetes.io"]
    require(identity["namespace"] == NAMESPACE
            and identity["serviceaccount"] == {"name": ACCOUNT, "uid": approval["service_account_uid"]})
    return expires


def consume_approval(fd):
    marker = os.open("consumed", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    try:
        os.fsync(marker)
        os.fsync(fd)
    finally:
        os.close(marker)


class Deadline:
    """A single budget anchored before local preparation."""

    def __init__(self, clock=time.time, ticks=time.monotonic):
        self.clock, self.ticks = clock, ticks
        self.started_tick, self.started_utc = ticks(), clock()
        self.tick, self.utc = self.started_tick, self.started_utc
        self.expiry = float("inf")
        self.stopped = False

    def limit(self, expiry):
        self.expiry = min(self.expiry, expiry)
        self.remaining()

    def remaining(self, until=float("inf")):
        tick, utc = self.ticks(), self.clock()
        elapsed = tick - self.started_tick
        end = self.started_tick + (self.expiry - self.started_utc)
        remaining = min(self.expiry - utc, end - tick, until - tick)
        if (self.stopped or utc < self.utc or tick < self.tick
                or abs((utc - self.started_utc) - elapsed) > 1
                or not remaining > 0):
            self.stopped = True
            raise TimeoutError("Sync deadline closed")
        self.tick, self.utc = tick, utc
        return remaining

    def phase(self):
        self.remaining()
        return self.tick + 10

    def wait(self, sock, *, reading, until):
        wait = self.remaining(until)
        ready_read, ready_write, _ = select.select([sock] if reading else [],
                                                  [] if reading else [sock], [], wait)
        if not (ready_read or ready_write):
            self.stopped = True
            raise TimeoutError("Sync network wait closed")
        self.remaining(until)

    def tls_io(self, sock, operation, *args, until):
        while True:
            self.remaining(until)
            try:
                result = operation(*args)
            except ssl.SSLWantReadError:
                self.wait(sock, reading=True, until=until)
            except ssl.SSLWantWriteError:
                self.wait(sock, reading=False, until=until)
            else:
                self.remaining(until)
                return result


class ReplyInput(io.RawIOBase):
    def __init__(self, connection):
        super().__init__()
        self.connection = connection

    def readable(self):
        return True

    def readinto(self, buffer):
        connection = self.connection
        return connection.deadline.tls_io(connection.sock, connection.sock.recv_into, buffer,
                                          until=connection.deadline.phase())


class DeadlineConnection(HTTPConnection):
    """One pinned IPv4 TLS connection, with no library redirects or retries."""

    def __init__(self, hostname, ip, port, tls, deadline):
        super().__init__(hostname, port=port)
        self.address = (ip, port)
        self.tls = tls
        self.deadline = deadline

    def connect(self):
        deadline = self.deadline
        until = deadline.phase()
        raw = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            raw.setblocking(False)
            deadline.remaining(until)
            status = raw.connect_ex(self.address)
            deadline.remaining(until)
            if status in (errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EINTR, errno.EALREADY):
                deadline.wait(raw, reading=False, until=until)
                status = raw.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
            if status:
                raise OSError("Sync TCP connect failed")
            deadline.remaining(until)
            self.start_tls(raw)
        except BaseException:
            self.close()
            raw.close()
            raise

    def start_tls(self, raw):
        until = self.deadline.phase()
        self.sock = self.tls.wrap_socket(raw, server_hostname=self.host, do_handshake_on_connect=False)
        self.deadline.tls_io(self.sock, self.sock.do_handshake, until=until)

    def send(self, data):
        if self.sock is None:
            self.connect()
        until = self.deadline.phase()
        view = memoryview(data)
        while view:
            count = self.deadline.tls_io(self.sock, self.sock.send, view, until=until)
            require(count > 0)
            view = view[count:]

    def makefile(self, mode):
        require(mode == "rb")
        # Avoid application-level read-ahead past response headers.
        return io.BufferedReader(ReplyInput(self), buffer_size=1)

    @contextmanager
    def response(self, method):
        self.deadline.remaining()
        # Keep the TLS socket open until the caller is done with the response.
        with HTTPResponse(self, method=method) as response:
            response.begin()
            self.deadline.remaining()
            yield response


def bundle_content(binding, approval, private_key, deadline):
    import oci
    from oci._vendor.requests import Request

    path = f"/20190301/secretbundles/{binding['source']}?versionNumber={SOURCE_VERSION}"
    signer = oci.signer.Signer(binding["tenancy"], binding["user"], binding["fingerprint"],
                              private_key_file_location=None, private_key_content=private_key)
    deadline.remaining()
    # The SDK prepares the signature only. The guarded transport makes the only HTTP attempt.
    signed = Request("GET", f"https://{OCI_HOST}{path}", headers={"Accept": "application/json"},
                     auth=signer).prepare()
    deadline.remaining()
    tls = ssl.create_default_context()
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    connection = DeadlineConnection(OCI_HOST, approval["oci_ip"], 443, tls, deadline)
    return read_bundle(connection, path, signed.headers, deadline)


def read_bundle(connection, path, headers, deadline):
    try:
        deadline.remaining()
        connection.request("GET", path, headers=headers)
        with connection.response("GET") as response:
            require(response.status == 200)
            length = response.length
            require(length is None or 0 < length <= 65536)
            raw = response.read(65537)
            deadline.remaining()
            require(len(raw) <= 65536 and (length is None or len(raw) == length))
            bundle = json.loads(raw, object_pairs_hook=unique_fields)
            deadline.remaining()
            return bundle
    finally:
        connection.close()


def make_patch(bundle, source, approval):
    require(bundle["secretId"] == source and type(bundle["versionNumber"]) is int
            and bundle["versionNumber"] == SOURCE_VERSION
            and isinstance(bundle["stages"], list) and "CURRENT" in bundle["stages"])
    content = bundle["secretBundleContent"]["content"]
    require(bundle["secretBundleContent"]["contentType"] == "BASE64"
            and isinstance(content, str) and len(content) <= 4096)
    decoded = base64.b64decode(content, validate=True)
    require(re.fullmatch(rb"sk-(?!admin-)[A-Za-z0-9_-]{20,}", decoded))
    return [
        {"op": "test", "path": "/metadata/name", "value": SECRET},
        {"op": "test", "path": "/metadata/namespace", "value": NAMESPACE},
        {"op": "test", "path": "/metadata/uid", "value": approval["uid"]},
        {"op": "test", "path": "/metadata/resourceVersion", "value": approval["resource_version"]},
        {"op": "test", "path": "/type", "value": "Opaque"},
        {"op": "test", "path": "/data", "value": {DESTINATION_KEY: ""}},
        {"op": "replace", "path": f"/data/{DESTINATION_KEY}", "value": base64.b64encode(decoded).decode("ascii")},
    ]


def metadata_response(content_type):
    message = Message()
    message["Content-Type"] = content_type or ""
    media, *params = message.get_params() or [("", "")]
    if media[0] != "application/json":
        return False
    if not params:
        # Kubernetes can return bare JSON even after transforming to PartialObjectMetadata.
        # The run proof must cover this exact PATCH negotiation. The body is never read.
        return True
    return len(params) == 3 and dict(params) == {
        "as": "PartialObjectMetadata", "g": "meta.k8s.io", "v": "v1",
    }


def patch_secret(approval, tls, token, patch, deadline):
    connection = DeadlineConnection(KUBE_HOST, approval["api_ip"], approval["api_port"], tls, deadline)
    send_patch(connection, token, patch, deadline)


def send_patch(connection, token, patch, deadline):
    try:
        body = json.dumps(patch).encode("ascii")
        deadline.remaining()
        connection.request("PATCH", DESTINATION, body=body, headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json-patch+json",
            "Accept": METADATA,
        })
        with connection.response("PATCH") as response:
            require(response.status == 200 and metadata_response(response.getheader("Content-Type")))
            # Do not read or emit any response body, including on errors.
        deadline.remaining()
    finally:
        connection.close()


def sync_once(home, uid, hostname, run_id, fetch=bundle_content, write=patch_secret, clock=time.time, ticks=time.monotonic):
    def prepare(deadline):
        return home_inputs(home, uid, hostname, run_id, deadline)

    return transfer_once(prepare, fetch, write, clock, ticks)


def home_inputs(home, uid, hostname, run_id, deadline):
    require(re.fullmatch(r"run-[a-z0-9-]{4,60}", run_id))
    with directory(home, [CONTROL], {uid}, private=True) as control:
        binding = json.loads(read_regular(control, "binding.json", uid, 4096), object_pairs_hook=unique_fields)
        key = validate_binding(binding, uid, hostname)
        with directory(control, [run_id], {uid}, private=True) as run:
            approval = json.loads(read_regular(run, "approval.json", uid, 4096), object_pairs_hook=unique_fields)
            validate_approval(approval, deadline.started_utc)
            deadline.limit(approval["expires_at"])
            token = read_regular(run, "token", uid, 8192).decode("ascii").strip()
            deadline.limit(check_token(token, approval, deadline.started_utc))
            ca = read_regular(run, "kube-ca.pem", uid, 65536).decode("ascii")
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            tls.minimum_version = ssl.TLSVersion.TLSv1_2
            tls.load_verify_locations(cadata=ca)
            deadline.remaining()
            consume_approval(run)
            deadline.remaining()
            with directory(home, key[:-1], {uid}) as key_dir:
                deadline.remaining()
                private_key = read_regular(key_dir, key[-1], uid, 65536)
                deadline.remaining()
    return binding, approval, private_key, tls, token


def transfer_once(prepare, fetch, write, clock=time.time, ticks=time.monotonic):
    stage = "preflight"
    try:
        deadline = Deadline(clock, ticks)
        binding, approval, private_key, tls, token = prepare(deadline)
        stage = "source"
        try:
            deadline.remaining()
            bundle = fetch(binding, approval, private_key, deadline)
            deadline.remaining()
        finally:
            del private_key
        patch = make_patch(bundle, binding["source"], approval)
        deadline.remaining()
        stage = "patch"
        write(approval, tls, token, patch, deadline)
        deadline.remaining()
    except (Exception, KeyboardInterrupt):
        return {
            "preflight": "Sync blocked: local approval or credential precondition failed",
            "source": "Sync blocked: the approved source or run window could not be verified",
            "patch": "Sync unconfirmed: close this run and verify destination metadata",
        }[stage]
    return None


def cancel_run(_signum, _frame):
    raise KeyboardInterrupt


def main(argv=None):
    arguments = sys.argv[1:] if argv is None else argv
    if arguments == ["--help"]:
        print("Usage: isolated Python sync.py run-<approval-name>")
        return 0
    try:
        require(len(arguments) == 1 and re.fullmatch(r"run-[a-z0-9-]{4,60}", arguments[0]))
        locked_environment(os.environ, sys.flags.isolated)
        signal.signal(signal.SIGINT, cancel_run)
        signal.signal(signal.SIGTERM, cancel_run)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        logging.disable(logging.CRITICAL)
        uid = os.getuid()
        require(uid != 0 and uid == os.geteuid() and os.getgid() == os.getegid())
        with owner_home(uid, pwd.getpwuid(uid).pw_dir) as home:
            failure = sync_once(home, uid, socket.gethostname(), arguments[0])
    except (Exception, KeyboardInterrupt):
        failure = "Sync blocked: local execution precondition failed"
    if failure:
        print(failure, file=sys.stderr)
        return 1
    print("Sync confirmed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
