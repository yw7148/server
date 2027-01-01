#!/usr/bin/env python3
"""Exercise the IAM and Secret patch contract with local fixtures only."""

import base64
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from copy import deepcopy
import errno
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch


ROOT = Path(__file__).resolve().parents[1]
PREPARE = ROOT / "apps/devhub-home/prepare/serendipity"
SYNC_SPEC = importlib.util.spec_from_file_location("vault_sync", PREPARE / "vault-sync/sync.py")
sync = importlib.util.module_from_spec(SYNC_SPEC)
sys.dont_write_bytecode = True
SYNC_SPEC.loader.exec_module(sync)

VAULT_NAME = "devhub-serendipity-openai-service-key"
FIXTURE_VAULT_SECRET_ID = "ocid1.vaultsecret.oc1.ap-chuncheon-1.syntheticfixtureonly"
FIXTURE_LEGACY_SECRET_ID = "ocid1.vaultsecret.oc1.ap-chuncheon-1.syntheticmanagedonly"
FIXTURE_KUBE_UID = "10000000-0000-4000-8000-000000000001"
FIXTURE_RESOURCE_VERSION = "123"
FIXTURE_VERSION = 1
FIXTURE_VALUE = b"sk-fixture-serendipity-test-only"
FIXTURE_ENCODED = base64.b64encode(FIXTURE_VALUE).decode("ascii")
FIXTURE_SERVICE_ACCOUNT_UID = "10000000-0000-4000-8000-000000000002"
FIXTURE_TIME = 100
FIXTURE_HOST = "fixture-operator"
FIXTURE_RUN = "run-fixture"
FIXTURE_PRIVATE_KEY = b"synthetic-non-key"
FIXTURE_APPROVAL = {
    "uid": FIXTURE_KUBE_UID, "resource_version": FIXTURE_RESOURCE_VERSION,
    "api_ip": "192.168.123.17", "api_port": 6443, "oci_ip": "93.184.216.34", "token_issuer": "fixture-issuer",
    "token_audience": "fixture-api", "service_account_uid": FIXTURE_SERVICE_ACCOUNT_UID,
    "expires_at": FIXTURE_TIME + 120, "verified": {proof: True for proof in sync.PROOFS},
}

METADATA_PERMISSIONS = {
    "SECRET_INSPECT",
    "SECRET_READ",
    "SECRET_VERSION_INSPECT",
    "SECRET_VERSION_READ",
    "SECRET_BUNDLE_INSPECT",
}
BUNDLE_READ = "SECRET_BUNDLE_READ"


def existing_reader_can(permission, operation=None, secret_name=None, secret_id=None):
    # This models the split statements, including OCI's missing-variable behavior.
    if permission in METADATA_PERMISSIONS:
        return True
    if permission != BUNDLE_READ:
        return False
    if operation == "GetSecretBundle":
        return secret_id == FIXTURE_LEGACY_SECRET_ID
    return (operation == "GetSecretBundleByName" and bool(secret_name)
            and secret_name.casefold() != VAULT_NAME.casefold())


def home_reader_can(operation, permission, secret_id):
    return (
        operation == "GetSecretBundle"
        and permission == BUNDLE_READ
        and secret_id == FIXTURE_VAULT_SECRET_ID
    )


def existing_inventory_matches(active_names, managed_names):
    console_managed = {VAULT_NAME}
    return (
        managed_names.isdisjoint(console_managed)
        and active_names - console_managed == managed_names
    )


def bundle_fixture(value=FIXTURE_ENCODED, *, source=FIXTURE_VAULT_SECRET_ID, version=FIXTURE_VERSION,
                   stages=("CURRENT",), content_type="BASE64"):
    return {"secretId": source, "versionNumber": version, "stages": stages if isinstance(stages, str) else list(stages),
            "secretBundleContent": {"contentType": content_type, "content": value}}


def render(relative):
    command = ["kustomize", "build"] if shutil.which("kustomize") else ["kubectl", "kustomize"]
    return subprocess.check_output([*command, str(ROOT / relative)])


def yaml_documents(content):
    result = subprocess.check_output(
        ["ruby", "-ryaml", "-rjson", "-e", "puts JSON.generate(YAML.load_stream(STDIN.read))"],
        input=content,
    )
    return json.loads(result)


def empty_secret():
    return {
        "metadata": {"name": sync.SECRET, "namespace": sync.NAMESPACE, "uid": FIXTURE_KUBE_UID,
                     "resourceVersion": FIXTURE_RESOURCE_VERSION},
        "type": "Opaque", "data": {sync.DESTINATION_KEY: ""},
    }


