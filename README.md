# Youngwon Infrastructure

`youngwon.me` 서비스의 Kubernetes 배포 설정을 관리합니다. 홈 k3s에서 실행되는 Argo CD가 Git의 선언을 홈과 OCI k3s에 동기화합니다.

[저장소 구성](#저장소-구성) · [로컬 검증](#로컬-검증) · [운영 가이드](#운영-가이드)

```mermaid
flowchart TD
    git["Git의 배포 설정"] --> argo["Argo CD (홈 k3s)"]
    argo --> home["홈 k3s"]
    argo --> oci["OCI k3s"]
```

## 저장소 구성

| 경로 | 역할 |
| --- | --- |
| [`bootstrap/home-mgmt/`](bootstrap/home-mgmt/) | 홈 k3s에 Argo CD와 루트 Application을 설치합니다. |
| [`argocd/`](argocd/) | Argo CD Project와 Application의 소스 경로, 배포 대상, 동기화 정책을 정의합니다. |
| [`clusters/oci-prod/`](clusters/oci-prod/) | OCI 공통 네임스페이스와 인증서 구성을 관리합니다. |
| [`apps/`](apps/) | 서비스별 Kubernetes 매니페스트와 운영 오버레이를 관리합니다. |

[DevHub](apps/devhub-home/overlays/prod/)는 홈 k3s에, [Portfolio API](apps/portfolio/overlays/prod/), [Auth Server](apps/auth-server/), [Verdaccio](apps/verdaccio/)는 OCI k3s에 배포하도록 선언되어 있습니다. OCI 인스턴스, 데이터베이스, Vault 등 기반 리소스는 [Terraform 저장소](https://github.com/yw7148/terraform)에서 관리합니다.

## 로컬 검증

Kustomize를 설치한 뒤 저장소 루트에서 Argo CD 앱 목록과 Portfolio API 운영 오버레이를 렌더링할 수 있습니다. 두 명령은 로컬 파일만 읽습니다.

```sh
kustomize build argocd
kustomize build apps/portfolio/overlays/prod
```

PR에서는 [GitOps 검증 워크플로](.github/workflows/validate-gitops.yml)가 주요 매니페스트 렌더링과 DevHub SQLite 백업·복원을 검사합니다. 서비스를 추가할 때는 [앱 구성 가이드](apps/README.md)를 참고하세요.

## 운영 가이드

- [OCI k3s 적용 가이드](docs/oci-k3s-apply-guide.md)에 k3s 설치, Argo CD 클러스터 등록, 루트 Application 적용, Vault 연결 순서와 검증 방법이 있습니다. 노드 조인에 실패하면 [조인 문제 해결 절차](docs/oci-k3s-apply-guide.md#25-troubleshooting-wrong-node-join)를 참고하세요.
- 앱 목록은 [현재 Argo CD 선언](argocd/kustomization.yaml)을 기준으로 확인합니다. Portfolio 이미지 변경은 [운영 오버레이](apps/portfolio/overlays/prod/kustomization.yaml)의 태그를 PR에서 검토합니다.
- [DevHub 홈 배포 가이드](docs/devhub-home-tunnel-rollout.md)와 [SQLite 백업·복구 가이드](docs/devhub-sqlite-backup.md)에 배포 검증과 격리 복원 절차가 있습니다.
- [Auth Server 배포](apps/auth-server/README.md)와 [Verdaccio 배포](apps/verdaccio/README.md) 문서에서 서비스별 사전 준비와 검증 항목을 확인할 수 있습니다.
- [k3s·Argo CD 전환 설계](docs/k3s-argocd-migration-design.md#rollback-plan)에 당시 전환 단계별 롤백 계획이 기록되어 있습니다.

<details>
<summary>Portfolio 배포 확인 항목</summary>

Portfolio 프런트엔드는 Vercel에서 운영합니다. API의 공개 요청은 Gateway를 거치며, 백엔드 직접 접근은 NetworkPolicy로 제한합니다. Argo CD 동기화 시 Gateway, Ingress, NetworkPolicy, 백엔드 순서와 Secret 주입을 확인합니다. 백엔드 연결은 Gateway Pod에서 허용되고 일반 Pod에서는 차단되어야 합니다.

관리자 조회는 토큰 없음, 관리자 권한 없음, 유효한 관리자 권한의 경우 각각 `401`, `403`, `200`을 기대합니다. 문의 본문을 CLOB으로 전환할 때 이전 버전의 쓰기가 겹치지 않도록 백엔드 운영 오버레이는 `Recreate` 전략을 사용합니다.

</details>

애플리케이션 시크릿은 OCI Vault에 저장하고 External Secrets Operator를 통해 전달합니다. 토큰, kubeconfig, 내부 접속 주소와 Vault 식별자는 Git에 커밋하지 않습니다. Vault 연결 설정은 [적용 가이드](docs/oci-k3s-apply-guide.md#9-apply-oci-clustersecretstore)를 따라 환경변수로 렌더링합니다.

## 라이선스

별도 라이선스가 명시되어 있지 않습니다.
