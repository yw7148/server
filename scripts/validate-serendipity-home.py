#!/usr/bin/env python3
"""Exercise the IAM and Secret patch contract with local fixtures only."""

import base64
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from copy import deepcopy
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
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
    "api_ip": "192.168.123.17", "api_port": 6443, "token_issuer": "fixture-issuer",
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
    return SimpleNamespace(secret_id=source, version_number=version, stages=stages,
                           secret_bundle_content=SimpleNamespace(content_type=content_type, content=value))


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


def invoke(home, fetch, write):
    with patch.object(sync.ssl, "SSLContext"):
        return sync.sync_once(home, os.getuid(), FIXTURE_HOST, FIXTURE_RUN, fetch, write, lambda: FIXTURE_TIME)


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

    def test_vault_adapter_uses_only_the_bound_key_identity_and_fixed_endpoint(self):
        client = Mock()
        fixture = bundle_fixture()
        client.get_secret_bundle.return_value.data = fixture
        oci = SimpleNamespace(
            signer=SimpleNamespace(Signer=Mock()),
            config=SimpleNamespace(from_file=Mock(side_effect=AssertionError("config lookup forbidden"))),
            secrets=SimpleNamespace(SecretsClient=Mock(return_value=client)),
            retry=SimpleNamespace(NoneRetryStrategy=Mock()),
        )
        binding = fixture_binding()
        with patch.dict(sys.modules, {"oci": oci}):
            self.assertIs(sync.bundle_content(binding, FIXTURE_PRIVATE_KEY), fixture)
        oci.config.from_file.assert_not_called()
        oci.signer.Signer.assert_called_once_with(
            binding["tenancy"], binding["user"], binding["fingerprint"],
            private_key_file_location=None, private_key_content=FIXTURE_PRIVATE_KEY,
        )
        client.get_secret_bundle.assert_called_once_with(
            FIXTURE_VAULT_SECRET_ID, version_number=1, retry_strategy=oci.retry.NoneRetryStrategy.return_value,
        )
        adapter = oci.secrets.SecretsClient.call_args
        self.assertIs(adapter.kwargs["signer"], oci.signer.Signer.return_value)
        self.assertEqual(adapter.kwargs["service_endpoint"], f"https://{sync.OCI_HOST}")
        self.assertFalse(client.base_client.session.trust_env)
        self.assertEqual(client.base_client.session.max_redirects, 0)
        client.base_client.session.close.assert_called_once()
        self.assertFalse(adapter.args[0]["log_requests"])

    def test_api_dials_the_selected_ip_and_keeps_the_tls_hostname(self):
        tls = Mock()
        conn = sync.PrivateAPIConnection(FIXTURE_APPROVAL["api_ip"], FIXTURE_APPROVAL["api_port"], tls)
        with patch.object(sync.socket, "create_connection") as dial:
            conn.connect()
            dial.assert_called_once_with((FIXTURE_APPROVAL["api_ip"], FIXTURE_APPROVAL["api_port"]), timeout=10)
            tls.wrap_socket.assert_called_once_with(dial.return_value, server_hostname=sync.KUBE_HOST)
        self.assertEqual(conn.host, sync.KUBE_HOST)

    def test_api_only_expects_metadata_and_never_reads_a_response_body(self):
        for status, media, succeeds in (
            (200, sync.METADATA, True), (200, "application/json", True),
            (200, "application/json;as=Secret;g=core;v=v1", False),
            (200, "text/html", False), (200, "", False),
            (302, sync.METADATA, False), (401, "", False), (403, "", False), (406, "", False),
            (409, "", False), (422, "", False), (500, "", False),
        ):
            with self.subTest(status=status, media=media), patch.object(sync, "PrivateAPIConnection") as connect:
                response = MagicMock(status=status)
                response.getheader.return_value = media
                response.read.side_effect = AssertionError(FIXTURE_ENCODED)
                response.__enter__.return_value = response
                connection = connect.return_value
                connection.getresponse.return_value = response
                payload = sync.make_patch(bundle_fixture(), FIXTURE_VAULT_SECRET_ID, FIXTURE_APPROVAL)
                if succeeds:
                    sync.patch_secret(FIXTURE_APPROVAL, Mock(), "token-fixture", payload)
                else:
                    with self.assertRaises(ValueError):
                        sync.patch_secret(FIXTURE_APPROVAL, Mock(), "token-fixture", payload)
                connection.request.assert_called_once()
                request = connection.request.call_args
                self.assertEqual(request.args, ("PATCH", sync.DESTINATION))
                self.assertEqual(json.loads(request.kwargs["body"]), payload)
                self.assertEqual(request.kwargs["headers"], {
                    "Authorization": "Bearer token-fixture",
                    "Content-Type": "application/json-patch+json",
                    "Accept": sync.METADATA,
                })
                response.read.assert_not_called()
                connection.close.assert_called_once()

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
                fetch.assert_called_once_with(fixture_binding(), FIXTURE_PRIVATE_KEY)
                self.assertEqual(write.call_count, 0 if break_at == "source" else 1)
                self.assertEqual(output.getvalue(), "")
                self.assertEqual(errors.getvalue(), "")
                self.assertNotIn(FIXTURE_ENCODED, (first or "") + second)
                if write.called:
                    self.assertEqual(write.call_args.args[2], fixture_token())
                self.assertEqual((root / sync.CONTROL / FIXTURE_RUN / "consumed").stat().st_size, 0)
                self.assertEqual((root / ".fixture-oci/key.pem").read_bytes(), FIXTURE_PRIVATE_KEY)

    def test_expiry_during_oci_read_never_sends_patch(self):
        with fixture_home() as (home, _):
            fetch, write = Mock(return_value=bundle_fixture()), Mock()
            with patch.object(sync.ssl, "SSLContext"):
                result = sync.sync_once(home, os.getuid(), FIXTURE_HOST, FIXTURE_RUN, fetch, write,
                                        Mock(side_effect=[FIXTURE_TIME, FIXTURE_TIME, FIXTURE_TIME + 115]))
            self.assertIn("run window", result)
            fetch.assert_called_once()
            write.assert_not_called()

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
