# Serendipity 홈 Vault 동기화

기본 Kustomization은 모든 ingress·egress를 닫은 중지 Job을 렌더한다. 운영자 렌더도 Job을 중지 상태로 유지하며 Argo 또는 운영 오버레이에서 참조하지 않는다. 실행 권한은 `devhub`의 전용 서비스 계정으로, `devhub-serendipity`에 대한 `patch` 한 가지다. OCI는 승인된 한 ID의 `GetSecretBundle`과 버전 1을 고정해서 요청한다. 응답의 ID·버전·`CURRENT`가 모두 일치할 때만 지정된 데이터 항목을 바꾼다. [OCI Secret Retrieval API](https://docs.oracle.com/en-us/iaas/tools/python/latest/api/secrets/client/oci.secrets.SecretsClient.html)

## 실행 전 소유자 확인

- 전용 서비스 계정의 유효 권한을 대상 `patch` 허용과 `get`·`list`·`watch`·다른 Secret의 `patch`·다른 네임스페이스의 접근 거부로 확인한다. 상위 바인딩과 서비스 계정 토큰 발급, 전용 이미지·스크립트·Job 수정, 다른 Pod의 부트스트랩 Secret 마운트 및 전용 Pod의 로그·exec 가능 주체도 확인한다. 기존 권한을 변경해야 하면 별도로 검토한다.
- [별도 admission 예제](vault-sync-admission.yaml)는 전용 서비스 계정의 지정 Secret UPDATE에만 적용된다. 대상 키를 추가·삭제하거나 다른 키, 타입, 라벨·애노테이션·소유 참조·finalizer를 바꾸는 요청을 거부한다. API 등록과 바인딩은 클러스터 소유자 작업이다. 검증 오류를 거부하는지, 유효한 패치는 허용되는지, 다른 주체·네임스페이스는 이 정책의 영향을 받지 않는지 동일 버전의 격리 환경에서 합성 값으로 확인한다. 대상 요청 및 부트스트랩 등록에 매치하는 기존 admission 웹훅과 정책의 본문·감사 주석 취급도 확인한다. 본문을 받는 외부 웹훅 또는 검증되지 않은 로깅 경로가 있으면 중지한다. [Kubernetes ValidatingAdmissionPolicy](https://kubernetes.io/docs/reference/access-authn-authz/validating-admission-policy/)
- API 서버·프록시·감사 수집기의 규칙을 운영자가 확인한다. 동기화의 지정 `patch`와 운영자의 전용 Secret 부트스트랩이 각각 처음 매치하는 감사 규칙은 `Metadata`를 사용하고, 본문·인증 헤더·상태 메시지에 값이 남지 않는지 확인한다. 거부, 충돌 및 성공을 합성 값으로 검사하며 수집 결과는 동작·상태·개수만 남긴다. 이 조건을 확인할 수 없으면 실행하지 않는다. [Kubernetes 감사 정책](https://kubernetes.io/docs/tasks/debug/debug-cluster/audit/#audit-policy)
- 승인된 사설 API 리스너의 정확한 IPv4 및 포트, OCI 공식 춘천 Secrets 호스트에 대한 현재 공개 A 레코드 한 개를 고른다. API 인증서에는 `kubernetes.default.svc`가 필요하다. 두 호스트는 Pod의 hosts 파일에서 고정하므로 DNS egress가 필요하지 않다. 포트를 넓히거나 OSN 대역 전체를 허용하지 않는다. 두 주소만 TCP로 연결되는지 실제 CNI와 같은 조건의 합성 Pod에서 확인한다. 네임스페이스 정책은 합집합이므로 전용 Pod를 선택하는 다른 허용 정책이 없는지 확인한다. 노드·링크 로컬·메타데이터 주소, 클러스터의 다른 서비스, IPv6와 임의 외부 주소도 차단을 확인한다. CNI의 로컬 노드 예외나 API 서비스 NAT 때문에 적용 범위를 증명할 수 없으면 소유자가 기존 방화벽/CNI 경계를 검토하기 전까지 중지한다. [Kubernetes NetworkPolicy](https://kubernetes.io/docs/concepts/services-networking/network-policies/) · [OCI 지역 엔드포인트](https://docs.oracle.com/en-us/iaas/api/)
- 이미지가 지정된 amd64 다이제스트로 뜨고, `podReplacementPolicy: Failed`와 `suspend`가 API에서 지원되는지 격리 환경에서 확인한다. 성공·실패 시 Job 로그는 고정 메시지만 남긴다. 같은 Job을 실패 후 자동 또는 수동으로 재개하지 않는다.

기존 감사 설정에서 동기화 패치에 매치하는 최소 규칙은 다음과 같다. 부트스트랩 생성은 컬렉션 URL에서 이름을 판별할 수 없으므로 승인된 운영자와 devhub Secret 생성으로 따로 좁힌다.

```yaml
- level: Metadata
  users: ["system:serviceaccount:devhub:devhub-serendipity-vault-sync"]
  verbs: ["patch"]
  namespaces: ["devhub"]
  resources:
    - group: ""
      resources: ["secrets"]
      resourceNames: ["devhub-serendipity"]
```

## 운영자 전용 부트스트랩

소유자가 기존 홈 전용 파일을 Kubernetes Secret으로 전달할지 결정한다. 전달이 승인되면 소유자만 이미 등록된 설정과 개인키를 별도 `devhub-serendipity-vault-sync-oci`에 `config`, `signing-key.pem` 두 파일로 등록한다. 운영자 보호 셸에서 실제 파일 경로는 환경 변수로 받아 `-n devhub create secret generic devhub-serendipity-vault-sync-oci --from-file=config="$OCI_SYNC_CONFIG" --from-file=signing-key.pem="$OCI_SYNC_KEY" -o name`을 승인된 Kubernetes CLI에 전달할 수 있다. Secret이 이미 존재하면 중지한다. 보호된 홈 원본을 그대로 유지하고 설정·키 원문, 렌더된 Secret, 명령 추적이나 클라이언트 디버그 출력을 남기지 않는다. 먼저 저장 시 암호화, 백업·복구에서의 동일한 보호 및 부트스트랩을 마운트할 수 있는 주체를 확인한다.

대상 Secret에 기존 정상 값이 있으면 보존한다. 대상이 실제로 없고 웹 참조 전이라면 소유자가 승인된 별도 단계에서 지정 데이터 항목 하나를 빈 값으로 미리 만들 수 있다. 대상 UID/resourceVersion은 API에 `Accept: application/json;as=PartialObjectMetadata;g=meta.k8s.io;v=v1`만 요청해 확인한다. 메타데이터 협상이 실패하면 일반 Secret 조회로 전환하지 않는다. 값 열람 없이 이전 정상 복구 경로와 승인된 버전도 먼저 확보한다. [Kubernetes 메타데이터 조회](https://kubernetes.io/docs/reference/using-api/api-concepts/#metadata-only-fetches)

## 렌더, 실행 및 중지

1. 소유자 전용 `0600` JSON 파일을 Git 밖에 준비한다. 문자열 필드는 `source`(승인된 Vault ID), `uid`, `rv`, `api_ip`, `api_port`(`443` 또는 `6443`), `oci_ip` 여섯 개다. 키, 인증 파일 경로 및 Secret 데이터는 담지 않는다. 보호된 로컬 경로에 `python3 render-vault-sync.py --approval "$SYNC_APPROVAL"` 출력을 보관한다. 렌더는 클러스터와 통신하지 않으며 Secret 객체를 생성하지 않는다.
2. 별도 운영 승인 후 이름이 겹치는 리소스가 없음을 확인하고 렌더된 전용 리소스만 새로 등록한다. 이름 충돌이나 일부 등록 실패가 있으면 중지한다. Job이 중지 상태임을 확인한다. 정확한 두 `/32`와 포트, 선택자, 전용 권한 및 admission 적용을 다시 대조한다. 신규 Job과 정책이 적용된 뒤에만 별도 신호로 한 번 실행한다. 운영 Job과 실제 값을 시험용으로 쓰지 않는다.
3. Job 상태와 감사 메타데이터로 패치 결과를 확인한다. 응답 본문과 오류 본문은 진단에 쓰지 않는다. UID나 resourceVersion이 바뀌었거나 OCI의 고정 IP가 바뀌었거나 결과가 미확인이면 중지한다. UID/resourceVersion 검사는 한 JSON Patch에 포함돼 기존 항목을 원자적으로 보존한다. 미확인 응답 이후에는 대상 메타데이터와 감사 상태를 대조해 상태를 먼저 판정한다.
4. 중지나 정리 시 전용 Job을 먼저 멈추고 Pod가 종료된 뒤 전용 바인딩·부트스트랩 제거와 네트워크 정책 정리를 소유자가 검토한다. 대상 Secret, 기존 웹 배포, Gateway, 백업은 그대로 유지한다. 교체가 확인된 뒤 문제가 생기면 승인된 복구 출처에서 이전 정상 값을 되돌리는 별도 조치를 사용한다. 새 웹 롤아웃과 생성 활성화는 별도 단계다.
