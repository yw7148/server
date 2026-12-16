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

"${build[@]}" apps/devhub-home/overlays/prod > "$tmp/prod.yaml"
"${build[@]}" apps/devhub-home/overlays/ethos-preparation > "$tmp/prepared.yaml"

ruby -ryaml - "$tmp" <<'RUBY'
prod, prepared = %w[prod prepared].map do |name|
  YAML.load_stream(File.read(File.join(ARGV.fetch(0), "#{name}.yaml")))
end

def gateway(resources)
  deployment = resources.find do |resource|
    resource["kind"] == "Deployment" &&
      resource.dig("metadata", "namespace") == "devhub" &&
      resource.dig("metadata", "name") == "devhub-home-gateway"
  end
  deployment.fetch("spec").dig("template", "spec", "containers").find do |container|
    container["name"] == "gateway"
  end
end

production_container = gateway(prod)
prepared_container = gateway(prepared)
tokens = {
  "ETHOS_SERVICE_TOKEN" => "ethos-service",
  "ETHOS_INTERNAL_TOKEN" => "ethos-internal",
}
expected_refs = tokens.map do |key, name|
  {
    "name" => key,
    "valueFrom" => {
      "secretKeyRef" => { "name" => name, "key" => key, "optional" => true },
    },
  }
end
refs, other_env = prepared_container.fetch("env").partition { |entry| tokens.key?(entry["name"]) }
abort "Expected both optional Ethos Secret references on the Gateway" unless
  refs.sort_by { |entry| entry["name"] } == expected_refs.sort_by { |entry| entry["name"] }
prepared_container["env"] = other_env

image = prepared_container.fetch("image")
abort "Gateway image must use the existing repository and a fixed digest" unless
  image.match?(%r{\A(?:docker\.io/)?yw7148/gateway-server(?::[^@]+)?@sha256:[0-9a-f]{64}\z})
inherited_image = image == production_container.fetch("image")
prepared_container["image"] = production_container.fetch("image")

abort "Preparation must differ from production only in the Gateway Ethos env and image pin" unless prepared == prod
puts "DevHub home Ethos: isolated optional Secret references, matching resources, and pinned Gateway image (#{inherited_image ? 'inherited' : 'candidate'})"
RUBY
