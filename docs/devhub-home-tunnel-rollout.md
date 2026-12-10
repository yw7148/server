# Devhub 홈 단일 클러스터 운영 경로 (활성 계획)

2026-12-10 사용자 결정에 따라 기존 OCI-to-home mTLS bridge / 30881 계획은 이번 승격에서 실행하지 않는다. OCI ESO, Vault, 홈 PKI, Argo Application 및 공유 설정은 보존하고 정리는 별도 범위로 수행한다.

    devhub.youngwon.me (Vercel) → auth.youngwon.me (기존 OCI Auth, devhub-web PKCE)
                                → devhub-api.youngwon.me (Cloudflare HTTPS)
                                   → dedicated outbound Tunnel cloudflared (home k3s)
                                   → devhub-home-gateway:80 (home ClusterIP)
                                   → devhub:8080 (home ClusterIP; gateway mode)
                                   → Hermes localhost (기존 credentials.gateway)

- 전용 Tunnel: devhub-home-prod, remote config. Cloudflare Free Plan 0 USD 및 실제 tunnel 생성 권한 확인. 기존 cloudflared service/Deployment 없음. [Cloudflare Tunnel](https://developers.cloudflare.com/tunnel/) 및 [published applications](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/routing-to-tunnel/) 문서 기준 HTTP publication 가능, 별도 paid Access seat 사용하지 않음. DNS 및 tunnel route 공개는 마지막 게이트 이후.
- 현재 tunnel ingress는 catch-all http_status:404만 설정한다. 최종 설정은 아래 한 hostname만 Gateway에 전달하고 나머지는 404로 닫는다; Gateway가 Host 기반 검증을 수행하도록 Origin Host를 명시한다.

      {"config":{"ingress":[{"hostname":"devhub-api.youngwon.me","service":"http://devhub-home-gateway.devhub.svc.cluster.local:80","originRequest":{"httpHostHeader":"devhub-api.youngwon.me"}},{"service":"http_status:404"}]}}

- 홈 Secret devhub-tunnel-token의 token은 전용 tunnel connector credential만, devhub-home-gateway-owner는 사용자 확정 owner subject만. 값은 Git/로그에 넣지 않는다. Cloudflare account-management credential은 Pod에 주입하지 않는다. Docker Hub 읽기 전용 devhub-registry는 CI push credential과 분리한다.
- 앱 devhub-home-prod는 수동 sync, namespace devhub. Gateway 및 cloudflared 모두 nonroot, service account token 없음, digest 고정. Gateway는 내부 ClusterIP만, cloudflared는 외부 inbound service/NodePort/Ingress 없음. OCI Auth 및 Portfolio는 그대로 유지한다.
- Backend의 gateway-mode 라벨(app=devhub, devhub.youngwon.me/auth-mode=gateway)에는 동일 peer의 namespaceSelector devhub + Pod selector app.kubernetes.io/name=devhub-home-gateway만 TCP 8080을 허용한다. Legacy Python Pod는 이 allow 격리 선택에서 제외되어 30880이 최종 backend cutover까지 유지된다. 기존 bridge allow 정책은 실행하지 않으며 실제 live old bridge policy/Pod 부재를 확인한다.
- Gateway ingress는 cloudflared Pod에만 TCP 8081 허용. Cloudflared egress는 Gateway, cluster DNS 및 public IPv4 outbound TCP/UDP 7844와 TCP443 prechecks만 허용하며 private/cluster/host CIDR은 제외한다. 노드 관리자/라벨 권한은 기존 신뢰 경계이며 임의 사용자 Pod 생성·label 변경 권한은 허용하지 않는다.
- Auth/Gateway 계약은 기존 검증된 Gateway 0.0.4 digest를 유지: public GET /api/summary, owner 전용 GET/POST /api/tasks, issuer/서명/만료/audience devhub-api 및 owner subject 검사, Authorization/X-User-Id 제거, 정확한 frontend origin CORS. 다른 host/path/메서드는 전달하지 않는다. Hermes key는 Gateway/Tunnel에 주입하지 않는다.

## 단계별 운영 순서

1. Home Gateway/Tunnel GitOps CI·render 및 home API server dry-run; 두 최소 Secret, dedicated tunnel catchall 404, API DNS 없음 확인. 수동 sync, Gateway 내부 summary readiness 및 tunnel connector Ready/Healthy 확인.
2. 운영 legacy 서비스 selector와 겹치지 않는 일회용 테스트 target에 동일 ingress peer 계약을 적용한다. 실제 Gateway Pod→target 허용, cloudflared/일반 Pod→target 직접 차단, cloudflared→Gateway만 허용, 일반 Pod→Gateway 차단을 확인한다. 기존 Gateway 인증 통합 테스트 및 home 실제 무토큰/invalid token/CORS smoke; 실제 owner/non-owner signed JWT E2E는 승인된 계정으로 확인한다.
3. 현재 최신 후보 Docker Hub private index sha256:5afc7101f2689678705e4e73d8c80db69b0691b2a0dc3d2c0042995c046b808b, amd64 sha256:44a405b553ceb5531c505ae56d317e85520aec4a4225a7739faaa2cb826082cf, [run 48450948266](https://github.com/yw7148/devhub/actions/runs/48450948266), main c911b8e58aeadda2955991a4d5f74b22cd2dc3f0, tree 500d219a6cf798ad35957886d77ddc0fe7b4517e를 재확인한다. 홈 read-only pull Secret 및 실제 digest pull 성공 필요. [이전 runbook](devhub-gateway-rollout.md#홈-운영자-실행-명령)의 Docker Hub helper만 사용 가능하며 30881 방화벽 명령은 사용하지 않는다.
4. 기존 deploy=636e43e 상태, PVC 보존, fresh SQLite online backup/복원 integrity, 진행 중 작업 0을 Devhub 담당과 직전 확인하고 운영 담당 신호 후 명시적 promote를 한 번 실행한다. Argo wave -1의 ClusterIP/default deny, wave 0 새 Pod/healthz 및 digest, 30880 제거, Gateway만 backend 도달, cloudflared/일반 Pod 직접 차단을 확인한다. 실패하면 공개 유입을 닫은 상태에서 이전 tree로 복구하고 기존 owner 키 경로 및 PVC/데이터 상태를 재검증한다.
5. 모든 사설 검증 후 Tunnel configuration을 정확한 hostname + 404로 업데이트하고 재조회한 뒤 Cloudflare DNS에 해당 tunnel UUID의 .cfargotunnel.com 대상으로 proxied CNAME을 생성한다. API HTTPS/TLS, summary 200, 무토큰 401, wrong audience/비소유자 401/403, 정상 owner 200, CORS/허용 외 route 차단을 실제 확인. 이후에만 frontend/Blog/Portfolio 공개 링크를 활성화한다. 실패하면 신규 API DNS와 route만 닫고 catchall 404로 되돌린다.
6. 실제 owner 로그인과 Hermes 작업은 사용자 승인 받은 최소 작업으로 검증하고, 기존 OCI bridge/PKI/Vault의 별도 정리 계획은 안정화 후 제안한다.

## 현재 준비

- Tunnel account Free Plan, dedicated remote tunnel 생성 성공, catchall 404 조회 및 connector token 홈 Secret 생성 완료. Owner seed 파일의 기존 검증값을 홈 전용 Secret로 직접 주입했으나 값은 출력하지 않았다.
- 30881 guard는 적용하지 않았고 legacy 30880 운영 경로 및 공유 OCI 리소스는 유지한다. 프론트 HTTPS /, /workspace, /auth/callback은 200; API DNS는 아직 없음.

## 실제 승격 및 공개 edge 검증 (2026-12-10 KST)

- server [#20](https://github.com/yw7148/server/pull/20) f786a2b 병합 및 CI 성공. Home devhub-home-prod 수동 sync Synced/Healthy, Gateway와 cloudflared 각 1/1 Ready; 실제 imageID는 선언 digest와 일치. 전용 tunnel healthy/4 connections. 전환 전 catch-all 404와 API DNS 없음 확인.
- 홈 devhub-registry type kubernetes.io/dockerconfigjson 확인 및 별도 read-only 자격으로 후보 Always pull/Node v24.24.0/imageID 일치, 일회용 Pod 정리 완료.
- 실제 홈 독립 target 테스트: Gateway Pod → target 200, cloudflared-label Job/일반 Job → target 차단; cloudflared-label Job → Gateway summary 200, 일반 Job → Gateway 차단. 실제 Gateway 무토큰/invalid POST 401, 정확한 CORS 200, 다른 origin 403. 동일 immutable Gateway image의 격리 synthetic signed JWT 및 mock upstream에서 무토큰·wrong audience/issuer/expiry/invalid 401, non-owner 403 및 upstream counter 불변, owner GET/POST 200과 Authorization/X-User-Id 제거 확인; 실제 사용자 토큰을 대신 사용하지 않음.
- Fresh SQLite backup 및 restore integrity ok, 직전 running=0 확인 후 Devhub [promote run 48462850890](https://github.com/yw7148/devhub/actions/runs/48462850890) 성공. Deploy/Argo 62e1e9bc8d456c0597ae30a29efca5c72456e89d Synced/Healthy, web/Hermes 2/2 Ready, 실제 web imageID 승인 Docker Hub digest 일치. 기존 두 PVC UID 및 Bound 유지; tasks/messages/running=1/4/0, legacy devhub-owner.service inactive/disabled.
- 최종 실제 backend ClusterIP:8080, 기존 30880 connection refused, default deny + devhub-from-home-gateway 정책만 backend를 선택. Gateway → 실제 /healthz 200, ordinary/cloudflared-label Jobs → 실제 ClusterIP 및 Pod IP:8080 차단, cloudflared-label Job → Gateway summary 200/무토큰 POST 401, ordinary → Gateway 차단. 일회용 Job/Pod/정책 정리 완료.
- 그 후 dedicated tunnel configuration은 devhub-api.youngwon.me 한 hostname만 home Gateway Service 및 fallback 404로 변경하고 proxied CNAME을 생성했다. 양 권위 NS 및 public resolver 응답 정상, 양 Cloudflare edge HTTPS/TLS 0 summary 200, 실제 tasks GET/POST 무토큰/invalid 401, allowed CORS 200/정확한 ACAO, other origin 403, 허용 외 route 비공개, CF-Cache-Status DYNAMIC. 기존 Auth discovery/JWKS 200, Portfolio 관리자 무토큰 401, Portfolio ko/en·Blog·Devhub frontend 200 유지. 로컬 DNS resolver의 기존 NXDOMAIN negative cache는 독립 public DNS/edge 실측과 구분한다.
- 실제 owner Google 로그인, 새 Hermes 작업 및 UI 공개 링크는 frontend 담당/사용자 승인된 E2E에서 별도 확인한다. 이 작업에서는 실제 owner 작업을 생성하지 않았다. OCI bridge/gateway Application은 manual OutOfSync/Missing으로 보존하며 실제 사용하지 않는다; 기존 OCI ESO/PKI/Vault와 관련 manifest 정리는 안정화 후 별도 범위에서 종속성/rollback을 확인하고 승인받는다.
