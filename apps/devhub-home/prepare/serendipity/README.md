# Serendipity 홈 배포 준비

`gateway`는 현재 Ethos 오버레이를 그대로 렌더한다. `web-secret.patch.yaml`은 DevHub Deployment의 `web`에 전용 Secret 참조를 추가한다. 모델 공급자 설정과 Gateway 서명 키 참조는 여기서 추가하지 않는다.

`vault-sync`는 별도 검토용이다. 현재 Argo 앱에서 참조하지 않으며, Job은 중지 상태이고 네트워크 정책은 ingress와 egress를 모두 닫는다. 역할은 같은 네임스페이스의 단일 Secret에 대한 `patch`만 허용한다. [전용 동기화 운영 절차](vault-sync-operations.md)는 버전 1, 대상 UID와 resourceVersion, 두 목적지로 제한한 중지 Job 렌더 및 소유자 사전 검증을 다룬다.

원장이 손실되거나 상태가 불명확한 복구에서는 공개 생성 경로와 유료 모델 설정을 닫은 상태를 유지한다. DevHub의 일반 데이터 백업과 별도로 Serendipity 원장의 무결성, 현재 청구 기간 및 미정산 예약을 확인한 뒤 활성화를 다시 검토한다.

`python3 scripts/validate-serendipity-home.py`는 합성 값과 로컬 렌더만 사용한다.
