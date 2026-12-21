"""Inherited-input mode for the Serendipity sync tool.

This entry point is limited to the synthetic exercise. It has no OCI SDK,
network dialer, home-directory loader or option for a real credential.
"""
from contextlib import ExitStack
import errno
import fcntl
import importlib.util
import json
import logging
import os
from pathlib import Path
import re
import resource
import signal
import socket
import ssl
import stat
import sys
import time


spec = importlib.util.spec_from_file_location("vault_sync", Path(__file__).with_name("sync.py"))
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)
require = sync.require

NAMES = {"plan", "marker", "source", "target"}
SOURCE = "ocid1.vaultsecret.oc1.ap-chuncheon-1.syntheticfixtureonly"
HOSTS = {"source": "source.test.invalid", "target": "target.test.invalid"}
MARKER = b"Serendipity synthetic marker 104\n"
SOURCE_PATH = f"/20190301/secretbundles/{SOURCE}?versionNumber={sync.SOURCE_VERSION}"


def inherited(environ):
    require(environ.get("LISTEN_PID") == str(os.getpid()) and environ.get("LISTEN_FDS") == str(len(NAMES)))
    names = environ.get("LISTEN_FDNAMES", "").split(":")
    require(len(names) == len(NAMES) and set(names) == NAMES)
    return {name: fd for fd, name in enumerate(names, 3)}


def check_fds(handles):
    require(set(handles) == NAMES and len(set(handles.values())) == len(NAMES))
    expected = set(handles.values())
    require(min(expected) >= 3)
    folder = "/proc/self/fd" if sys.platform == "linux" else "/dev/fd"
    for name in os.listdir(folder):
        fd = int(name)
        try:
            info = os.fstat(fd)
        except OSError as error:
            if error.errno != errno.EBADF:
                raise
            continue  # The directory used by listdir has already closed.
        # Apple's Python 3.9 opens its own non-inheritable random device.
        if (sys.platform == "darwin" and fd > 2 and not os.get_inheritable(fd)
                and stat.S_ISCHR(info.st_mode) and os.path.samestat(info, os.stat("/dev/urandom"))
                and fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY):
            continue
        require(fd < 3 or fd in expected)
    for fd in expected:
        os.set_inheritable(fd, False)


def read_input(fd, owner, identity, limit):
    info = os.fstat(fd)
    require(type(identity) is list and all(type(number) is int for number in identity)
            and [info.st_dev, info.st_ino] == identity and stat.S_IMODE(info.st_mode) == 0o400)
    require(fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY)
    with os.fdopen(os.dup(fd), "rb") as file:
        return sync.read_checked(file, owner, limit)


class Channel(sync.DeadlineConnection):
    """TLS on a single preconnected stream. No resolution, connect or retry."""

    def __init__(self, role, stream, tls, deadline):
        require(role in HOSTS)
        super().__init__(HOSTS[role], None, 443, tls, deadline)
        self.stream = stream

    def connect(self):
        raw, self.stream = self.stream, None
        require(raw is not None)
        raw.setblocking(False)
        self.start_tls(raw)


def client_context(ca):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_verify_locations(cadata=ca)
    return context


