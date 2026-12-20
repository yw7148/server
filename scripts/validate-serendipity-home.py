#!/usr/bin/env python3
"""Exercise the IAM and Secret patch contract with local fixtures only."""

import base64
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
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
FIXTURE_API_PORT = 6443
FIXTURE_VALUE = b"sk-fixture-serendipity-test-only"
FIXTURE_ENCODED = base64.b64encode(FIXTURE_VALUE).decode("ascii")
FIXTURE_APPROVAL = [FIXTURE_VAULT_SECRET_ID, FIXTURE_KUBE_UID, FIXTURE_RESOURCE_VERSION, str(FIXTURE_API_PORT)]
FIXTURE_RENDER = dict(zip(("source", "uid", "rv", "api_port"), FIXTURE_APPROVAL))
# Numeric examples for local rendering only. Neither endpoint is contacted.
FIXTURE_RENDER.update(api_ip="192.168.123.17", oci_ip="93.184.216.34")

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

    def test_suspended_template_arguments_stop_before_network(self):
        fetch, write = Mock(), Mock()
        with redirect_stderr(io.StringIO()):
            self.assertEqual(sync.run(["APPROVAL_REQUIRED"] * 4,
                                      fetch, write), 1)
        fetch.assert_not_called()
        write.assert_not_called()

    def test_patch_has_only_preconditions_and_one_data_replacement(self):
        fetch, write = Mock(return_value=bundle_fixture()), Mock()
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            self.assertEqual(sync.run(FIXTURE_APPROVAL, fetch, write), 0)
        fetch.assert_called_once_with(FIXTURE_VAULT_SECRET_ID)
        write.assert_called_once_with(FIXTURE_API_PORT, [
            {"op": "test", "path": "/metadata/uid", "value": FIXTURE_KUBE_UID},
            {"op": "test", "path": "/metadata/resourceVersion", "value": FIXTURE_RESOURCE_VERSION},
            {"op": "replace", "path": "/data/SERENDIPITY_OPENAI_SERVICE_KEY", "value": FIXTURE_ENCODED},
        ])
        self.assertEqual(output.getvalue(), "Sync confirmed\n")
        self.assertEqual(errors.getvalue(), "")

    def test_unapproved_source_and_invalid_value_do_not_write(self):
        for bundle in (
            bundle_fixture(source="fixture-unrelated-id"),
            bundle_fixture(stages=("PREVIOUS",)),
            bundle_fixture(stages="NOT_CURRENT"),
            bundle_fixture(version=FIXTURE_VERSION + 1),
            bundle_fixture(version=True),
            bundle_fixture(content_type="UNKNOWN"),
            bundle_fixture(""),
            bundle_fixture("ICAg"),
            bundle_fixture("bad!"),
            bundle_fixture(base64.b64encode(b"sk-admin-synthetic-test-value").decode()),
            bundle_fixture("a" * 4097),
        ):
            write = Mock()
            with redirect_stderr(io.StringIO()):
                self.assertEqual(sync.run(FIXTURE_APPROVAL, Mock(return_value=bundle), write), 1)
            write.assert_not_called()

    def test_failed_requests_hide_exception_details(self):
        failure = RuntimeError(FIXTURE_ENCODED + FIXTURE_VALUE.decode())
        for fail_source in (True, False):
            fetch = Mock(side_effect=failure) if fail_source else Mock(return_value=bundle_fixture())
            write = Mock(side_effect=failure)
            errors = io.StringIO()
            with redirect_stderr(errors):
                self.assertEqual(sync.run(FIXTURE_APPROVAL, fetch, write), 1)
            if fail_source:
                write.assert_not_called()
            self.assertNotIn(FIXTURE_ENCODED, errors.getvalue())
            self.assertNotIn(FIXTURE_VALUE.decode(), errors.getvalue())

    def test_stale_target_rejects_atomic_patch_without_overwriting(self):
        for uid, version in ((FIXTURE_KUBE_UID, "124"), ("replacement-fixture", FIXTURE_RESOURCE_VERSION)):
            document = {"metadata": {"uid": uid, "resourceVersion": version},
                        "data": {sync.DESTINATION_KEY: "previous-fixture"}}

            def write(port, payload):
                for item in payload:
                    _, field, key = item["path"].split("/")
                    if item["op"] == "test" and document[field][key] != item["value"]:
                        raise RuntimeError("Stale destination")
                    if item["op"] == "replace":
                        document[field][key] = item["value"]

            with redirect_stderr(io.StringIO()):
                self.assertEqual(sync.run(FIXTURE_APPROVAL, Mock(return_value=bundle_fixture()), write), 1)
            self.assertEqual(document["data"][sync.DESTINATION_KEY], "previous-fixture")

    def test_vault_adapter_pins_endpoint_version_and_transport(self):
        client = Mock()
        fixture = bundle_fixture()
        client.get_secret_bundle.return_value.data = fixture
        oci = SimpleNamespace(
            config=SimpleNamespace(from_file=Mock(return_value={
                "user": "fixture-user", "tenancy": "fixture-tenancy", "fingerprint": "fixture-fingerprint",
                "key_file": "untrusted-path", "region": "untrusted-region",
            })),
            secrets=SimpleNamespace(SecretsClient=Mock(return_value=client)),
            retry=SimpleNamespace(NoneRetryStrategy=Mock()),
        )
        with patch.dict(sys.modules, {"oci": oci}):
            self.assertIs(sync.read_bundle(FIXTURE_VAULT_SECRET_ID), fixture)
        self.assertEqual(len(client.mock_calls), 1)
        client.get_secret_bundle.assert_called_once_with(
            FIXTURE_VAULT_SECRET_ID, version_number=1, retry_strategy=oci.retry.NoneRetryStrategy.return_value,
        )
        self.assertEqual(oci.secrets.SecretsClient.call_args.kwargs["service_endpoint"], f"https://{sync.OCI_HOST}")
        self.assertFalse(client.base_client.session.trust_env)
        self.assertEqual(client.base_client.session.max_redirects, 0)
        config = oci.secrets.SecretsClient.call_args.args[0]
        self.assertEqual(config["region"], "ap-chuncheon-1")
        self.assertEqual(config["key_file"], "/oci/signing-key.pem")
        self.assertFalse(config["log_requests"])

    def test_kube_adapter_patches_one_object_and_never_reads_response(self):
        for status in (200, 307, 403, 404, 409, 422, 500):
            response = MagicMock(status=status)
            response.__enter__.return_value = response
            with (patch.object(sync, "HTTPSConnection") as connect,
                  patch.object(sync.Path, "read_text", return_value="fixture-token"),
                  patch.object(sync.ssl, "create_default_context") as tls):
                connection = connect.return_value
                connection.getresponse.return_value = response
                payload = sync.make_patch(bundle_fixture(), FIXTURE_VAULT_SECRET_ID,
                                          FIXTURE_KUBE_UID, FIXTURE_RESOURCE_VERSION)
                if status == 200:
                    sync.patch_secret(FIXTURE_API_PORT, payload)
                else:
                    with self.assertRaises(RuntimeError):
                        sync.patch_secret(FIXTURE_API_PORT, payload)
                tls.assert_called_once_with(cafile="/kube-api/ca.crt")
                connect.assert_called_once_with(sync.KUBE_HOST, port=FIXTURE_API_PORT,
                                                timeout=10, context=tls.return_value)
                connection.request.assert_called_once()
                request = connection.request.call_args
                self.assertEqual(request.args, ("PATCH", "/api/v1/namespaces/devhub/secrets/devhub-serendipity"))
                self.assertEqual(json.loads(request.kwargs["body"]), payload)
                self.assertEqual(request.kwargs["headers"]["Content-Type"], "application/json-patch+json")
                response.read.assert_not_called()
                connection.close.assert_called_once()

    def test_sync_manifests_are_inert_and_namespaced(self):
        documents = yaml_documents(render(PREPARE / "vault-sync"))
        self.assertCountEqual([item["kind"] for item in documents],
                              ["Job", "ConfigMap", "Role", "RoleBinding", "ServiceAccount", "NetworkPolicy"])
        self.assertTrue(all(item["metadata"]["namespace"] == "devhub" for item in documents))
        by_kind = {item["kind"]: item for item in documents}
        job = by_kind["Job"]["spec"]
        pod = job["template"]["spec"]
        container, = pod["containers"]
        name = "devhub-serendipity-vault-sync"
        self.assertTrue(job["suspend"])
        self.assertEqual(job["backoffLimit"], 0)
        self.assertEqual(job["podReplacementPolicy"], "Failed")
        self.assertEqual(pod["restartPolicy"], "Never")
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertFalse(pod["hostNetwork"])
        self.assertEqual(pod["dnsPolicy"], "None")
        self.assertEqual(pod["dnsConfig"], {"nameservers": ["127.0.0.1"]})
        self.assertEqual(pod["hostAliases"], [])
        self.assertEqual(container["terminationMessagePolicy"], "File")
        self.assertFalse(by_kind["ServiceAccount"]["automountServiceAccountToken"])
        self.assertEqual(pod["serviceAccountName"], name)
        self.assertEqual(container["args"], ["APPROVAL_REQUIRED"] * 4)
        self.assertTrue(container["securityContext"]["readOnlyRootFilesystem"])
        self.assertTrue(all(mount["readOnly"] for mount in container["volumeMounts"]))
        self.assertEqual(by_kind["Role"]["rules"], [
            {"apiGroups": [""], "resources": ["secrets"], "resourceNames": ["devhub-serendipity"], "verbs": ["patch"]},
        ])
        self.assertEqual(by_kind["RoleBinding"]["roleRef"]["kind"], "Role")
        self.assertEqual(by_kind["RoleBinding"]["roleRef"]["name"], name)
        self.assertEqual(by_kind["RoleBinding"]["subjects"],
                         [{"kind": "ServiceAccount", "namespace": "devhub", "name": name}])
        volumes = {volume["name"]: volume for volume in pod["volumes"]}
        self.assertCountEqual(volumes, ["script", "oci", "kube-api"])
        self.assertEqual(volumes["oci"]["secret"]["secretName"], name + "-oci")
        self.assertEqual(volumes["kube-api"]["projected"]["sources"][0]["serviceAccountToken"]["expirationSeconds"], 600)
        self.assertEqual(volumes["script"]["configMap"]["name"], by_kind["ConfigMap"]["metadata"]["name"])
        self.assertTrue(by_kind["ConfigMap"]["immutable"])
        self.assertEqual(by_kind["ConfigMap"]["data"]["sync.py"], (PREPARE / "vault-sync/sync.py").read_text())
        policy = by_kind["NetworkPolicy"]["spec"]
        self.assertEqual(policy["podSelector"]["matchLabels"], job["template"]["metadata"]["labels"])
        self.assertEqual(policy["ingress"], [])
        self.assertEqual(policy["egress"], [])

    def render_operator(self, fixture, *, mode=0o600, symlink=False):
        with TemporaryDirectory() as path:
            approval = Path(path) / "approval.json"
            approval.write_text(json.dumps(fixture))
            approval.chmod(mode)
            if symlink:
                link = approval.with_suffix(".link")
                link.symlink_to(approval)
                approval = link
            return subprocess.run(
                [sys.executable, str(PREPARE / "render-vault-sync.py"), "--approval", str(approval)],
                capture_output=True,
            )

    def test_operator_render_pins_two_routes_without_resuming_or_adding_resources(self):
        result = self.render_operator(FIXTURE_RENDER)
        self.assertEqual(result.returncode, 0, result.stderr)
        base = {d["kind"]: d for d in yaml_documents(render(PREPARE / "vault-sync"))}
        approved = {d["kind"]: d for d in yaml_documents(result.stdout)}
        self.assertEqual(set(approved), set(base))
        self.assertTrue(all(d["metadata"]["namespace"] == "devhub" for d in approved.values()))
        for kind in ("Role", "RoleBinding", "ServiceAccount", "ConfigMap"):
            self.assertEqual(approved[kind], base[kind])
        job = approved["Job"]["spec"]
        self.assertTrue(job["suspend"])
        pod = job["template"]["spec"]
        self.assertEqual(pod["containers"][0]["args"], FIXTURE_APPROVAL)
        self.assertEqual(pod["hostAliases"], [
            {"ip": FIXTURE_RENDER["api_ip"], "hostnames": [sync.KUBE_HOST]},
            {"ip": FIXTURE_RENDER["oci_ip"], "hostnames": [sync.OCI_HOST]},
        ])
        policy = approved["NetworkPolicy"]["spec"]
        self.assertEqual(policy["ingress"], [])
        self.assertEqual(policy["egress"], [
            {"to": [{"ipBlock": {"cidr": FIXTURE_RENDER[ip] + "/32"}}],
             "ports": [{"port": port, "protocol": "TCP"}]}
            for ip, port in (("api_ip", FIXTURE_API_PORT), ("oci_ip", 443))
        ])
        self.assertEqual(policy["podSelector"]["matchLabels"], job["template"]["metadata"]["labels"])

    def test_operator_render_rejects_unsafe_metadata_without_disclosing_it(self):
        cases = (
            ({**FIXTURE_RENDER, "oci_ip": "169.254.169.254"}, 0o600, False),
            ({**FIXTURE_RENDER, "oci_ip": "224.0.0.8"}, 0o600, False),
            ({**FIXTURE_RENDER, "oci_ip": "93.184.216.0/24"}, 0o600, False),
            ({**FIXTURE_RENDER, "api_ip": "127.0.0.1"}, 0o600, False),
            ({**FIXTURE_RENDER, "api_port": "53"}, 0o600, False),
            ({**FIXTURE_RENDER, "rv": "APPROVAL_REQUIRED"}, 0o600, False),
            ({**FIXTURE_RENDER, "source": "fixture-invalid"}, 0o600, False),
            ({**FIXTURE_RENDER, "version": "2"}, 0o600, False),
            (FIXTURE_RENDER, 0o644, False),
            (FIXTURE_RENDER, 0o600, True),
        )
        for fixture, mode, symlink in cases:
            result = self.render_operator(fixture, mode=mode, symlink=symlink)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stdout, b"")
            self.assertEqual(result.stderr, b"Render blocked: check protected approval metadata and local Kustomize\n")

    def test_admission_example_is_fail_closed_without_widening_scope(self):
        policy, binding = yaml_documents((PREPARE / "vault-sync-admission.yaml").read_bytes())
        self.assertEqual(policy["kind"], "ValidatingAdmissionPolicy")
        self.assertEqual(policy["spec"]["failurePolicy"], "Fail")
        self.assertEqual(policy["spec"]["matchConstraints"]["resourceRules"], [{
            "apiGroups": [""], "apiVersions": ["v1"], "operations": ["UPDATE"],
            "resources": ["secrets"], "resourceNames": ["devhub-serendipity"], "scope": "Namespaced",
        }])
        self.assertIn("system:serviceaccount:devhub:devhub-serendipity-vault-sync",
                      policy["spec"]["matchConditions"][0]["expression"])
        expression, metadata = [rule["expression"] for rule in policy["spec"]["validations"]]
        self.assertIn("object.data.size() == oldObject.data.size()", expression)
        self.assertIn("object.data[k] == oldObject.data[k]", expression)
        self.assertIn("object.metadata.resourceVersion == oldObject.metadata.resourceVersion", metadata)
        self.assertEqual(binding["spec"]["validationActions"], ["Deny"])
        self.assertEqual(binding["spec"]["matchResources"]["namespaceSelector"]["matchLabels"],
                         {"kubernetes.io/metadata.name": "devhub"})
        self.assertEqual(binding["spec"]["policyName"], policy["metadata"]["name"])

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
