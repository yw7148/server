# Serendipity 홈 Vault 일회 동기화

기존 등록 키를 이미 보유한 홈 호스트의 비관리자 OS 계정에서 실행한다. 준비 매니페스트는 `devhub`의 전용 ServiceAccount·Role·RoleBinding 세 객체만 렌더한다. Role이 허용하는 동작은 `devhub-serendipity`에 대한 `patch`다. Argo 앱과 운영 오버레이는 이 경로를 참조하지 않는다. 이전 Job, 네트워크 렌더러, Kubernetes 개인키 등록 경로 및 별도 VAP는 제거했다.

## 임시 계정 격리 시험

이 시험은 가짜 입력과 로컬 모의 서버로만 동작한다. 기존 `sync.py`의 승인·만료 판정, TLS 처리, 버전 검사와 조건부 패치 코드를 사용한다. 실제 서명과 외부 통신은 수행하지 않는다. 운영용 홈 입력 경로와 임시 계정용 시험 경로는 독립적이며 한쪽이 실패해도 다른 쪽을 실행하지 않는다.

저장소 루트에서 다음 명령으로 관리 권한 없이 검사할 수 있다. 첫 명령은 macOS 또는 Linux에서 Python 3과 OpenSSL로 실행한다. 두 번째 명령은 Linux에서 systemd 설정 문법만 검사한다.

```sh
python3 -I -B scripts/test-serendipity-isolated.py -v
python3 -I -B scripts/test-serendipity-isolated.py --check-unit
```

- 시험 실행기는 전용 임시 디렉터리에서 가짜 승인과 표시 파일을 만들고 실행 표시를 한 번만 기록한다. 각 서버가 서로 다른 임시 인증서를 사용한다. 정상 흐름은 첫 서버에 GET 한 번, 둘째 서버에 PATCH 한 번이다.
- `isolated.py`는 이름이 정해진 읽기 전용 파일 두 개와 이미 연결된 Unix 스트림 두 개만 받는다. 파일 소유자·권한·장치·파일 번호와 스트림 역할·상대 경로를 검증한다. TLS 이름은 두 개의 고정된 `.invalid` 이름이다. 입력에 들어 있는 예시 IP로 연결하지 않는다.
- 잘못된 상대를 넘겨주는 부정 시험에서는 시험 실행기가 별도 로컬 수신기에 연결해 잘못된 스트림을 건넨다. 동기화 도구는 HTTP 전송 전에 이를 거절해야 한다. 실제 임시 서비스 설정은 두 경로 외의 입력 자체를 거절한다.
- 승인·토큰 만료, 조회 후 기한 초과, 잘못된 인증서, 버전 불일치, 리디렉션, 이미 채운 대상과 버전 충돌을 검사한다. PATCH 이후 응답 형식이 예상과 다르면 결과를 미확인으로 남긴다. 자동 재전송은 없다.

