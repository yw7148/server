"""Initialize one empty Kubernetes Secret data entry from the approved OCI version."""

import base64
from contextlib import contextmanager
from email.message import Message
from http.client import HTTPSConnection
from ipaddress import IPv4Address, IPv4Network
import json
import logging
import os
import pwd
import re
import resource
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
    exact_object(approval, {"uid", "resource_version", "api_ip", "api_port", "token_issuer",
                            "token_audience", "service_account_uid", "expires_at", "verified"})
    for name in ("uid", "service_account_uid"):
        require(str(UUID(approval[name])) == approval[name])
    require(re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", approval["resource_version"]))
    require(approval["resource_version"] != "APPROVAL_REQUIRED")
    require(type(approval["api_ip"]) is str)
    address = IPv4Address(approval["api_ip"])
    require(any(address in block for block in PRIVATE))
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


def bundle_content(binding, private_key):
    import oci

    signer = oci.signer.Signer(binding["tenancy"], binding["user"], binding["fingerprint"],
                              private_key_file_location=None, private_key_content=private_key)
    config = {name: binding[name] for name in ("user", "tenancy", "fingerprint")}
    # The explicit signer owns the key. An SDK fallback could only open this empty device.
    config.update(region=REGION, key_file="/dev/null", log_requests=False)
    retry = oci.retry.NoneRetryStrategy()
    client = oci.secrets.SecretsClient(
        config, signer=signer, service_endpoint=f"https://{OCI_HOST}", timeout=(5, 10), retry_strategy=retry,
    )
    session = client.base_client.session
    session.trust_env = False
    session.max_redirects = 0
    try:
        return client.get_secret_bundle(binding["source"], version_number=SOURCE_VERSION, retry_strategy=retry).data
    finally:
        session.close()


def make_patch(bundle, source, approval):
    require(bundle.secret_id == source and type(bundle.version_number) is int and bundle.version_number == SOURCE_VERSION
            and isinstance(bundle.stages, (list, tuple)) and "CURRENT" in bundle.stages)
    content = bundle.secret_bundle_content
    require(content.content_type == "BASE64" and isinstance(content.content, str) and len(content.content) <= 4096)
    decoded = base64.b64decode(content.content, validate=True)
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


class PrivateAPIConnection(HTTPSConnection):
    def __init__(self, ip, port, tls):
        super().__init__(KUBE_HOST, port=port, timeout=10, context=tls)
        self.address = (ip, port)
        self.tls = tls

    def connect(self):
        raw = socket.create_connection(self.address, timeout=self.timeout)
        try:
            self.sock = self.tls.wrap_socket(raw, server_hostname=KUBE_HOST)
        except BaseException:
            raw.close()
            raise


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


def patch_secret(approval, tls, token, patch):
    connection = PrivateAPIConnection(approval["api_ip"], approval["api_port"], tls)
    try:
        connection.request("PATCH", DESTINATION, body=json.dumps(patch).encode("ascii"), headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json-patch+json",
            "Accept": METADATA,
        })
        with connection.getresponse() as response:
            require(response.status == 200 and metadata_response(response.getheader("Content-Type")))
            # Do not read or emit any response body, including on errors.
    finally:
        connection.close()


def sync_once(home, uid, hostname, run_id, fetch=bundle_content, write=patch_secret, clock=time.time):
    stage = "preflight"
    try:
        require(re.fullmatch(r"run-[a-z0-9-]{4,60}", run_id))
        with directory(home, [CONTROL], {uid}, private=True) as control:
            binding = json.loads(read_regular(control, "binding.json", uid, 4096), object_pairs_hook=unique_fields)
            key = validate_binding(binding, uid, hostname)
            with directory(control, [run_id], {uid}, private=True) as run:
                approval = json.loads(read_regular(run, "approval.json", uid, 4096), object_pairs_hook=unique_fields)
                validate_approval(approval, clock())
                token = read_regular(run, "token", uid, 8192).decode("ascii").strip()
                token_expiry = check_token(token, approval, clock())
                ca = read_regular(run, "kube-ca.pem", uid, 65536).decode("ascii")
                tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                tls.minimum_version = ssl.TLSVersion.TLSv1_2
                tls.load_verify_locations(cadata=ca)
                consume_approval(run)
                with directory(home, key[:-1], {uid}) as key_dir:
                    private_key = read_regular(key_dir, key[-1], uid, 65536)
        stage = "source"
        try:
            bundle = fetch(binding, private_key)
        finally:
            del private_key
        patch = make_patch(bundle, binding["source"], approval)
        require(clock() + 10 < min(token_expiry, approval["expires_at"]))
        stage = "patch"
        write(approval, tls, token, patch)
    except (Exception, KeyboardInterrupt):
        return {
            "preflight": "Sync blocked: local approval or credential precondition failed",
            "source": "Sync blocked: the approved source or run window could not be verified",
            "patch": "Sync unconfirmed: close this run and verify destination metadata",
        }[stage]
    return None


def main(argv=None):
    arguments = sys.argv[1:] if argv is None else argv
    if arguments == ["--help"]:
        print("Usage: isolated Python sync.py run-<approval-name>")
        return 0
    try:
        require(len(arguments) == 1 and re.fullmatch(r"run-[a-z0-9-]{4,60}", arguments[0]))
        locked_environment(os.environ, sys.flags.isolated)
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
