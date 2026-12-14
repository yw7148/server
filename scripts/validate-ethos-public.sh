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

ruby -ryaml - "$tmp" <<'RUBY'
dir = ARGV.fetch(0)
prepare, candidate, argo = %w[prepare candidate argocd].map do |name|
  YAML.load_stream(File.read(File.join(dir, "#{name}.yaml")))
end

abort "Ethos must remain unregistered" if argo.any? { |r| r.dig("spec", "source", "path").to_s.include?("ethos-public") }
abort "Unexpected prepare resources" unless prepare.map { |r| r.fetch("kind") }.sort ==
  %w[Job Namespace NetworkPolicy NetworkPolicy NetworkPolicy PersistentVolumeClaim]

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
abort "Runtime must be scheduled only on the approved arm64 node" unless [seed, web].all? do |pod|
  pod["automountServiceAccountToken"] == false &&
    pod.dig("nodeSelector", "kubernetes.io/arch") == "arm64" &&
    pod.dig("nodeSelector", "workloads.youngwon.me.node-restriction.kubernetes.io/ethos-public") == "true" &&
    !pod["hostNetwork"] && !pod.key?("tolerations")
end

ethos, model = %w[ethos ollama].map { |name| web["containers"].find { |c| c["name"] == name } }
seeder = seed.fetch("containers").first
abort "Image digests are required" unless [ethos, model, seeder].all? { |c| c["image"].match?(/@sha256:[a-f0-9]{64}\z/) }
abort "Ollama runtime must use the same image as the seed job" unless model["image"] == seeder["image"]
env = ->(container) { container.fetch("env").to_h { |entry| [entry["name"], entry["value"]] } }
abort "Mismatched or writable model cache" unless env.call(model).fetch("MODEL_DIGEST") == env.call(seeder).fetch("MODEL_DIGEST") &&
  web.fetch("volumes").find { |v| v["name"] == "models" }.dig("persistentVolumeClaim", "readOnly") == true
abort "Ollama must use loopback without cloud, a public port, or a service credential" unless
  env.call(model).values_at("OLLAMA_HOST", "OLLAMA_NO_CLOUD", "OLLAMA_NUM_PARALLEL") == ["127.0.0.1:11434", "1", "1"] &&
  env.call(ethos)["ETHOS_OLLAMA_URL"] == "http://127.0.0.1:11434" &&
  !model.key?("ports") && !env.call(model).key?("ETHOS_SERVICE_TOKEN")
services = candidate.select { |r| r["kind"] == "Service" }
abort "Only the rewrite ClusterIP is allowed" unless services.length == 1 &&
  services.first.dig("spec", "type") == "ClusterIP" && services.first.dig("spec", "ports").map { |p| p["port"] } == [4174]

edge = find.call("IngressRoute", "ethos-public")
route = edge.fetch("routes").first
abort "Expected one HTTPS-only POST route with logging and tracing disabled" unless
  edge.fetch("routes").length == 1 && edge["entryPoints"] == ["websecure"] && edge.dig("tls", "secretName") == "ethos-public-tls" &&
  route["match"] == 'Host(`ethos.example.invalid`) && Method(`POST`) && Path(`/api/rewrite`)' &&
  route["observability"] == { "accessLogs" => false, "tracing" => false }
abort "Missing request cap or no-store header" unless
  find.call("Middleware", "ethos-public-body").dig("buffering", "maxRequestBodyBytes") == 2048 &&
  find.call("Middleware", "ethos-public-headers").dig("headers", "customResponseHeaders", "Cache-Control") == "no-store"
puts "Ethos: offline render, scheduling, isolation, image pins, and route checks passed"
RUBY