def atomic_patch(document, operations):
    # Evaluate against an isolated copy. Losing a test leaves the input unchanged.
    document = deepcopy(document)
    for step in operations:
        *parents, key = step["path"].split("/")[1:]
        target = document
        for part in parents:
            target = target[part]
        if step["op"] == "test":
            if target[key] != step["value"]:
                raise ValueError("synthetic atomic patch rejected")
        elif step["op"] == "replace":
            target[key] = step["value"]
        else:
            raise AssertionError("unexpected patch operation")
    return document


def fixture_binding():
    return {"hostname": FIXTURE_HOST, "uid": os.getuid(), "key_path": ".fixture-oci/key.pem",
            "tenancy": "ocid1.tenancy.oc1..syntheticfixtureonly",
            "user": "ocid1.user.oc1..syntheticfixtureonly", "fingerprint": ":".join(["ab"] * 16),
            "source": FIXTURE_VAULT_SECRET_ID}


def fixture_token(**claims):
    data = {"sub": f"system:serviceaccount:{sync.NAMESPACE}:{sync.ACCOUNT}",
            "iss": "fixture-issuer", "aud": ["fixture-api"], "iat": FIXTURE_TIME - 1,
            "nbf": FIXTURE_TIME - 1, "exp": FIXTURE_TIME + 120,
            "kubernetes.io": {"namespace": sync.NAMESPACE,
                              "serviceaccount": {"name": sync.ACCOUNT, "uid": FIXTURE_SERVICE_ACCOUNT_UID}},
            **claims}
    payload = base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")
    return f"fixture-header.{payload}.fixture-signature"


def protected_write(path, value):
    path.write_bytes(value if isinstance(value, bytes) else value.encode())
    path.chmod(0o600)


def symlink_fixture(path, target):
    path.unlink()
    path.symlink_to(target)


@contextmanager
def fixture_home(approval=FIXTURE_APPROVAL):
    with TemporaryDirectory() as path:
        root = Path(path)
        control = root / sync.CONTROL
        run = control / FIXTURE_RUN
        keys = root / ".fixture-oci"
        control.mkdir(mode=0o700)
        run.mkdir(mode=0o700)
        keys.mkdir(mode=0o700)
        protected_write(control / "binding.json", json.dumps(fixture_binding()))
        protected_write(run / "approval.json", json.dumps(approval))
        protected_write(run / "token", fixture_token())
        protected_write(run / "kube-ca.pem", "synthetic-ca")
        protected_write(keys / "key.pem", FIXTURE_PRIVATE_KEY)
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            yield fd, root
        finally:
            os.close(fd)


class FixedClock:
    def __init__(self, utc=FIXTURE_TIME):
        self.utc = utc
        self.mono = 1000

    def advance(self, seconds):
        self.utc += seconds
        self.mono += seconds

    def wall(self):
        return self.utc

    def ticks(self):
        return self.mono


def fixture_deadline(clock=None, expiry=FIXTURE_TIME + 120):
    clock = clock or FixedClock()
    deadline = sync.Deadline(clock.wall, clock.ticks)
    deadline.limit(expiry)
    return deadline


def invoke(home, fetch, write, clock=None):
    clock = clock or FixedClock()
    with patch.object(sync.ssl, "SSLContext"):
        return sync.sync_once(home, os.getuid(), FIXTURE_HOST, FIXTURE_RUN, fetch, write, clock.wall, clock.ticks)


