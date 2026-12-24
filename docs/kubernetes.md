# Kubernetes 읽기 전용 연동

InfraScope는 운영자가 지정한 **컨텍스트 1개와 네임스페이스 1개**에서 Pod, Deployment, Service의 상태를 읽는다. 기본값은 비활성이다. 명시적으로 켰을 때만 서버에서 [수집기](../app/kube.py)를 실행한다. 웹 브라우저는 명령이나 인증 파일을 보내지 않는다.

## 준비

1. 서버가 실행되는 PC에 대상 클러스터와 호환되는 `kubectl`을 설치하고 실행 경로에 둔다. Windows에서는 `kubectl.exe`를 찾는다.
2. 클러스터 관리자가 [reader.yaml](../deploy/kubernetes/reader.yaml)의 권한과 대상 네임스페이스를 검토한다. 예시의 `infrascope-demo`를 별도로 준비하고, 변경한다면 ServiceAccount와 Role, RoleBinding의 모든 네임스페이스를 일치시킨다.
3. 신뢰할 수 있는 관리자에게 해당 범위의 조회 전용 kubeconfig를 받는다. 프로그램을 실행하는 계정이 해당 설정으로 인증할 수 있어야 한다. kubeconfig의 인증 플러그인이 요청하는 대화식 입력은 지원하지 않는다. 설정 파일과 토큰은 저장소, 화면 캡처, 메모에 넣지 않는다.
4. 권한 검토가 끝난 후 지정한 컨텍스트에서 아래 명령으로 권한을 확인한다. `infrascope-reader`는 예시 **컨텍스트 이름**이다. ServiceAccount만 만들었다고 같은 이름의 컨텍스트가 자동 생성되지는 않는다.

```sh
kubectl --context infrascope-reader --namespace infrascope-demo auth can-i list pods
kubectl --context infrascope-reader --namespace infrascope-demo auth can-i list deployments.apps
kubectl --context infrascope-reader --namespace infrascope-demo auth can-i list services
kubectl --context infrascope-reader --namespace infrascope-demo auth can-i list secrets
kubectl --context infrascope-reader --namespace infrascope-demo auth can-i delete pods
```

