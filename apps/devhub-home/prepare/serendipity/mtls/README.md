# Serendipity 생성 경로 준비

이 경로는 현재 수동 홈 앱의 Ethos 오버레이를 기준으로 삼는다. 기본·Argo·복귀 렌더와 별도 Vault 동기화 준비는 그대로 유지한다. web Service와 web 컨테이너는 DevHub 저장소의 `deploy/serendipity-web` Component에서만 관리하고, 그 Component도 후속 활성화 트리에서만 선택한다. 여기서는 홈 앱의 다른 저장소 참조나 RBAC를 추가하지 않는다.

## 요청과 신뢰 경계

`devhub-api.youngwon.me`의 다음 raw 요청 대상과 메서드만 생성용 내부 경로에 전달될 수 있다.

```text
POST 또는 OPTIONS /api/devhub/lab/serendipity/ideas
Cloudflare Tunnel → 같은 Pod의 HTTP 127.0.0.1:18081
릴레이 → serendipity-gateway.devhub.svc.cluster.local:8443
Gateway → serendipity-web.devhub.svc.cluster.local:8443
```

쿼리 문자열, 경로 인코딩·접미사·중복 슬래시, 다른 Host 또는 메서드는 유료 경로에 진입할 수 없어야 한다. Tunnel의 hostname/path 매처는 메서드와 쿼리를 구분하지 않으므로 이런 요청이 루프백에 도달할 수 있다. 릴레이와 Gateway가 모두 raw 요청 대상과 메서드를 검사하며, 릴레이로 보낸 요청은 기존 서비스로 재전송하지 않는다. Cloudflare URL 정규화 설정과 실제 전달도 활성화 전에 따로 대조한다. [Cloudflare ingress 규칙](https://developers.cloudflare.com/tunnel/features/locally-managed-tunnels/configuration-file/)

릴레이→Gateway의 Host는 `devhub-api.youngwon.me`, 허용 Origin은 `https://devhub.youngwon.me`다. `CF-Worker` 또는 특수주소 요청을 거부하고, 일반 전달 헤더로 신뢰 피어를 대체하지 않는다. 검증된 IP와 필요한 자격 쿠키 중 하나라도 없으면 유료 발송을 차단한다. Gateway→web은 Host `serendipity-web.devhub.svc.cluster.local:8443`과 정확한 raw 경로의 POST만, 기존 JSON 최대 1024바이트와 필요한 경우 `X-Devhub-Serendipity-Client` 및 `X-Devhub-Serendipity-IP`의 선택적 hex64 가명값만 전달한다. 원본 인증·IP·쿠키와 그 외 외부 헤더는 넘기지 않는다. 공개 프리플라이트는 Gateway까지 검증하며 web 호출은 하지 않는다.

두 TLS 구간은 HTTP/1.1과 TLS 1.2 이상을 사용한다. 리디렉션과 자동 재시도는 금지한다. mTLS 오류는 생성 실패로 끝나며 평문이나 준비용 Qwen으로 바뀌지 않는다. 미설정 역할은 비활성이다. 선택한 역할의 필수 TLS 파일, 이름 또는 설정이 유효하지 않으면 생성 경로는 닫힌다. 릴레이에는 `SERENDIPITY_MTLS_ROLE=relay`만 전달한다. 일반 Gateway의 기존 설정과 `DEVHUB_SERENDIPITY_CLIENT_KEY`는 Gateway 컨테이너에만 있다. 이 검사는 이미지의 구현 계약이며 이 저장소의 매니페스트만으로 검증됐다고 볼 수 없다.

## 수동 전환 순서

1. 점검창과 승인된 현재 홈 리비전·이미지 핀을 확보한다. Tempo 전환이 먼저 진행되면 그 전환 후 라이브 수동 앱과 합의한 복귀 기준을 다시 대조한다. 먼저 `01-network`를 렌더해 전용 Service와 세 정책을 올린다. 전용 Gateway Service는 역할 라벨이 있는 Gateway만 선택하므로 이 단계에는 대상 Endpoint가 없다. web 정책의 대상은 같은 `devhub` namespace의 `app=devhub`, `devhub.youngwon.me/auth-mode=gateway`, `devhub.youngwon.me/serendipity-mtls=web`을 모두 가진 활성 web Pod다. 기존 8081·8080, DNS, Tunnel 송신과 기존 Gateway 송신 범위는 유지한다. Kubernetes 정책의 합집합과 노드 예외, Service DNAT 후 실제 CNI 집행을 확인한다. 연결 제어는 Pod 단위이고 cloudflared와 릴레이는 동일 Pod를 공유한다. [Kubernetes NetworkPolicy](https://kubernetes.io/docs/concepts/services-networking/network-policies/)
2. 두 전용 인증 체계를 준비하고 DevHub 소유자가 정책이 적용된 뒤 web Component를 선택한다. 유료 공급자가 꺼진 격리 환경에서 전용 web TLS와 지정 POST를 검증한다. 별도 승인된 Gateway 이미지로 `02-gateway`를 렌더한다. 아래 자리표시자가 남은 렌더는 검토용이며 적용하지 않는다. 8443에서는 정확한 피어만 통과하고 기존 8081 및 web의 8080에서 유료 발송이 불가능한지 확인한다.
3. 같은 이미지 다이제스트로 `03-relay`를 렌더해 cloudflared Pod에 같은 Gateway 이미지의 전용 컨테이너를 추가한다. 공개 라우트를 바꾸기 전에 새 Pod와 기존 일반 경로를 확인하고 이전 connector를 철수한다. 같은 Pod의 루프백에서 정확한 OPTIONS를 사용해 릴레이→Gateway만 확인한다. web 쪽은 공급자를 끈 격리 POST로 따로 확인한다. 리스너가 다른 인터페이스나 Pod IP에서 열리지 않는지 확인한다. kubelet에서 접근할 별도 포트나 GET 경로는 두지 않는다.
4. 별도 승인 후 마지막에 Tunnel 한 규칙만 변경한다. 실제 Cloudflare 피어와 헤더 덮어쓰기를 확인하고, Worker가 `CF-Worker`의 제거·변조로 생성 정책을 우회하지 못하는지 발송을 끈 상태에서 실증한다. 특수주소·중복 헤더·누락 쿠키와 IP는 거부되고, 기존 REST·Ethos·MCP·백업·준비용 개발 모델은 영향을 받지 않아야 한다. 원장의 무결성과 복구 상태를 확인하기 전에는 유료 발송을 열지 않는다.

`02-gateway`와 `03-relay`는 예약된 무효 이미지 이름 `serendipity.invalid/gateway`를 쓴다. 운영자가 승인된 후보를 별도의 적용 트리에서 다이제스트로 치환한다. 상위 Kustomization의 `images`는 같은 자리표시자를 한 번만 치환한다. Gateway의 `serendipity-client-key-approval-required` 참조는 소유자가 확인한 기존 Secret 이름·키로 치환한다. 네 TLS Secret 및 서명 키를 별도로 확인하고 이미지 출처·서명·플랫폼·Gateway와 릴레이의 다이제스트 동일성을 재대조한다. 검토용 경로나 미검증 후보를 기존 Argo에 연결하지 않는다.

## 인증서 발급과 교체

오프라인의 독립 CA 두 개로 아래 네 leaf를 각각 발급한다. 각 leaf는 고유 개인키, 단일 DNS SAN, 한 가지 EKU를 갖고 CA 용도로 지정하지 않는다. 신뢰 체인과 권한, 만료 시각과 클러스터 시각을 확인한다. CN 대체, 추가 SAN, 와일드카드, 공유 개인키, 같은 CA를 두 구간에서 재사용하는 방식은 사용하지 않는다.

| Secret | 역할과 용도 | 단일 DNS SAN |
| --- | --- | --- |
| `serendipity-relay-egress` | 첫 CA의 clientAuth | `serendipity-relay.devhub.svc.cluster.local` |
| `serendipity-gateway-ingress` | 첫 CA의 serverAuth | `serendipity-gateway.devhub.svc.cluster.local` |
| `serendipity-gateway-egress` | 둘째 CA의 clientAuth | `serendipity-gateway-client.devhub.svc.cluster.local` |
| `serendipity-web-ingress` | 둘째 CA의 serverAuth | `serendipity-web.devhub.svc.cluster.local` |

각 Secret의 `ca.crt`, `tls.crt`, `tls.key`는 PEM이고 키는 PKCS#8이다. 리스너는 `/run/serendipity/tls/ingress`, 클라이언트는 `/run/serendipity/tls/egress`에서 각자의 읽기 전용 파일만 사용한다. CA 개인키와 실제 leaf·서명 키는 Git, 이미지, 로그, 계획 출력에 넣지 않는다. 소유자가 보호된 발급 경로에서 Secret을 직접 등록하고 대상 컨테이너만 각 파일을 읽을 수 있는지 확인한다.

일상 갱신은 구간마다 독립 적용한다. 신·구 루트를 양쪽 신뢰 파일에 먼저 겹쳐 배포하고 각 프로세스가 실제로 새 신뢰를 읽은 뒤 서버와 클라이언트 leaf를 교체한다. 롤링 사이에 구/신 양방향을 확인하고 모든 이전 컨테이너 및 연결이 정리된 뒤 이전 CA를 제거한다. 파일 갱신만으로 프로세스가 재로딩한다고 가정하지 않는다. 키 유출·오발급 시 해당 구간을 먼저 중단하고 손상된 CA와 leaf를 신뢰에서 제거한다. 겹침 기간을 유출 키에 적용하거나 CRL 검증이 확인되지 않은 상태에서 폐기를 완료했다고 판정하지 않는다. 복구에는 유효하고 노출되지 않은 별도 신뢰 재료와 새 피어 검증이 필요하다.

## Tunnel 한 규칙 변경과 원복

별도 승인 시 운영자가 기존 원격 Tunnel의 GET 응답을 보호된 디렉터리에 보관한다. `tunnel-config.py`는 로컬 스냅샷만 읽는다. 요청 raw 대상 자체는 릴레이가 검증하며, 신규 ingress는 포괄 호스트 규칙 바로 앞에서 `^/api/devhub/lab/serendipity/ideas$`만 `http://127.0.0.1:18081`로 보낸다. 기존 origin별 Access 옵션을 이어받고 신규 규칙에서만 Host 덮어쓰기를 제거한다. 전역 Host 재작성, 불명확한 규칙, 먼저 매치할 수 있는 호스트 또는 중복 규칙이 있으면 중지한다.

- 적용 직전 다시 조회해 `python3 tunnel-config.py plan baseline.json fresh.json`으로 승인 기준과 Tunnel ID·버전·전체 config를 비교한다. 차이가 없는 경우에만 `config` 전체 PUT 후보를 생성한다. 명령 출력도 보호된 로컬 위치에 저장한다.
- Cloudflare의 update API는 설정 전체를 교체하며 반환 버전은 읽기 전용이다. 이 절차에는 원격 compare-and-swap 보장이 없다. 운영 변경은 단일 쓰기 담당과 별도 점검창에서만 가능하다. 대시보드·자동화 등 다른 변경을 막을 수 없거나 응답이 모호하면 중지한다. [Cloudflare Tunnel update API](https://developers.cloudflare.com/api/tunnels/config/methods/update/)
- 직후 GET을 `python3 tunnel-config.py verify baseline.json applied.json`으로 검사한다. 정확히 다음 버전이며 config의 유일한 차이가 신규 규칙이어야 한다. 실패 시 오래된 본문을 다시 보내지 않는다.
- 복귀는 새 발송 차단과 Tunnel부터 시작한다. `python3 tunnel-config.py rollback baseline.json applied.json fresh.json`은 현재 버전과 전체 설정이 검증된 적용본과 일치할 때만 원본 config를 제안한다. `python3 tunnel-config.py verify-rollback baseline.json applied.json restored.json`으로 원본 config 및 다음 버전을 확인하고 기존 라우트를 재검증한 뒤 릴레이, Gateway, web 역할을 역순으로 걷고 마지막에 전용 정책과 Service를 정리한다. 기존 수동 Ethos 오버레이로 복귀하며 정책을 먼저 걷거나 평문 경로를 생성 우회로로 쓰지 않는다.

로컬 검사는 임시 합성 CA·leaf와 루프백 연결 및 가짜 Tunnel 응답만 사용한다. 실제 Gateway·DevHub 이미지, 클러스터 CNI, Cloudflare connector와 감사·피어 경계는 이 검사의 범위 밖이며 점검창의 별도 활성화 조건이다.