소유자가 별도로 승인한 홈 시험은 검토한 파일이 고정된 환경에서 `scripts/test-serendipity-isolated.py --systemd`로 실행한다. 시스템 관리자가 실행기를 시작하고 [DynamicUser](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html#DynamicUser=)가 생성한 임시 계정에서 하위 프로세스가 동작한다. [OpenFile](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html#OpenFile=)로 두 모의 서버에 미리 연결하고, 임시 계정에서 새 소켓 생성·연결·수신과 관리자 홈 접근을 차단한다. 코드만 읽기 전용으로 마운트한다. 최대 실행 시간은 20초이며 재시작하지 않는다.

하위 프로세스는 종료 코드 0, 고정 성공 문구 한 줄과 빈 표준 오류를 모두 충족해야 한다. 실행기가 `PASS dynamic account, synthetic TLS GET=1 PATCH=1 new sockets denied`와 `PASS cleanup`을 모두 보고했는지 확인한다. 실행기는 시험 단위와 동적 사용자·그룹의 소멸, 임시 디렉터리 삭제를 확인한다. 미확인 시 재실행하지 않는다.

## 실제 연결 전 검토

현재 `isolated.py`는 시험 전용이다. 모의 서버 이름을 운영 이름으로 치환하거나 기존 관리 계정에서 바로 `sync.py`를 실행하면 안 된다. 후자는 홈 파일의 소유자를 검사하고 직접 TCP 연결을 연다. 시험에서 확인한 임시 계정 격리와 연결 제한을 이 경로가 자동으로 상속하지 않는다.

아래 검토는 실제 키, 토큰 발급, 권한 변경 없이 시작한다. 운영 자료는 보호된 관리 환경에 두고 검토 기록에는 시각, 배포·정책 버전, 시험 종류, 성공·거부 건수와 판정만 남긴다. 주소·식별자·헤더·본문·감사 원문을 PR이나 로그에 첨부하지 않는다. 미확인 항목이 있으면 승인 파일을 만들지 않는다.

| 검토할 경계 | 필요한 근거 | 중단 조건 |
| --- | --- | --- |
| 송신 경로 | 독립적으로 확인한 춘천 Vault 호스트와 지정 IPv4의 TCP 443, 사설 API 호스트와 지정 IPv4의 TCP 443 또는 6443 중 한 포트만 허용한다. 두 구간의 SNI와 신뢰 체인을 각각 대조한다. | 주소 대역 확인만 완료됐거나 호스트 수준에서 제3 목적지·다른 포트·DNS·프록시 차단을 확인할 수 없다. |
| 임시 계정 | 입력 파일 소유자와 실행자, 승인 1회 소비 주체 및 두 연결의 소유자를 구분한다. 관리 홈과 관리자용 소켓·파일은 보이지 않아야 한다. | 운영 서명과 인증을 맡길 격리 경로가 없거나 실제 입력을 시험 경로에 넘겨야 한다. |
| 감사·수집 | 아래 두 작업의 최초 적용 규칙과 수집 경로를 각각 대조한다. 정책 밖 복제본, 상태 메시지, 예외와 추적 출력도 검사한다. | 증거가 없거나 합성 표식이 로그·응답 오류·주석에서 발견된다. 노출을 피하려고 기존 감사 설정을 완화하지 않는다. |
| Admission | `devhub`에서의 매칭 규칙과 기존·신규 객체 및 네임스페이스 선택자를 대조한다. 변이·검증 웹훅과 정책 모두 포함한다. | 외부 웹훅에 객체가 전달될 수 있거나 정책이 값 또는 응답을 바꿀 수 있다. |
| 대상 응답 | 같은 버전과 전달 경로의 격리 API에서 가짜 입력으로만 아래 응답 검사를 통과한다. | 프록시가 Accept를 바꾸거나 전체 객체, 잘못된 대상, 불명확한 성공이 반환된다. |

### 감사와 웹훅 대조표

| 요청 | 감사 요청 속성 | Admission 대상 |
| --- | --- | --- |
| 대상 한 건의 JSON Patch | 전용 서비스 계정, core/v1 `secrets`, `patch` | `UPDATE`에서 이전 객체와 새 객체 모두 확인 |
| 해당 서비스 계정의 TokenRequest | 발급 담당자, core/v1 `serviceaccounts/token`, `create` | `CREATE`와 하위 리소스 매칭 확인 |

[감사 규칙은 처음 일치한 규칙](https://kubernetes.io/docs/tasks/debug/debug-cluster/audit/#audit-policy)을 따른다. [API 서버의 상태 기록](https://github.com/kubernetes/kubernetes/blob/v1.34.5/staging/src/k8s.io/apiserver/pkg/audit/context.go#L140-L149)에는 오류 메시지가 포함될 수 있다. PATCH는 성공·거부·버전 경합, TokenRequest는 가짜 응답의 본문 및 오류 비노출을 확인한다. [웹훅의 객체 선택자](https://kubernetes.io/docs/reference/access-authn-authz/extensible-admission-controllers/#matching-requests-objectselector)는 이전 객체와 새 객체 중 한쪽만 일치해도 적용될 수 있다. 포괄 규칙과 조건식의 영향이 불명확하면 중단한다.

### 메타데이터 응답의 격리 확인

1. 별도 격리 환경의 무해한 시험 대상만 사용한다. 실제 대상에 대한 시험 요청이나 쓰기 요청은 보내지 않는다.
2. [메타데이터 단일 객체 형식](https://kubernetes.io/docs/reference/using-api/api-concepts/#metadata-only-fetches)만 Accept에 지정한다. 일반 JSON 대체 요청을 추가하지 않는다.
3. 시험 응답에서 `meta.k8s.io/v1`, `PartialObjectMetadata`, 같은 이름·네임스페이스·UID와 갱신된 resourceVersion을 확인한다. 전체 객체, 데이터 필드, 시험 표식이 포함된 주석 또는 불필요한 메타데이터가 있으면 중단한다. 모의 서버는 이 최소 형태와 오류 사례를 검사한다.
4. [PATCH 처리](https://github.com/kubernetes/kubernetes/blob/v1.34.5/staging/src/k8s.io/apiserver/pkg/endpoints/handlers/patch.go#L241)와 [응답 변환](https://github.com/kubernetes/kubernetes/blob/v1.34.5/staging/src/k8s.io/apiserver/pkg/endpoints/handlers/response.go#L233-L241)은 분리되어 있다. HTTP 200과 일반 JSON 헤더만으로 비노출을 판정하지 않는다. 운영 실행기는 응답 본문을 열지 않는다.
5. 거부·충돌 시 대상 보존을 확인한다. 전송 후 상태가 불명확하면 즉시 중지하고 회수를 우선한다. API 버전·경로·정책 또는 목적지가 달라지면 해당 근거를 다시 수집한다.

## 최초 실행 전 소유자 확인

소유자가 아래 다섯 항목을 독립적으로 확인할 수 있을 때만 실행 승인 파일에 기록한다. 실행기는 확인되지 않은 항목이 있으면 OCI와 Kubernetes에 요청을 보내기 전에 종료한다. 이 파일은 소유자의 검증 기록으로, 실행기가 관리자 권한으로 검사하는 방식은 사용하지 않는다.

| 승인 항목 | 운영 확인 |
| --- | --- |
| `dedicated_oci_identity` | 기존 등록 키와 지문이 승인된 홈 전용 OCI 사용자에 해당하는지 확인한다. 허용은 춘천의 승인된 단일 ID에 대한 `GetSecretBundle`이다. 관리용 OCI 프로필, OCI CLI 설정, 인스턴스 인증을 실행 입력으로 사용하지 않는다. |
| `effective_rbac` | 발급을 담당하는 관리 세션에서 전용 ServiceAccount와 기본 그룹을 포함한 유효 권한을 확인한다. 대상 `patch`만 허용되며 같은 Secret의 `get`·`list`·`watch`·`create`·`update`·`delete`, 다른 Secret의 `patch`, 토큰 요청 및 다른 네임스페이스 접근은 거부돼야 한다. 상속이나 상위 바인딩이 이 범위를 넓히면 중지한다. |
| `audit_and_logs` | 지정 PATCH와 별도 발급 세션의 `serviceaccounts/token` 응답이 처음 매치하는 감사 규칙 및 서버·프록시·수집기까지 점검한다. 기존 감사·admission 설정을 유지한 채 해당 경로가 안전한지 확인한다. TokenRequest 응답에 포함된 토큰도 감사 본문에서 제외해야 한다. `Metadata`는 오류의 `responseStatus.message`를 포함할 수 있으므로 PATCH 조건 입증으로는 부족하다. 합성 성공·거부·충돌에서 요청·응답·오류 본문, 헤더와 추적 내보내기가 남지 않는지 확인한다. 현재 설정으로 이를 증명할 수 없다면 중지한다. |
| `admission_excluded` | 지정 PATCH의 새 객체와 이전 객체가 외부 admission 웹훅으로 전달되지 않는지 확인한다. 대상의 데이터나 결과를 바꾸는 admission 정책과 값을 상태 메시지나 감사 주석으로 내보내는 규칙도 제외돼야 한다. 기존 정책에 예외를 신설해야 하면 소유자가 별도로 검토한다. |
| `patch_metadata_response` | 같은 API 버전과 접속 경로의 격리 환경에서 합성 Secret PATCH에 `PartialObjectMetadata` 전용 Accept를 보내 응답에 데이터가 없는지 확인한다. API가 지원하지 않거나 협상에서 전체 객체가 돌아오면 중지한다. Kubernetes 구현은 실제 메타데이터 변환 후에도 `Content-Type: application/json`만 표시할 수 있어 헤더만으로 확인할 수 없다. |

[Kubernetes 감사 정책](https://kubernetes.io/docs/tasks/debug/debug-cluster/audit/#audit-policy) · [감사 이벤트와 오류 상태](https://kubernetes.io/docs/reference/config-api/apiserver-audit.v1/#audit-k8s-io-v1-Event) · [메타데이터만 요청하기](https://kubernetes.io/docs/reference/using-api/api-concepts/#metadata-only-fetches) · [admission 웹훅](https://kubernetes.io/docs/reference/access-authn-authz/extensible-admission-controllers/)

API 서버가 JSON Patch의 `test`와 `replace`를 한 번에 평가한다. 이름·네임스페이스·UID·resourceVersion·Opaque 타입과 `data` 전체가 `{"SERENDIPITY_OPENAI_SERVICE_KEY":""}`인 경우에만 해당 항목을 초기화한다. 누락, 여분, 이미 채워진 항목 또는 경합은 패치를 거부한다. RBAC에는 필드 제한이 없으므로 이 테스트들은 실행기가 제출하는 요청에만 적용된다. 토큰을 다른 클라이언트에 넘기지 않는다. 서버 차원의 독립적인 필드 제한이 요구되면 기존에 입증된 정책이 있을 때만 진행하며, 이 준비물로 클러스터 정책을 추가하지 않는다.

## 권한과 토큰 준비

1. 소유자가 별도 승인으로 전용 RBAC만 등록한다. 같은 이름이 이미 있거나 부분 등록이 발생하면 진행을 멈추고 소유 관계를 확인한다. 이전 Job이나 Job 전용 개인키 Secret을 준비물에 포함하지 않는다.
2. 대상 Secret이 기존의 빈 Opaque 단일 항목인지 소유자의 부트스트랩 기록으로 확인한다. UID와 resourceVersion은 승인된 관리 세션에서 `PartialObjectMetadata` 전용 요청으로만 가져온다. 협상 실패 시 전체 객체 조회로 전환하지 않는다. 초기화된 대상은 교체 대상으로 승인할 수 없다.
3. 토큰은 관리 kubeconfig를 쓰는 별도 운영자 세션에서 전용 ServiceAccount에 대해 단 한 번 TokenRequest로 발급한다. API의 정확한 issuer와 audience를 선택하고 `kubectl -n devhub create token devhub-serendipity-vault-sync --audience "$SYNC_API_AUDIENCE" --duration=10m`을 사용한다. 승인된 감사·로그 규칙을 먼저 확인한다. 셸 추적을 끄고 보호된 디렉터리에 새 `0600` 파일 `token`으로 stdout을 직접 전달한다. 토큰과 오류 본문을 화면에 표시하거나 기록하지 않는다. 발급자는 SA UID와 응답의 실제 TTL을 확인한다. 실행기는 namespace·이름·SA UID·issuer·단일 audience·최대 600초 수명을 로컬 JWT claim으로 판정하고, 토큰 서명과 유효성은 TLS로 연결한 API가 검증한다. [TokenRequest와 계정 토큰](https://kubernetes.io/docs/reference/access-authn-authz/service-accounts-admin/) · [kubectl create token](https://kubernetes.io/docs/reference/kubectl/generated/kubectl_create/kubectl_create_token/)

## 보호된 홈 입력과 실행

전용 OS 계정의 실제 홈 아래 `.serendipity-vault-sync`를 만든다. 제어 디렉터리와 실행별 `run-<이름>` 디렉터리는 소유자 전용으로, 입력 파일은 동일 UID의 일반 파일 `0400` 또는 `0600`으로 둔다. 제어 디렉터리에는 등록 정보만 담은 `binding.json`을 둔다.

- `hostname`, `uid`는 승인된 홈 머신의 실제 호스트명과 비관리자 UID다. `tenancy`, `user`, `fingerprint`, `source`는 승인된 전용 OCI 신원과 단일 Vault ID다.
- `key_path`는 홈 기준으로 이미 존재하는 전용 개인키의 상대 경로다. 실행 디렉터리에 키를 넣거나 Kubernetes·Git·백업에 별도 복제하지 않는다. 경로 구성 요소의 심볼릭 링크·타 사용자 쓰기, 키 파일의 UID·권한·하드링크를 검사한다. 소유자 외에 교체 가능한 경로이거나 현재 SDK로 암호 입력 없이 기존 키를 사용할 수 없다면 중지한다.
- 실행 디렉터리의 `approval.json`에 대상 `uid`, `resource_version`, 공식 춘천 OCI 호스트의 현재 공개 IPv4 `oci_ip`, 사설 API 리스너 `api_ip`, `api_port`(`443` 또는 `6443`), `token_issuer`, `token_audience`, `service_account_uid`, 정수 UTC epoch `expires_at`을 기록한다. 별도의 `verified` 객체는 위 표의 필드 다섯 개와 참 값만 가진다. 유효 시간은 최대 600초다. `approval.json`에는 토큰·개인키·Secret 값을 넣지 않는다.
- 같은 실행 디렉터리에 앞서 발급한 `token`과 해당 API 서버의 공개 CA만 담은 `kube-ca.pem`을 둔다. 관리 kubeconfig 전체나 클라이언트 키를 전달하지 않는다. 직접 접속 주소에 대응하는 API 인증서는 `kubernetes.default.svc`에 유효해야 한다. 클러스터 CA 외 인증 기관으로 폴백하지 않는다.

별도 실행 승인 후 신뢰하는 기존 OCI SDK Python을 절대 경로로 지정해 `env -i PATH=/usr/bin:/bin LC_ALL=C "$SYNC_PYTHON" -I -B "$SYNC_SCRIPT" "$SYNC_RUN"`으로 실행한다. 관리자 셸이나 프록시·OCI·Kubernetes 환경 변수는 전달하지 않는다. 실행기는 준비를 확인하면 보호된 실행 디렉터리에 빈 `consumed` 표시 하나를 먼저 만들고, 기존 키를 메모리에서만 사용한다. 춘천의 고정 HTTPS 엔드포인트로 승인된 ID의 버전 1을 한 번 요청하고, ID·버전·`CURRENT` 검증 후 지정 사설 Kubernetes API로 PATCH 한 번만 보낸다. TLS 검증과 리디렉션 차단을 유지하고 Kubernetes 응답 본문은 성공·오류 모두 읽지 않는다. 이 연결 제한은 실행기의 목적지와 인증에 적용된다. 호스트 차원의 네트워크 격리가 추가로 필요하면 기존 방화벽 경계를 소유자가 확인한다.

성공이 확인되지 않거나 응답이 유실되면 같은 실행을 다시 열지 않는다. 운영자가 대상 메타데이터와 값 없는 상태 증거를 대조한다. 종료 시 발급 세션에서 전용 RoleBinding을 제거해 쓰기를 차단하고 사용이 끝난 전용 ServiceAccount를 제거한 뒤 만료·회수를 확인한다. 보호된 실행 디렉터리에서 토큰을 정리한다. 기존 홈 키와 대상 Secret은 이 정리 대상에 포함하지 않는다. 웹 롤아웃과 모델 활성화는 이후 별도 단계다.

## 실행 기한

실행 시작의 UTC와 단조시계에서 예산을 고정한다. 승인과 API 토큰 중 먼저 끝나는 절대 UTC 시각을 사용하며, 최초 유효기간으로 계산한 단조시계 기한은 늘어나지 않는다. 준비·승인 소비·키 로드 및 서명 전후, 연결과 비차단 TLS 진행, 각 헤더·본문 전송과 응답 읽기 전에 확인한다. 네트워크 대기는 남은 총 시간과 단계별 상한의 작은 값만 사용한다. UTC 후퇴, 시작 시계 대비 1초를 넘는 어긋남, 기한 도달 또는 인터럽트가 감지되면 전송을 중단한다.

OCI SDK는 요청 서명만 만들고 실제 연결은 지정 IPv4의 고정 TLS 호스트로 한 번 열린다. 양쪽 목적지는 고정 IPv4를 사용하므로 실행기는 DNS 조회를 하지 않는다. TLS 인증서와 SNI를 계속 검증하며 OCI SDK의 HTTP 재시도와 리디렉션 경로를 사용하지 않는다. 승인한 주소가 바뀌면 기존 실행을 버린다.

단말의 마지막 시계 검사와 커널·TLS 호출은 원자적이지 않다. 이미 버퍼에 넘긴 바이트나 서버가 수락한 요청은 회수할 수 없고, 로컬 파일 I/O의 지연은 반환 후 감지한다. PATCH 중 기한 또는 취소가 관측되면 성공으로 기록하거나 같은 승인으로 재전송하지 않는다. 소유자가 요청 결과를 메타데이터로 대조한다.
