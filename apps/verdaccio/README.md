# 비공개 npm 레지스트리

Argo CD의 `verdaccio-prod`가 OCI k3s의 `packages` 네임스페이스에 배포한다. `https://packages.youngwon.me/`에서는 `@youngwon/*` 패키지만 제공한다. `reader`는 설치용이고 `publisher`는 발행과 설치 권한을 가진다. 계정은 운영자가 생성한다. 패키지를 내리거나 외부 npm 레지스트리로 프록시하는 경로는 닫혀 있다.

## 배포

1. 기존 OCI Vault의 `verdaccio-htpasswd`에 두 새 계정의 bcrypt 해시를 저장한다. 운영 checkout에서 Terraform 저장소의 `vault-secret-value.py seed`에 보호된 해시 파일을 표준 입력으로 넘기고, 기존 Vault import 절차로 메타데이터를 채택한다. 이미 있는 비밀은 별도 회전 절차를 따른다.
2. 기존 `oci-vault` ClusterSecretStore를 [OCI 적용 가이드](../../docs/oci-k3s-apply-guide.md)대로 적용한다. External Secrets Operator가 `packages/verdaccio-auth`를 관리한다.
3. `verdaccio-prod`를 동기화한다. ExternalSecret, StatefulSet, 5Gi `local-path` PVC가 준비되었는지 확인한다. PVC에는 패키지와 토큰 서명 키가 함께 저장된다. 백업이나 노드 이전 시 PVC 전체를 보존한다.
4. Cloudflare `youngwon.me` zone에 `packages.youngwon.me`의 DNS-only A 레코드를 기존 OCI Traefik origin으로 추가한다. cert-manager의 `packages-youngwon-me-tls`가 Ready이고 origin HTTPS의 호스트 검증이 통과하면 해당 레코드의 프록시를 적용한다. 기존 zone TLS 설정을 사용한다.
5. 공개 HTTPS로 `/-/ping`과 인증된 `/-/whoami`를 확인한다. 인증 없는 `@youngwon/*` 메타데이터 및 tarball 요청과 등록 요청은 거부되어야 한다. Traefik이 전달한 `Cache-Control: private, no-store`도 확인한다. `/-/ping`은 상태만 반환하는 공개 헬스체크다.

## 클라이언트 인증

발급한 API 토큰의 유효 기간은 90일이다. `publisher` 토큰은 표준 입력으로 비공개 `yw7148/youngwon-api-contracts` 저장소의 `portfolio-npm` 환경에 있는 Actions secret `YOUNGWON_NPM_PUBLISH_TOKEN`에 설정한다. `reader` 토큰은 설치 담당자가 액세스할 수 있는 로컬 비밀 저장소에 저장한다. 재발급 시 각 비밀 저장소의 토큰을 갱신한다.

설치 프로젝트의 npm 설정은 범위와 인증 호스트를 각각 명시한다. 공개 의존성은 npm 기본 레지스트리에서 받는다.

```ini
@youngwon:registry=https://packages.youngwon.me/
//packages.youngwon.me/:_authToken=${YOUNGWON_NPM_READ_TOKEN}
```

패키지 발행과 원본 GitHub Release 관리는 계약 저장소에서 수행한다.