예시 Role은 첫 세 가지 **목록 조회**만 부여한다. 마지막 두 요청의 기대값은 `no`다. 리소스 이름 없이 실행하는 `kubectl get`은 목록을 읽기 때문에 Role에 개별 객체의 `get` 권한을 추가하지 않았다. [네임스페이스별 Role과 RoleBinding](https://kubernetes.io/docs/reference/access-authn-authz/rbac/)은 이미 부여된 다른 권한을 회수하지 않으므로 운영자의 기존 관리자 계정을 그대로 사용하지 않는다.

## 켜고 끄기

기존 실행 옵션에 아래 두 인수를 함께 추가한다. 설정된 namespace가 없거나 읽기 권한이 없는 경우 현재 컨텍스트 또는 다른 namespace로 자동 전환하지 않는다.

```sh
python launcher.py --kube-context infrascope-reader --kube-namespace infrascope-demo
```

컨텍스트의 첫 글자는 영문 또는 숫자다. 이후에는 영문·숫자·`._:@/-`를 허용하며 전체 길이는 253자 이내다. 네임스페이스는 63자 이내의 소문자·숫자·하이픈으로 작성하고 맨 앞과 뒤에는 하이픈을 사용할 수 없다. 두 인수를 제외하고 재시작하면 연동을 끈다.

- [kubectl get](https://kubernetes.io/docs/reference/kubectl/generated/kubectl_get/)에서 `pods,deployments.apps,services`만 요청한다. 개별 서버 요청 제한은 4초, 외부 프로세스 대기는 약 7초다.
- 표준 출력은 8 MiB, 표준 오류는 64 KiB로 제한한다. 초과할 때 부분 데이터를 버린다. 각 유형별로 최대 100행을 보여 주며 장애, 주의, 미확인, 정상 순으로 정렬한다. `counts`와 최상위 상태는 잘라내기 전 전체 결과를 기준으로 계산한다.
- 운영자는 `GET /api/kubernetes`의 결과로 자원 상태를 확인한다. Pod의 환경변수, IP, 컨테이너 이미지명, 오류 메시지, 사용자 이름, 컨텍스트, 토큰과 표준 오류 원문은 결과에 싣지 않는다. 화면에는 네임스페이스와 리소스 이름이 포함되므로 외부 공유 전에 검토한다.
- Kubernetes API의 목록 응답에는 Pod 설정 등의 내부 정보가 포함될 수 있다. 수집기 프로세스는 원본 JSON을 잠시 메모리에서 다룬다. 조회 전용 역할도 필요한 범위에서만 부여한다.

## 관측값 해석

| 대상 | 확인 범위 | 판단 시 유의점 |
|---|---|---|
| Pod | phase, 앱 컨테이너 준비 수, Ready 조건, 초기화 및 앱 컨테이너의 재시작 합계, 현재 대기·종료 사유 | 과거 종료 원인이나 누적 재시작 수만으로 현재 장애를 확정하지 않는다. `CrashLoopBackOff`는 반복 재시작 대기 상태다. 원인 확정에는 추가 확인이 필요하다. |
| Deployment | 목표, 준비, 가용, 최신 버전 복제본 수, 관측 세대, 배포 조건 | 가용 복제본이 남아 있어도 현재 배포의 기한 초과나 복제본 생성 실패를 구분한다. |
| Service | 유형 및 포트 수 | Service 정의만으로 실제 트래픽의 정상 여부를 알 수 없다. |
| 전체 상태 | 활동 중인 워크로드에서 가장 심각한 결과 | 사용 중인 워크로드가 없거나 완료된 작업과 0으로 축소한 배포만 있는 경우 미확인이다. 한 시점에 발생한 업무 오류와 Kubernetes 증상이 같은 원인이라는 보장은 없다. |

**배포 판정 순서**는 [수집기](../app/kube.py)와 [회귀 검사](../tests/test_reliability.py)에서 확인할 수 있다.

1. 삭제 중, 새 세대 관측 대기, 일시 정지, 0개로 축소한 배포를 먼저 가려낸다. 이 단계에서는 이전 상태에 남은 실패 조건으로 현재 장애를 단정하지 않는다.
2. 현재 세대의 `Progressing=False`와 `ProgressDeadlineExceeded`는 배포 기한 초과다. 그 밖의 진행 실패나 `ReplicaFailure=True`도 실패로 분류한다. 기존 복제본의 가용 수와 배포 결과를 따로 표시한다.
3. 목표가 양수인데 가용 수가 0이면 현재 실패로 표시한다. 초기 배포에도 나타날 수 있다. 준비·가용·갱신 수가 목표에 못 미치거나 전체 수가 목표를 초과하면 갱신 중으로 구분한다. 갱신 중인 수치만으로 AI가 원인을 단정하지 않는다.

상태 필드의 의미는 Kubernetes 공식 [Pod 수명 주기](https://kubernetes.io/docs/concepts/workloads/pods/pod-lifecycle/)와 [Deployment](https://kubernetes.io/docs/concepts/workloads/controllers/deployment/) 설명을 따른다. 화면에서 만드는 경보 등급과 목록 제한은 InfraScope에서 정한 정책이다. 응답이 서로 다른 시점에 도착할 수 있으므로 배포 전환 중에는 다음 관측과 대조한다.

## 오류 확인

| 코드 | 다음 점검 |
|---|---|
| `missing_kubectl` | 실행 중인 프로세스의 PATH와 kubectl 설치 위치 확인 |
| `forbidden` | 계정 인증 만료와 네임스페이스에 부여된 목록 조회 권한 확인 |
| `timeout` | 응답 지연, 연결 상태와 인증 플러그인 상태 확인 |
| `unavailable` | 컨텍스트 이름과 kubeconfig 연결 정보, API 서버 접근 여부 확인 |
| `invalid_response` | 응답 자료형, 실제 네임스페이스와 CLI 출력 형식 확인 |
| `too_large` | 네임스페이스 크기와 응답량 확인 후 별도 소규모 실습 범위에서 검증 |

## 검증 방법

[2026년 12월 24일 CI 실험](https://github.com/mycom0216/InfraScope/actions/runs/51545015632/job/159302898228)에서 Ubuntu의 kind v0.33.0을 사용했다. 조회 전용 계정이 정상 Pod 1개, 예약할 수 없는 Pod 1개, Deployment 2개와 Service 1개를 구분했다. 같은 계정이 다른 네임스페이스를 조회했을 때 `forbidden`과 빈 목록을 반환했고, 실습용 클러스터 정리까지 통과했다.

[2.0 통합 검사 결과](https://github.com/mycom0216/InfraScope/actions/runs/51547032098/job/159309605115)에서 비로그인 요청 401, 조회자 요청 200, 조회자의 관리자 목록 요청 403을 확인했다. 배치 불가 Pod의 근거 연결과 정상 Pod에서의 판단 보류도 통과했다.

`python -m pytest -q tests/test_kube.py`는 모의 응답을 넣어 명령 구조, 오류 처리, 과도한 응답, 현재 상태 분류와 민감 정보 제외를 검사한다. 실제 클러스터 접속 검증은 [Kubernetes reader 워크플로](../.github/workflows/kubernetes.yml)의 [실행 기록](https://github.com/mycom0216/InfraScope/actions/workflows/kubernetes.yml)에서 별도로 확인한다.

이 작업은 Ubuntu에 [일회용 kind 클러스터](https://kind.sigs.k8s.io/docs/user/quick-start/)를 생성한다. 준비 단계에서 전용 네임스페이스와 조회 전용 역할, 정상 배치 가능한 Pod와 의도적으로 예약할 수 없는 Pod, Deployment 두 개, Service 한 개를 만든다. 테스트 Pod는 포트에 응답하는 업무 서버 역할을 하지 않는다.

[실제 수집 검사](../tools/kube_smoke.py)는 준비 단계와 분리된 조회용 kubeconfig를 사용한다. [토큰 요청](https://kubernetes.io/docs/reference/kubectl/generated/kubectl_create/kubectl_create_token/) 시 유효기간 10분을 요청한다. 테스트에서는 적합한 상태 분류와 다른 네임스페이스의 조회 거절을 확인한다. 변경 권한과 Secret·로그 읽기 권한은 권한 검토 요청으로 확인한다. 사용자 클러스터의 kubeconfig나 외부 운영 계정은 사용하지 않는다.

3.0의 [실습 구성](../deploy/kubernetes/ci-fixture.yaml)은 배치할 수 없는 Deployment에만 15초의 진행 기한을 지정한다. 초기 대기 중에는 가용 복제본이 없어도 전환 중인 숫자만으로 AI 원인 후보를 만들지 않는다. 클러스터가 실제로 기한 초과를 보고한 뒤 `deadline`과 가용 수 0, 복제본 부족 후보를 함께 확인한다.

수집기 검증 뒤에는 임시 SQLite에서 앱을 새로 시작해 `GET /api/kubernetes` 경로를 검사한다. 로그인 전에는 401, 조회 계정으로 로그인한 뒤에는 200, 조회 계정으로 관리자 전용 목록을 요청하면 403이어야 한다. 앱의 백그라운드 수집 결과를 직접 조회한 목록과 대조한다. 정상 Pod에는 원인 후보가 없어야 하고 예약 실패 Pod의 후보는 같은 Pod에서 얻은 배치 불가 근거를 인용해야 한다. 이 검사는 ASGI에서 동작하며 외부 인터넷에 앱 포트를 열지 않는다.
