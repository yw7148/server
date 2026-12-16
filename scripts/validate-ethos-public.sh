#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

if command -v kustomize >/dev/null; then
  build=(kustomize build)
else
  build=(kubectl kustomize)
fi

"${build[@]}" apps/ethos-public/prepare > "$tmp/prepare.yaml"
"${build[@]}" argocd > "$tmp/argocd.yaml"

# Render all promotion stages using fixture references. No image pulls or cluster calls.
fixture_image='registry.example.invalid/ethos-public@sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef'
sed "s|@ETHOS_IMAGE@|$fixture_image|g" apps/ethos-public/templates/runtime.yaml.tmpl > "$tmp/runtime.yaml"
for stage in certificate route; do
  sed 's|@ETHOS_ORIGIN_HOST@|ethos.example.invalid|g' "apps/ethos-public/templates/$stage.yaml.tmpl" > "$tmp/$stage.yaml"
done
cat > "$tmp/kustomization.yaml" <<'YAML'
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
namespace: ethos-public
resources:
  - prepare.yaml
  - runtime.yaml
  - certificate.yaml
  - route.yaml
YAML
"${build[@]}" "$tmp" > "$tmp/candidate.yaml"

ruby -r open3 -ryaml - "$tmp" <<'RUBY'
dir = ARGV.fetch(0)
prepare, candidate, argo = %w[prepare candidate argocd].map do |name|
  YAML.load_stream(File.read(File.join(dir, "#{name}.yaml")))
end

abort "Ethos must remain unregistered" if argo.any? { |r| r.dig("spec", "source", "path").to_s.include?("ethos-public") }
abort "Unexpected prepare resources" unless prepare.map { |r| r.fetch("kind") }.sort ==
  %w[Job Namespace NetworkPolicy NetworkPolicy NetworkPolicy PersistentVolumeClaim]
abort "Unexpected activation resources" unless candidate.map { |r| r.fetch("kind") }.sort ==
  %w[Certificate Deployment IngressRoute Issuer Job Middleware Middleware Middleware Namespace NetworkPolicy NetworkPolicy NetworkPolicy NetworkPolicy PersistentVolumeClaim ServersTransport Service]
abort "Activation resources must be namespaced" unless candidate.all? do |resource|
  resource["kind"] == "Namespace" || resource.dig("metadata", "namespace") == "ethos-public"
end

find = ->(kind, name) { candidate.find { |r| r["kind"] == kind && r.dig("metadata", "name") == name }.fetch("spec") }
deny = find.call("NetworkPolicy", "default-deny")
abort "Workload needs default deny" unless deny["podSelector"] == {} &&
  deny["policyTypes"].sort == %w[Egress Ingress] && !deny.key?("ingress") && !deny.key?("egress")
abort "Seed egress must be scoped to the download job" unless find.call("NetworkPolicy", "seed-egress")
  .dig("podSelector", "matchLabels", "app.kubernetes.io/name") == "ethos-public-seed"

job = find.call("Job", "ethos-public-seed-0edcdef")
deployment = find.call("Deployment", "ethos-public")
abort "Expected a single Recreate Deployment" unless deployment["replicas"] == 1 && deployment.dig("strategy", "type") == "Recreate"
seed, web = [job, deployment].map { |r| r.dig("template", "spec") }
ethos_taint = { "key" => "workloads.youngwon.me/ethos-public", "operator" => "Equal", "value" => "true", "effect" => "NoSchedule" }
abort "Seed and runtime require the approved arm64 node and only its exact taint" unless [seed, web].all? do |pod|
  pod["automountServiceAccountToken"] == false &&
    pod.dig("nodeSelector", "kubernetes.io/arch") == "arm64" &&
    pod.dig("nodeSelector", "workloads.youngwon.me.node-restriction.kubernetes.io/ethos-public") == "true" &&
    pod["tolerations"] == [ethos_taint] && !pod["hostNetwork"]
end

ethos, model = %w[ethos ollama].map { |name| web["containers"].find { |c| c["name"] == name } }
seeder = seed.fetch("containers").first
token = ethos.fetch("env").find { |entry| entry["name"] == "ETHOS_SERVICE_TOKEN" }
abort "Ethos must fail closed on the dedicated namespace token" unless
  token == { "name" => "ETHOS_SERVICE_TOKEN", "valueFrom" => {
    "secretKeyRef" => { "name" => "ethos-public", "key" => "service-token", "optional" => false }
  } } && [ethos, model, seeder].none? { |container| container.key?("envFrom") }
abort "Image digests are required" unless [ethos, model, seeder].all? { |c| c["image"].match?(/@sha256:[a-f0-9]{64}\z/) }
abort "Ollama runtime must use the same image as the seed job" unless model["image"] == seeder["image"]
env = ->(container) { container.fetch("env").to_h { |entry| [entry["name"], entry["value"]] } }
abort "Mismatched or writable model cache" unless env.call(model).fetch("MODEL_DIGEST") == env.call(seeder).fetch("MODEL_DIGEST") &&
  web.fetch("volumes").find { |v| v["name"] == "models" }.dig("persistentVolumeClaim", "readOnly") == true