class SerendipityHomeContract(unittest.TestCase):
    def test_legacy_metadata_and_targetless_list_still_work(self):
        for permission in METADATA_PERMISSIONS:
            with self.subTest(permission=permission):
                self.assertTrue(existing_reader_can(permission))
                self.assertTrue(existing_reader_can(permission, secret_name=VAULT_NAME))

    def test_legacy_name_reads_reject_protected_or_missing_names(self):
        operation = "GetSecretBundleByName"
        self.assertTrue(existing_reader_can(BUNDLE_READ, operation, "existing-fixture-secret"))
        for name in (VAULT_NAME, VAULT_NAME.upper(), None, ""):
            with self.subTest(name=name):
                self.assertFalse(existing_reader_can(BUNDLE_READ, operation, name))
        self.assertFalse(existing_reader_can("SECRET_UPDATE", operation, "existing-fixture-secret"))

    def test_legacy_id_reads_only_accept_managed_ids_without_a_name(self):
        operation = "GetSecretBundle"
        self.assertTrue(existing_reader_can(BUNDLE_READ, operation, secret_id=FIXTURE_LEGACY_SECRET_ID))
        for secret_id in (FIXTURE_VAULT_SECRET_ID, None, "fixture-unrelated-id"):
            with self.subTest(secret_id=secret_id):
                self.assertFalse(existing_reader_can(BUNDLE_READ, operation, secret_id=secret_id))

    def test_home_iam_is_id_only_and_has_no_list_or_write(self):
        self.assertTrue(home_reader_can("GetSecretBundle", BUNDLE_READ, FIXTURE_VAULT_SECRET_ID))
        for operation, permission, secret_id in (
            ("GetSecretBundle", BUNDLE_READ, "fixture-unrelated-id"),
            ("GetSecretBundle", BUNDLE_READ, None),
            ("GetSecretBundleByName", BUNDLE_READ, FIXTURE_VAULT_SECRET_ID),
            ("ListSecretBundles", "SECRET_BUNDLE_INSPECT", FIXTURE_VAULT_SECRET_ID),
            ("ListSecrets", "SECRET_INSPECT", FIXTURE_VAULT_SECRET_ID),
            ("UpdateSecret", "SECRET_UPDATE", FIXTURE_VAULT_SECRET_ID),
        ):
            with self.subTest(operation=operation, secret_id=secret_id):
                self.assertFalse(home_reader_can(operation, permission, secret_id))

    def test_active_metadata_inventory_allows_only_the_console_managed_name(self):
        managed = {"existing-fixture-secret"}
        self.assertTrue(existing_inventory_matches(managed, managed))
        self.assertTrue(existing_inventory_matches(managed | {VAULT_NAME}, managed))
        self.assertFalse(existing_inventory_matches({VAULT_NAME}, managed))
        self.assertFalse(existing_inventory_matches(managed | {"unexpected"}, managed))
        self.assertFalse(existing_inventory_matches(managed | {VAULT_NAME}, managed | {VAULT_NAME}))

    def test_checked_patch_changes_only_the_existing_empty_entry(self):
        payload = sync.make_patch(bundle_fixture(), FIXTURE_VAULT_SECRET_ID, FIXTURE_APPROVAL)
        self.assertEqual(payload, [
            {"op": "test", "path": "/metadata/name", "value": sync.SECRET},
            {"op": "test", "path": "/metadata/namespace", "value": sync.NAMESPACE},
            {"op": "test", "path": "/metadata/uid", "value": FIXTURE_KUBE_UID},
            {"op": "test", "path": "/metadata/resourceVersion", "value": FIXTURE_RESOURCE_VERSION},
            {"op": "test", "path": "/type", "value": "Opaque"},
            {"op": "test", "path": "/data", "value": {sync.DESTINATION_KEY: ""}},
            {"op": "replace", "path": f"/data/{sync.DESTINATION_KEY}", "value": FIXTURE_ENCODED},
        ])
        before = empty_secret()
        after = atomic_patch(before, payload)
        self.assertEqual(after, {**before, "data": {sync.DESTINATION_KEY: FIXTURE_ENCODED}})
        self.assertEqual(before["data"], {sync.DESTINATION_KEY: ""})

    def test_missing_extra_populated_stale_and_wrong_target_all_preserve_previous_state(self):
        for change in (
            lambda obj: obj.pop("data"),
            lambda obj: obj.update(data={}),
            lambda obj: obj["data"].update(extra=""),
            lambda obj: obj["data"].update({sync.DESTINATION_KEY: "previous-fixture"}),
            lambda obj: obj["metadata"].update(uid=FIXTURE_SERVICE_ACCOUNT_UID),
            lambda obj: obj["metadata"].update(resourceVersion="124"),
            lambda obj: obj["metadata"].update(namespace="fixture"),
            lambda obj: obj["metadata"].update(name="fixture"),
            lambda obj: obj.update(type="kubernetes.io/tls"),
        ):
            with self.subTest(case=change.__code__.co_firstlineno):
                document = empty_secret()
                change(document)
                original = deepcopy(document)
                payload = sync.make_patch(bundle_fixture(), FIXTURE_VAULT_SECRET_ID, FIXTURE_APPROVAL)
                with self.assertRaises((KeyError, ValueError)):
                    atomic_patch(document, payload)
                self.assertEqual(document, original)

    def test_unapproved_source_version_and_invalid_value_are_rejected(self):
        for bundle in (
            bundle_fixture(source="fixture-unrelated-id"),
            bundle_fixture(stages=("PREVIOUS",)),
            bundle_fixture(stages="NOT_CURRENT"),
            bundle_fixture(version=2),
            bundle_fixture(version=True),
            bundle_fixture(content_type="UNKNOWN"),
            bundle_fixture(""),
            bundle_fixture("ICAg"),
            bundle_fixture("bad!"),
            bundle_fixture(base64.b64encode(b"sk-admin-synthetic-test-value").decode()),
            bundle_fixture("a" * 4097),
        ):
            with self.assertRaises(ValueError):
                sync.make_patch(bundle, FIXTURE_VAULT_SECRET_ID, FIXTURE_APPROVAL)

    def test_vault_adapter_uses_the_sdk_only_to_sign_one_fixed_request(self):
        for status in (200, 302, 308, 401, 429, 500):
            with self.subTest(status=status):
                response = MagicMock(status=status)
                response.read.return_value = json.dumps(bundle_fixture()).encode()
                response.length = len(response.read.return_value)
                client = Mock()
                client.response.return_value.__enter__ = Mock(return_value=response)
                client.response.return_value.__exit__ = Mock(return_value=False)
                signer = Mock()
                request = Mock()
                request.return_value.prepare.return_value.headers = {"Authorization": "fixture-signature"}
                binding = fixture_binding()
                deadline = fixture_deadline()
                with (patch.dict(sys.modules, {"oci": SimpleNamespace(signer=SimpleNamespace(Signer=signer)),
                                               "oci._vendor.requests": SimpleNamespace(Request=request)}),
                      patch.object(sync, "DeadlineConnection", return_value=client) as connect,
                      patch.object(sync.ssl, "create_default_context") as tls):
                    if status == 200:
                        self.assertEqual(sync.bundle_content(binding, FIXTURE_APPROVAL, FIXTURE_PRIVATE_KEY, deadline),
                                         bundle_fixture())
                        response.read.assert_called_once_with(65537)
                    else:
                        with self.assertRaises(ValueError):
                            sync.bundle_content(binding, FIXTURE_APPROVAL, FIXTURE_PRIVATE_KEY, deadline)
                        response.read.assert_not_called()
                signer.assert_called_once_with(binding["tenancy"], binding["user"], binding["fingerprint"],
                                               private_key_file_location=None, private_key_content=FIXTURE_PRIVATE_KEY)
                path = f"/20190301/secretbundles/{FIXTURE_VAULT_SECRET_ID}?versionNumber=1"
                request.assert_called_once_with("GET", f"https://{sync.OCI_HOST}{path}",
                                                headers={"Accept": "application/json"}, auth=signer.return_value)
                connect.assert_called_once_with(sync.OCI_HOST, FIXTURE_APPROVAL["oci_ip"], 443,
                                                tls.return_value, deadline)
                client.request.assert_called_once_with("GET", path, headers={"Authorization": "fixture-signature"})
                client.close.assert_called_once()

    def test_signing_delay_prevents_the_first_oci_request(self):
        clock = FixedClock()
        deadline = fixture_deadline(clock, 112)
        request = Mock()
        def prepare():
            clock.advance(15)
            return SimpleNamespace(headers={"Authorization": "fixture-signature"})
        request.return_value.prepare.side_effect = prepare
        oci = SimpleNamespace(signer=SimpleNamespace(Signer=Mock()))
        with (patch.dict(sys.modules, {"oci": oci, "oci._vendor.requests": SimpleNamespace(Request=request)}),
              patch.object(sync, "DeadlineConnection") as connect):
            with self.assertRaises(TimeoutError):
                sync.bundle_content(fixture_binding(), FIXTURE_APPROVAL, FIXTURE_PRIVATE_KEY, deadline)
        connect.assert_not_called()

    def test_transport_dials_the_selected_ip_and_keeps_each_tls_hostname(self):
        for host, key, port in (("secrets.vaults.ap-chuncheon-1.oci.oraclecloud.com", "oci_ip", 443),
                                ("kubernetes.default.svc", "api_ip", 443),
                                ("kubernetes.default.svc", "api_ip", 6443)):
            with self.subTest(host=host, port=port), patch.object(sync.socket, "socket") as create, \
                    patch.object(sync.socket, "getaddrinfo") as resolve:
                self.assertEqual(sync.OCI_HOST if key == "oci_ip" else sync.KUBE_HOST, host)
                tls = Mock()
                address = FIXTURE_APPROVAL[key]
                conn = sync.DeadlineConnection(host, address, port, tls, fixture_deadline())
                create.return_value.connect_ex.return_value = 0
                conn.connect()
                resolve.assert_not_called()
                create.assert_called_once_with(sync.socket.AF_INET, sync.socket.SOCK_STREAM)
                create.return_value.connect_ex.assert_called_once_with((address, port))
                create.return_value.setblocking.assert_called_once_with(False)
                tls.wrap_socket.assert_called_once_with(create.return_value, server_hostname=host,
                                                        do_handshake_on_connect=False)
                tls.wrap_socket.return_value.do_handshake.assert_called_once()
                conn.close()

    def test_invalid_destination_approval_stops_before_token_or_transport(self):
        for key, value in (("api_ip", FIXTURE_APPROVAL["oci_ip"]), ("oci_ip", FIXTURE_APPROVAL["api_ip"]),
                           ("api_ip", "127.0.0.1"), ("oci_ip", "127.0.0.1"),
                           ("api_ip", "kubernetes.default.svc"), ("oci_ip", sync.OCI_HOST),
                           ("api_port", 8443), ("api_port", "443"), ("oci_port", 443)):
            with self.subTest(field=key), fixture_home({**FIXTURE_APPROVAL, key: value}) as (home, _):
                fetch, write = Mock(), Mock()
                with patch.object(sync, "read_regular", wraps=sync.read_regular) as read:
                    self.assertIn("precondition", invoke(home, fetch, write))
                self.assertEqual([c.args[1] for c in read.call_args_list], ["binding.json", "approval.json"])
                fetch.assert_not_called()
                write.assert_not_called()

    def test_api_only_expects_metadata_and_never_reads_a_response_body(self):
        for status, media, succeeds in (
            (200, sync.METADATA, True), (200, "application/json", True),
            (200, "application/json;as=Secret;g=core;v=v1", False),
            (200, "text/html", False), (200, "", False),
            (302, sync.METADATA, False), (401, "", False), (403, "", False), (406, "", False),
            (409, "", False), (422, "", False), (500, "", False),
        ):
            with self.subTest(status=status, media=media), patch.object(sync, "DeadlineConnection") as connect:
                response = MagicMock(status=status)
                response.getheader.return_value = media
                response.read.side_effect = AssertionError(FIXTURE_ENCODED)
                response.__enter__.return_value = response
                connection = connect.return_value
                connection.response.return_value = response
                payload = sync.make_patch(bundle_fixture(), FIXTURE_VAULT_SECRET_ID, FIXTURE_APPROVAL)
                deadline = fixture_deadline()
                if succeeds:
                    sync.patch_secret(FIXTURE_APPROVAL, Mock(), "token-fixture", payload, deadline)
                else:
                    with self.assertRaises(ValueError):
                        sync.patch_secret(FIXTURE_APPROVAL, Mock(), "token-fixture", payload, deadline)
                connection.request.assert_called_once()
                sent = connection.request.call_args
                self.assertEqual(sent.args, ("PATCH", sync.DESTINATION))
                self.assertEqual(json.loads(sent.kwargs["body"]), payload)
                self.assertEqual(sent.kwargs["headers"], {
                    "Authorization": "Bearer token-fixture",
                    "Content-Type": "application/json-patch+json",
                    "Accept": sync.METADATA,
                })
                response.read.assert_not_called()
                connection.close.assert_called_once()

    def test_tcp_and_tls_get_only_the_remaining_window(self):
        clock = FixedClock()
        deadline = fixture_deadline(clock, 112)
        tls = Mock()
        secured = tls.wrap_socket.return_value
        waits = []
        raw = Mock()
        raw.connect_ex.return_value = errno.EINPROGRESS
        raw.getsockopt.return_value = 0
        secured.do_handshake.side_effect = ssl.SSLWantReadError
        def select_ready(reads, writes, _errors, timeout):
            waits.append(timeout)
            clock.advance(7 if writes else timeout)
            return reads, writes, []
        with (patch.object(sync.socket,"socket",return_value=raw),
              patch.object(sync.select,"select",side_effect=select_ready)):
            with self.assertRaises(TimeoutError):
                sync.patch_secret(FIXTURE_APPROVAL, tls, "token-fixture", [], deadline)
        self.assertEqual(waits, [10, 5])
        self.assertEqual(clock.utc, 112)
        secured.send.assert_not_called()

    def test_tls_completion_at_114_never_sends_headers_or_body(self):
        clock = FixedClock()
        deadline = fixture_deadline(clock, 112)
        tls = Mock()
        raw = Mock()
        def delayed_tcp(_address):
            clock.advance(7)
            return 0
        raw.connect_ex.side_effect = delayed_tcp
        secured = tls.wrap_socket.return_value
        secured.do_handshake.side_effect = lambda: clock.advance(7)
        with patch.object(sync.socket,"socket",return_value=raw):
            with self.assertRaises(TimeoutError):
                sync.patch_secret(FIXTURE_APPROVAL, tls, "token-fixture", [], deadline)
        self.assertEqual(clock.utc, 114)
        secured.send.assert_not_called()

    def test_header_send_at_deadline_blocks_body_and_no_retry(self):
        clock = FixedClock()
        deadline = fixture_deadline(clock, 112)
        tls = Mock()
        raw = Mock()
        raw.connect_ex.return_value = 0
        secured = tls.wrap_socket.return_value
        attempted = []
        def header_write(data):
            attempted.append(bytes(data))
            clock.advance(12)
            return len(data)
        secured.send.side_effect = header_write
        with patch.object(sync.socket,"socket",return_value=raw):
            with self.assertRaises(TimeoutError):
                sync.patch_secret(FIXTURE_APPROVAL, tls, "token-fixture", [FIXTURE_ENCODED], deadline)
        self.assertEqual(len(attempted), 1)
        self.assertTrue(attempted[0].startswith(b"PATCH "))
        self.assertNotIn(FIXTURE_ENCODED.encode(), attempted[0])
        secured.recv_into.assert_not_called()

    def test_reply_is_neither_processed_after_expiry_nor_read_past_headers(self):
        headers = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 9\r\n\r\n"
        for late in (False, True):
            with self.subTest(late=late):
                clock = FixedClock()
                deadline = fixture_deadline(clock, 112)
                tls = Mock()
                raw = Mock()
                raw.connect_ex.return_value = 0
                secured = tls.wrap_socket.return_value
                secured.send.side_effect = len
                received = 0
                def on_read(target):
                    nonlocal received
                    self.assertLess(received, len(headers))
                    target[0] = headers[received]
                    received += 1
                    if late and received == len(headers):
                        clock.advance(12)
                    return 1
                secured.recv_into.side_effect = on_read
                with patch.object(sync.socket,"socket",return_value=raw):
                    if late:
                        with self.assertRaises(TimeoutError):
                            sync.patch_secret(FIXTURE_APPROVAL, tls, "token-fixture", [], deadline)
                    else:
                        sync.patch_secret(FIXTURE_APPROVAL, tls, "token-fixture", [], deadline)
                self.assertEqual(received, len(headers))
                self.assertEqual(secured.send.call_count, 2)

    def test_clock_steps_latch_and_the_earlier_cutoff_cannot_move(self):
        for utc_delta, mono_delta in ((-1, 1), (7, 0), (12, 12), (11.5, 12)):
            with self.subTest(utc=utc_delta, monotonic=mono_delta):
                clock = FixedClock()
                deadline = fixture_deadline(clock, 112)
                deadline.limit(130)
                clock.utc += utc_delta
                clock.mono += mono_delta
                with self.assertRaises(TimeoutError):
                    deadline.remaining()
                clock.utc, clock.mono = 101, 1001
                with self.assertRaises(TimeoutError):
                    deadline.remaining()

    def test_cancellation_between_tls_and_write_is_not_retried(self):
        clock = FixedClock()
        tls = Mock()
        raw = Mock()
        raw.connect_ex.return_value = 0
        secured = tls.wrap_socket.return_value
        secured.do_handshake.side_effect = KeyboardInterrupt
        with patch.object(sync.socket, "socket", return_value=raw):
            with self.assertRaises(KeyboardInterrupt):
                sync.patch_secret(FIXTURE_APPROVAL, tls, "token-fixture", [], fixture_deadline(clock))
        raw.connect_ex.assert_called_once()
        secured.send.assert_not_called()

    def test_host_execution_requires_isolated_environment(self):
        sync.locked_environment({"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, True)
        for environment, isolated in (
            ({}, False), ({"KUBECONFIG": "fixture"}, True), ({"OCI_CLI_CONFIG_FILE": "fixture"}, True),
            ({"OCI_RESOURCE_PRINCIPAL_VERSION": "fixture"}, True), ({"HTTPS_PROXY": "fixture"}, True),
            ({"PYTHONPATH": "fixture"}, True), ({"SSL_CERT_FILE": "fixture"}, True),
        ):
            with self.assertRaises(ValueError):
                sync.locked_environment(environment, isolated)

    def test_removed_job_arguments_are_rejected_without_echo(self):
        errors = io.StringIO()
        with redirect_stderr(errors):
            self.assertEqual(sync.main([FIXTURE_VAULT_SECRET_ID, "1", FIXTURE_KUBE_UID, FIXTURE_ENCODED]), 1)
        self.assertEqual(errors.getvalue(), "Sync blocked: local execution precondition failed\n")

    def test_token_claims_require_one_short_lived_api_identity(self):
        self.assertEqual(sync.check_token(fixture_token(), FIXTURE_APPROVAL, FIXTURE_TIME), FIXTURE_TIME + 120)
        for claim in (
            {"sub": "fixture-admin"}, {"iss": "fixture-other-issuer"}, {"aud": ["fixture-api", "other"]},
            {"exp": FIXTURE_TIME + 901}, {"exp": FIXTURE_TIME + 1}, {"nbf": FIXTURE_TIME + 1},
            {"iat": True}, {"kubernetes.io": {"namespace": "different", "serviceaccount": {}}},
        ):
            with self.assertRaises(ValueError):
                sync.check_token(fixture_token(**claim), FIXTURE_APPROVAL, FIXTURE_TIME)

    def test_owner_binding_refuses_different_host_uid_and_key_path(self):
        protected = fixture_binding()
        self.assertEqual(sync.validate_binding(protected, os.getuid(), FIXTURE_HOST), [".fixture-oci", "key.pem"])
        for binding in (
            {**protected, "hostname": "other-host"},
            {**protected, "uid": os.getuid() + 1},
            {**protected, "key_path": "/tmp/fixture"},
            {**protected, "key_path": ".fixture-oci/../key"},
            {**protected, "key_path": f"{sync.CONTROL}/{FIXTURE_RUN}/key.pem"},
        ):
            with self.assertRaises(ValueError):
                sync.validate_binding(binding, os.getuid(), FIXTURE_HOST)

    def test_proofs_are_required_before_a_bundle_or_patch_or_key_read(self):
        for proof in sorted(sync.PROOFS):
            for verified in (
                {k: v for k, v in FIXTURE_APPROVAL["verified"].items() if k != proof},
                {**FIXTURE_APPROVAL["verified"], proof: False},
            ):
                with self.subTest(proof=proof, complete=len(verified) == len(sync.PROOFS)):
                    with fixture_home({**FIXTURE_APPROVAL, "verified": verified}) as (home, _):
                        fetch, write = Mock(), Mock()
                        with patch.object(sync, "read_regular", wraps=sync.read_regular) as read:
                            self.assertIn("precondition", invoke(home, fetch, write))
                        self.assertEqual([c.args[1] for c in read.call_args_list], ["binding.json", "approval.json"])
                        fetch.assert_not_called()
                        write.assert_not_called()

    def test_unsafe_file_paths_permissions_and_token_stop_before_network(self):
        for change in (
            lambda root: (root / ".fixture-oci/key.pem").chmod(0o644),
            lambda root: (root / ".fixture-oci").chmod(0o770),
            lambda root: (root / sync.CONTROL).chmod(0o750),
            lambda root: symlink_fixture(root / ".fixture-oci/key.pem", root / sync.CONTROL / "binding.json"),
            lambda root: symlink_fixture(root / sync.CONTROL / FIXTURE_RUN / "token", root / sync.CONTROL / "binding.json"),
            lambda root: symlink_fixture(root / sync.CONTROL / FIXTURE_RUN / "approval.json", root / sync.CONTROL / "binding.json"),
            lambda root: protected_write(root / sync.CONTROL / FIXTURE_RUN / "token", fixture_token(sub="fixture-admin")),
        ):
            with self.subTest(case=change.__code__.co_firstlineno), fixture_home() as (home, root):
                change(root)
                fetch, write = Mock(), Mock()
                self.assertIn("precondition", invoke(home, fetch, write))
                fetch.assert_not_called()
                write.assert_not_called()

    def test_ambiguous_or_stale_approval_is_refused_before_network(self):
        with fixture_home() as (home, root):
            path = root / sync.CONTROL / FIXTURE_RUN / "approval.json"
            document = path.read_text()
            protected_write(path, document[:-1] + ', "expires_at": 220}')
            fetch, write = Mock(), Mock()
            self.assertIn("precondition", invoke(home, fetch, write))
            self.assertIn("precondition", sync.sync_once(home, os.getuid(), FIXTURE_HOST,
                                                        "../fixture", fetch, write))
            fetch.assert_not_called()
            write.assert_not_called()
        with fixture_home({**FIXTURE_APPROVAL, "expires_at": FIXTURE_TIME + 5}) as (home, _):
            fetch, write = Mock(), Mock()
            self.assertIn("precondition", invoke(home, fetch, write))
            fetch.assert_not_called()
            write.assert_not_called()

    def test_single_use_and_no_secret_or_error_body_output(self):
        failure = RuntimeError(FIXTURE_PRIVATE_KEY.decode() + FIXTURE_ENCODED)
        for break_at in ("source", "patch", "success"):
            with self.subTest(break_at=break_at), fixture_home() as (home, root):
                fetch = Mock(return_value=bundle_fixture(), side_effect=failure if break_at == "source" else None)
                write = Mock(side_effect=failure if break_at == "patch" else None)
                output, errors = io.StringIO(), io.StringIO()
                with redirect_stdout(output), redirect_stderr(errors):
                    first = invoke(home, fetch, write)
                    second = invoke(home, fetch, write)
                if break_at == "success":
                    self.assertIsNone(first)
                else:
                    self.assertIn("Sync", first)
                self.assertIn("precondition", second)
                fetch.assert_called_once_with(fixture_binding(), FIXTURE_APPROVAL, FIXTURE_PRIVATE_KEY, unittest.mock.ANY)
                self.assertEqual(write.call_count, 0 if break_at == "source" else 1)
                self.assertEqual(output.getvalue(), "")
                self.assertEqual(errors.getvalue(), "")
                self.assertNotIn(FIXTURE_ENCODED, (first or "") + second)
                if write.called:
                    self.assertEqual(write.call_args.args[2], fixture_token())
                self.assertEqual((root / sync.CONTROL / FIXTURE_RUN / "consumed").stat().st_size, 0)
                self.assertEqual((root / ".fixture-oci/key.pem").read_bytes(), FIXTURE_PRIVATE_KEY)

    def test_preparation_delayed_until_115_never_starts_oci(self):
        for delayed in ("kube-ca.pem", "key.pem"):
            clock = FixedClock(80)
            approval = {**FIXTURE_APPROVAL, "expires_at": 112}
            with self.subTest(delayed=delayed), fixture_home(approval) as (home, root):
                protected_write(root / sync.CONTROL / FIXTURE_RUN / "token", fixture_token(iat=79, nbf=79))
                original = sync.read_regular
                def read(fd, name, uid, size):
                    data = original(fd, name, uid, size)
                    if name == delayed:
                        clock.advance(35)
                    return data
                fetch, write = Mock(), Mock()
                with patch.object(sync,"read_regular",side_effect=read):
                    result = invoke(home, fetch, write, clock)
                self.assertIn("precondition", result)
                fetch.assert_not_called()
                write.assert_not_called()
                self.assertEqual((root / sync.CONTROL / FIXTURE_RUN / "consumed").exists(), delayed == "key.pem")

    def test_marker_and_token_earlier_deadline_prevent_oci(self):
        clock = FixedClock()
        with fixture_home() as (home, root):
            protected_write(root / sync.CONTROL / FIXTURE_RUN / "token", fixture_token(exp=132))
            previous = sync.consume_approval
            def consume(fd):
                previous(fd)
                clock.advance(32)
            fetch, write = Mock(), Mock()
            with patch.object(sync,"consume_approval",side_effect=consume):
                result = invoke(home,fetch,write,clock)
            self.assertIn("precondition",result)
            fetch.assert_not_called()
            write.assert_not_called()

    def test_expiry_during_oci_read_never_sends_patch(self):
        clock = FixedClock()
        with fixture_home() as (home, _):
            def complete(*_):
                clock.advance(120)
                return bundle_fixture()
            fetch, write = Mock(side_effect=complete), Mock()
            result = invoke(home, fetch, write, clock)
            self.assertIn("run window", result)
            fetch.assert_called_once()
            write.assert_not_called()

    def test_expiry_or_cancellation_after_possible_write_marks_unconfirmed(self):
        for cancelled in (False, True):
            with self.subTest(cancelled=cancelled), fixture_home() as (home, _):
                clock = FixedClock()
                fetch = Mock(return_value=bundle_fixture())
                def write_once(*_):
                    if cancelled:
                        raise KeyboardInterrupt
                    clock.advance(120)
                write = Mock(side_effect=write_once)
                result = invoke(home, fetch, write, clock)
                self.assertIn("unconfirmed", result)
                self.assertIn("precondition", invoke(home, fetch, write, clock))
                fetch.assert_called_once()
                write.assert_called_once()

    def test_isolated_synthetic_transfer(self):
        # Invoking the portable tests never starts a system service.
        subprocess.run([sys.executable, "-I", "-B", str(ROOT / "scripts/test-serendipity-isolated.py")],
                       timeout=120, check=True)

    def test_only_the_three_namespaced_access_objects_render(self):
        docs = yaml_documents(render(PREPARE / "vault-sync"))
        self.assertCountEqual([o["kind"] for o in docs], ["Role", "RoleBinding", "ServiceAccount"])
        self.assertTrue(all(o["metadata"]["namespace"] == sync.NAMESPACE for o in docs))
        by_kind = {o["kind"]: o for o in docs}
        self.assertTrue(all(o["metadata"]["name"] == sync.ACCOUNT for o in docs))
        self.assertFalse(by_kind["ServiceAccount"]["automountServiceAccountToken"])
        self.assertEqual(by_kind["Role"]["rules"], [{
            "apiGroups": [""], "resources": ["secrets"], "resourceNames": [sync.SECRET], "verbs": ["patch"],
        }])
        self.assertEqual(by_kind["RoleBinding"]["subjects"],
                         [{"kind": "ServiceAccount", "namespace": sync.NAMESPACE, "name": sync.ACCOUNT}])
        self.assertEqual(by_kind["RoleBinding"]["roleRef"], {
            "apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": sync.ACCOUNT,
        })
        for name in ("render-vault-sync.py", "vault-sync-admission.yaml", "vault-sync/job.yaml"):
            self.assertFalse((PREPARE / name).exists())

    def test_staged_mtls_and_tunnel_preparation(self):
        subprocess.run([sys.executable, str(ROOT / "scripts/test-serendipity-mtls.py")], check=True)

    def test_gateway_matches_ethos_and_workload_patch_consumes_one_key(self):
        self.assertEqual(render(PREPARE / "gateway"), render("apps/devhub-home/overlays/ethos-preparation"))
        for directory in ("argocd", "apps/devhub-home/overlays/prod", "apps/devhub-home/overlays/ethos-preparation"):
            self.assertNotIn(b"serendipity", render(directory))
        operations, = yaml_documents((PREPARE / "web-secret.patch.yaml").read_bytes())
        self.assertEqual(operations, [
            {"op": "test", "path": "/spec/template/spec/containers/2/name", "value": "web"},
            {"op": "add", "path": "/spec/template/spec/containers/2/env/-",
             "value": {"name": sync.DESTINATION_KEY, "valueFrom": {"secretKeyRef": {
                 "name": "devhub-serendipity", "key": sync.DESTINATION_KEY, "optional": True,
             }}}},
        ])


if __name__ == "__main__":
    unittest.main()