def exercise(handles, folder, owner, identities, clock=time.time, ticks=time.monotonic):
    """Consume four launcher-owned descriptors. Caller closes all on process exit."""
    streams = {}
    with ExitStack() as stack:
        def prepare(deadline):
            check_fds(handles)
            sync.exact_object(identities, {"plan", "marker"})
            require(identities["plan"] != identities["marker"])
            for role in HOSTS:
                stream = stack.enter_context(socket.socket(fileno=os.dup(handles[role])))
                require(stream.family == socket.AF_UNIX and stream.type == socket.SOCK_STREAM)
                require(stream.getpeername() == str(folder / (role + ".sock")))
                streams[role] = stream

            raw = read_input(handles["plan"], owner, identities["plan"], 32768)
            plan = json.loads(raw, object_pairs_hook=sync.unique_fields)
            sync.exact_object(plan, {"binding", "approval", "token", "source_ca", "target_ca"})
            binding, approval, token = plan["binding"], plan["approval"], plan["token"]
            sync.validate_binding(binding, owner, "fixture-operator")
            require(binding["source"] == SOURCE and binding["key_path"] == ".fixture-oci/key.pem")
            sync.validate_approval(approval, deadline.started_utc)
            deadline.limit(approval["expires_at"])
            require(token.startswith("fixture-header.") and token.endswith(".fixture-signature"))
            deadline.limit(sync.check_token(token, approval, deadline.started_utc))
            source_ca = client_context(plan["source_ca"])
            target_ca = client_context(plan["target_ca"])
            source_roots = source_ca.get_ca_certs(binary_form=True)
            target_roots = target_ca.get_ca_certs(binary_form=True)
            require(len(source_roots) == len(target_roots) == 1 and source_roots != target_roots)
            deadline.remaining()
            require(read_input(handles["marker"], owner, identities["marker"], len(MARKER)) == MARKER)
            deadline.remaining()
            return binding, approval, source_ca, target_ca, token

        def fetch(binding, approval, source_ca, deadline):
            connection = Channel("source", streams["source"], source_ca, deadline)
            return sync.read_bundle(connection, SOURCE_PATH, {"Accept": "application/json"}, deadline)

        def patch(approval, target_ca, token, changes, deadline):
            connection = Channel("target", streams["target"], target_ca, deadline)
            sync.send_patch(connection, token, changes, deadline)

        return sync.transfer_once(prepare, fetch, patch, clock, ticks)


def check_sandbox(folder):
    # The privileged fixture launcher creates all inputs. This process cannot
    # open their paths, create a third socket or inherit administrator groups.
    uid = os.getuid()
    require(61184 <= uid <= 65519 and uid == os.geteuid() == os.getgid() == os.getegid())
    require(set(os.getgroups()) <= {uid} and not os.access(folder, os.F_OK))
    require(resource.getrlimit(resource.RLIMIT_CORE) == (0, 0))
    with open("/proc/self/status", encoding="ascii") as status:
        flags = {line.split(":")[0]: line.split(":")[1].strip()
                 for line in status if line.startswith(("Cap", "NoNewPrivs:", "Seccomp:"))}
    require(all(int(flags[key], 16) == 0 for key in ("CapInh", "CapEff", "CapPrm", "CapBnd", "CapAmb")))
    require(flags.get("NoNewPrivs") == "1" and flags.get("Seccomp") == "2")
    for family in (socket.AF_INET, socket.AF_INET6, socket.AF_UNIX):
        try:
            probe = socket.socket(family, socket.SOCK_STREAM)
        except PermissionError:
            continue
        probe.close()
        raise ValueError("Socket creation was not blocked")


def main():
    try:
        require(len(sys.argv) == 3 and sys.flags.isolated and sys.flags.dont_write_bytecode)
        require(re.fullmatch(r"/run/sdtest104[a-f0-9]{12}-[a-z0-9_]{8}", sys.argv[1]))
        folder = Path(sys.argv[1])
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        logging.disable(logging.CRITICAL)
        signal.signal(signal.SIGINT, sync.cancel_run)
        signal.signal(signal.SIGTERM, sync.cancel_run)
        handles = inherited(os.environ)
        require(not any(name.startswith(("KUBE", "OCI_", "AWS_", "SSH_", "OPENAI_"))
                        or name.lower().endswith("_proxy") for name in os.environ))
        os.environ.clear()
        check_sandbox(folder)
        failure = exercise(handles, folder, 0, json.loads(sys.argv[2], object_pairs_hook=sync.unique_fields))
        print(failure or "Synthetic transfer confirmed")
        return int(failure is not None)
    except (Exception, KeyboardInterrupt):
        print("Synthetic isolation check blocked")
        return 1


if __name__ == "__main__":
    sys.exit(main())