abort "Ollama must use loopback without cloud, a public port, or a service credential" unless
  env.call(model).values_at("OLLAMA_HOST", "OLLAMA_NO_CLOUD", "OLLAMA_NUM_PARALLEL") == ["127.0.0.1:11434", "1", "1"] &&
  env.call(ethos)["ETHOS_OLLAMA_URL"] == "http://127.0.0.1:11434" &&
  !model.key?("ports") && !env.call(model).key?("ETHOS_SERVICE_TOKEN")
abort "Ollama must retain the loaded model" unless env.call(model)["OLLAMA_KEEP_ALIVE"] == "-1"

shell, flags, script = model.dig("readinessProbe", "exec", "command")
fixture = 'ollama() { [ "$*" = "ps" ] || return 99; printf "%s\n" "$PS_OUTPUT"; return "$PS_STATUS"; }'
name = env.call(model).fetch("MODEL")
[
  ["#{name}  digest", "0", true],
  ["#{name}-other  digest", "0", false],
  ["NAME ID SIZE", "0", false],
  ["#{name}  digest", "1", false],
].each do |output, status, ready|
  _, _, result = Open3.capture3({ "MODEL" => name, "PS_OUTPUT" => output, "PS_STATUS" => status },
                               shell, flags, "#{fixture}\n#{script}")
  abort "Readiness may pass only if Ollama reports the exact running model" unless result.success? == ready
end

services = candidate.select { |r| r["kind"] == "Service" }
abort "Only the rewrite ClusterIP is allowed" unless services.length == 1 &&
  services.first.dig("spec", "type") == "ClusterIP" && services.first.dig("spec", "ports").map { |p| p["port"] } == [4174]

edge = find.call("IngressRoute", "ethos-public")
route = edge.fetch("routes").first
abort "Expected one HTTPS-only POST route with logging and tracing disabled" unless
  edge.fetch("routes").length == 1 && edge["entryPoints"] == ["websecure"] && edge.dig("tls", "secretName") == "ethos-public-tls" &&
  route["match"] == 'Host(`ethos.example.invalid`) && Method(`POST`) && Path(`/api/rewrite`)' &&
  route["observability"] == { "accessLogs" => false, "tracing" => false }
abort "Expected header overwrite, early rate limit, then body cap" unless
  route.fetch("middlewares").map { |middleware| middleware.fetch("name") } ==
    %w[ethos-public-headers ethos-public-rate ethos-public-body]
headers = find.call("Middleware", "ethos-public-headers").fetch("headers")
abort "Request caps must use a fixed scope and preserve no-store" unless
  find.call("Middleware", "ethos-public-body").dig("buffering", "maxRequestBodyBytes") == 2048 &&
  find.call("Middleware", "ethos-public-rate").fetch("rateLimit") == {
    "average" => 60, "period" => "1m", "burst" => 12,
    "sourceCriterion" => { "requestHeaderName" => "X-Ethos-Rate-Scope" }
  } &&
  headers.dig("customRequestHeaders", "X-Ethos-Rate-Scope") == "ethos-public" &&
  headers.dig("customResponseHeaders", "Cache-Control") == "no-store"

issuer = find.call("Issuer", "ethos-public-acme").fetch("acme")
cert = find.call("Certificate", "ethos-public")
solver = issuer.fetch("solvers").first
solver_ingress = solver.dig("http01", "ingress")
abort "Expected a namespaced, exact-host ACME issuer and ClusterIP solver" unless
  cert.fetch("issuerRef") == { "group" => "cert-manager.io", "kind" => "Issuer", "name" => "ethos-public-acme" } &&
  cert["dnsNames"] == ["ethos.example.invalid"] && cert["secretName"] == edge.dig("tls", "secretName") &&
  issuer.dig("privateKeySecretRef", "name") == "ethos-public-acme-account" && issuer["solvers"].length == 1 &&
  solver.dig("selector", "dnsNames") == cert["dnsNames"] &&
  solver_ingress.values_at("ingressClassName", "serviceType") == ["traefik", "ClusterIP"]
abort "ACME must use port 80 without route access logs or traces" unless
  solver_ingress.dig("ingressTemplate", "metadata", "annotations") == {
    "traefik.ingress.kubernetes.io/router.entrypoints" => "web",
    "traefik.ingress.kubernetes.io/router.observability.accesslogs" => "false",
    "traefik.ingress.kubernetes.io/router.observability.tracing" => "false"
  }
acme_policy = find.call("NetworkPolicy", "acme-from-traefik")
rewrite_ingress = find.call("NetworkPolicy", "rewrite-from-traefik").fetch("ingress").first
abort "Only Traefik may reach the solver on its expected port" unless
  acme_policy.dig("podSelector", "matchLabels") == { "acme.cert-manager.io/http01-solver" => "true" } &&
  acme_policy.fetch("ingress") == [{ "from" => rewrite_ingress.fetch("from"), "ports" => [{ "port" => 8089, "protocol" => "TCP" }] }]
puts "Ethos: offline render, token scope, scheduling, readiness, ACME, and route checks passed"
RUBY

bash scripts/validate-devhub-home-ethos.sh
