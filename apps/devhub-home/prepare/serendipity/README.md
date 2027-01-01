# Serendipity 홈 배포 준비

`gateway`는 현재 Ethos 오버레이를 그대로 렌더한다. `web-secret.patch.yaml`은 DevHub Deployment의 `web`에 전용 Secret 참조를 추가한다. 모델 공급자 설정과 Gateway 서명 키 참조는 여기서 추가하지 않는다.

`vault-sync`는 기존 홈 전용 키를 사용하는 운영자 일회 실행 준비물이다. 라이브 Argo 앱은 이 경로를 참조하지 않는다. 렌더 결과는 전용 ServiceAccount·Role·RoleBinding 세 객체다. [동기화 운영 절차](vault-sync-operations.md)에서 감사·admission 전제, 패치 조건, 토큰 만료와 회수를 확인한다.

선택형 `mtls` 오버레이는 생성 경로의 연결망, Gateway, 같은 Pod 릴레이를 단계별로 준비한다. [전환과 인증서 절차](mtls/README.md)는 별도 이미지 확인, 격리 시험, Tunnel 변경 및 복귀 조건을 정리한다.

원장이 손실되거나 상태가 불명확한 복구에서는 공개 생성 경로와 유료 모델 설정을 닫은 상태를 유지한다. DevHub의 일반 데이터 백업과 별도로 Serendipity 원장의 무결성, 현재 청구 기간 및 미정산 예약을 확인한 뒤 활성화를 다시 검토한다.

`python3 scripts/validate-serendipity-home.py`는 합성 값과 로컬 렌더만 사용한다.
