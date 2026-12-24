# InfraScope · 서비스 관제와 업무 장애 분석

[![Windows · Ubuntu 검사](https://github.com/mycom0216/InfraScope/actions/workflows/check.yml/badge.svg)](https://github.com/mycom0216/InfraScope/actions/workflows/check.yml)
[![Kubernetes 실습 검사](https://github.com/mycom0216/InfraScope/actions/workflows/kubernetes.yml/badge.svg)](https://github.com/mycom0216/InfraScope/actions/workflows/kubernetes.yml)

**발주 추천 API가 503을 반환하면 창고 출하도 멈춰야 할까?** InfraScope는 현재 서비스 상태를 주기적으로 확인하고, 장애의 영향을 업무별로 구분한 실습 기록을 재생한다. 운영자는 경보를 접수하고 원인 후보의 근거를 따라 추가 점검할 수 있다.

[Windows 패키지와 문서](https://github.com/mycom0216/InfraScope/releases/latest) · [포트폴리오 PDF](docs/12_포트폴리오.pdf) · [운영 설정](docs/operations.md) · [Kubernetes](docs/kubernetes.md) · [AI 분석 방법과 한계](docs/ai.md)

![로컬 HTTP와 TCP를 반복 점검해 200에서 503으로 바뀐 발주 API를 표시한 실시간 화면](docs/figures/live.png)

위 화면은 [브라우저 검사](tools/browser_check.py)가 연 **로컬 실습 서버**에 2초마다 실제로 연결한 결과다. 정상 응답 3회 후 HTTP 503이 발생했다. 상태 코드만으로 원인을 특정하기 어려워 AI가 판단을 보류했다. 화면의 CPU와 메모리는 InfraScope 실행 PC, 디스크는 기록 DB가 있는 볼륨의 사용률이다.

## 처음 실행하기

1. Windows x64에서는 [릴리스](https://github.com/mycom0216/InfraScope/releases/latest)의 Windows ZIP을 풀고 `InfraScope.exe`를 실행한다. 코드 서명이 없는 파일이므로 출처와 SHA-256을 확인한다. 이전 버전의 기록이 있다면 [백업 절차](docs/operations.md)를 먼저 확인한다.
2. 실행 창의 **setup code**를 브라우저에 입력하고 첫 관리자 ID와 비밀번호를 정한다. 코드는 15분 동안 한 번만 쓸 수 있다. 이미 등록한 경우 기존 계정으로 로그인한다.
3. 기본 실행에서는 이 PC에서만 접속할 수 있다. **실시간 관제**에서 실행 PC와 자체 `/health` 응답을 확인한다. **장애 재생**은 저장된 과거 자료로 동작한다.
4. **계정 관리**에서 운영자나 조회자를 만든다. 네트워크 공유에는 [인증서와 사전 관리자 등록](docs/operations.md)이 필요하다. 브라우저를 닫아도 수집이 계속된다. 종료할 때는 실행 창에서 Ctrl+C를 누른다.

로컬 HTTP·TCP 두 항목을 직접 확인하려면 기본 실행을 종료한 뒤 Windows ZIP을 푼 최상위 폴더에서 다음 명령을 실행한다. 실습은 같은 프로그램의 8040 포트만 사용한다.

```powershell
.\InfraScope.exe --port 8040 --targets .\InfraScope\examples\targets.example.json --interval 5
```

## 네 가지 기능과 확인 범위

| 기능 | 동작 | 범위와 제약 |
|---|---|---|
| [실시간 관제](app/live.py) | 지정한 HTTP(S) GET 응답 코드와 TCP 연결, 지연, 장애 접수·복구 추적 | 설정 파일의 1~16개 서비스, 2~300초 주기. 연속 정상 3회로 복구 확인 |
| [Kubernetes](app/kube.py) | Pod, Deployment, Service 상태를 30초마다 수집 | 명시한 컨텍스트와 네임스페이스 하나. 목록 조회 전용. 90초가 지난 결과는 미확인 |
| [AI 원인 분석](app/diagnosis.py) | 로컬 로지스틱 회귀 모델 17개가 관측 근거가 있는 후보를 최대 3개 정렬 | 합성 학습 84건, 별도 합성 평가 36건. 순위 점수는 확률이 아니며 현장 정확도는 미검증 |
| [계정과 권한](app/auth.py) | 관리자·운영자·조회자, 8시간 세션, 권한 변경 시 세션 회수, 감사 이력 | 한 팀이 같은 관제 대상을 공유한다. 조회자는 내부 메모·기술자용 보고서·계정 관리에 접근할 수 없다. |

- **관제** 서비스 한 곳이 실패해도 다른 대상의 수집은 독립적으로 계속된다. 접수는 복구로 집계하지 않는다. 자동 탐색과 원격 변경은 지원하지 않는다.
- **연동** [권한 예시](deploy/kubernetes/reader.yaml)와 [실제 kind 검증 절차](.github/workflows/kubernetes.yml)를 제공한다. Kubernetes는 기본 비활성이다.
- **진단** 실시간 대상, 개별 워크로드, 재생 시점마다 따로 분석한다. AI 모델은 외부 API를 호출하지 않는다. 합성 평가에서 규칙만 썼을 때도 후보 집합이 같았다. 현장 성능 개선을 주장할 근거는 없다.
- **권한** 역할별 접근은 서버가 검사한다. 비밀번호는 Argon2id로 해시한다. 공용 기본 비밀번호는 없다. TLS를 사용해도 DB 파일 접근 권한은 운영체제에서 관리해야 한다.

## 장애 재생으로 확인하는 업무 영향

![기본 점검 200과 발주 추천 503이 동시에 나타난 실습 화면](docs/figures/dashboard.png)

별도 임시 DB에 합성 자료를 넣고 [WmsCore](https://github.com/mycom0216/WmsCore/tree/ee421bd9418fd137366d8c944e56961e2257d5d8)의 .NET API와 Python 예측 서비스를 Windows에서 실행했다. 아래 결과는 한 차례의 격리된 실험이다.

| 점검 단계 | 직접 관측한 값 | 해석 |
|---|---|---|
| 정상 기준 | 추천 200, 품목·예측 일수·권장 발주량 필드 확인 | 다음 단계의 비교 기준 |
| 인증 헤더 제외 | 추천 401 | 인증 단계에서 요청 거절 |
| 출고 이력 10일 | 추천 422, 이력 140일 비교 품목은 200 | 이 실험에서는 입력 조건의 차이가 있었다. 422만으로 원인을 단정할 수 없다. |
| 예측 서비스 중단 | WmsCore 기본 점검 200, 추천 503, 예측 포트 연결 거부 | 기본 점검이 업무 성공을 보장하지 않는다. |
| 같은 중단 구간의 입출고 | 신규 품목 10개 입고, 3개 할당 후 출하, 잔량 7개 | 주문 할당 시 한 번 차감되고 출하 때 중복 차감되지 않았다. |
| 예측 서비스 재시작 | 같은 품목의 추천 요청 3회 연속 성공 | 이 실습의 복구 확인 조건 충족 |

화면의 판정 규칙은 실험자가 프로세스를 내렸다는 사실을 미리 알지 못한다. 연결 거부만 관측하면 주소 오류 등 다른 원인도 가능하므로 해당 구간의 제목은 **예측 경로 이상**이다. 관측 이후에 추가된 메모가 과거의 판정을 바꾸지 않는다.

## 3분 시연

1. **장애 재생**에서 **WmsCore 업무 실습**을 열고 4번째 시점의 서비스 의존관계를 확인한다. 발주 추천과 입출고를 눌러 호출 경로를 비교한다.
2. 2번과 3번으로 돌아가 인증과 입력 문제가 인프라 장애로 집계되지 않는 이유를 설명한다. 5~7번에서 복구 확인 과정을 확인한다.
3. 관리자 또는 운영자로 **작업 기록**에 검증한 사실을 입력한다. 같은 시점의 고객용 보고서와 기술자용 보고서를 비교하고 브라우저 인쇄로 PDF를 저장한다. 고객용에서 내부 메모는 제외된다.
4. 가상 기록 **수집 공백과 계획 점검**을 선택한다. 새로운 성공 기록 없이 기존 장애가 종료되지 않는지 확인한다.

## 소스에서 시작

테스트 환경은 Python 3.14와 SQLite 3.38 이상이다. 처음 패키지를 설치할 때 인터넷 연결이 필요하다.

**Windows PowerShell**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe launcher.py --check
.\.venv\Scripts\python.exe launcher.py
```

**Linux**

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python launcher.py --check
.venv/bin/python launcher.py
```

- 기본 주소는 `127.0.0.1`의 사용 가능한 포트다. 고정 포트를 선택하려면 `--port 8040 --no-browser`를 붙인다.
- 저장 위치, 대상 설정, TLS, 읽기 전용 모드와 계정 충돌 처리 방법은 [운영 가이드](docs/operations.md)를 참조한다.
- `--capture ../observed.json`으로 [실습 도구](tools/wms_lab.py)가 만든 기록을 추가한다. 입력 파일의 출처는 인증할 수 없으므로 사용자 파일로 표시한다.

## 재생 기록의 판정과 보존

- [관측 검증](app/schema.py) — JSON의 허용 필드와 자료형, 경과 시각의 증가 순서, 512 KiB 및 500개 표본 제한을 확인한다.
- [판정 규칙](app/engine.py) — 기본 점검, DB, 예측 경로, 발주 추천, 입출고의 결과를 분리한다. 한 구간에 겹쳐 발생한 실패를 함께 추적하되 같은 원인이라는 가정은 하지 않는다. 이전에 실패한 모든 항목이 같은 표본에서 정상이고 전체 판정도 정상인 경우에만 연속 성공에 포함한다.
- [재생](app/scenarios.py) — 실제 연동 기록 1개와 가상 시나리오 5개를 분리한다. 시간은 실험 경과 시간이며 화면의 재생 간격과 다를 수 있다. 수집 공백과 계획 점검은 제공된 표본의 표시를 따른다.
- [기록 보존](app/store.py) — SQLite의 복합 외래 키로 시점을 연결한다. 두 창이 같은 버전에서 동시에 메모를 저장하면 하나만 성공한다. 다른 창에는 HTTP 409를 보내고 초안을 보존한다.
- [보고서](app/reports.py) — 고객용은 지정된 공개 항목으로만 구성한다. 기술자용은 선택한 시점까지의 근거, 대응 구간과 내부 기록을 제공한다.

[아키텍처](docs/figures/architecture.svg) · [판정 순서도](docs/figures/diagnosis.svg) · [인수인계 흐름](docs/figures/notes.svg) · [API 명세](docs/07_API%20명세서.pdf)

[관제 순서도](docs/figures/liveflow.svg) · [접근 제어 순서도](docs/figures/authflow.svg) · [계정 ERD](docs/figures/accounts.svg) · [관제 ERD](docs/figures/metrics.svg) · [재생 ERD](docs/figures/erd.svg)

## 검증과 빌드

아래 명령의 `python`은 가상환경의 인터프리터다. Windows에서는 `.\.venv\Scripts\python.exe`, Linux에서는 `.venv/bin/python`을 사용할 수 있다.

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
python tools/train_diagnosis.py --check
python launcher.py --check --db tmp/probe.sqlite3
python -m pip install playwright==1.66.1
python -m playwright install chromium
python tools/browser_check.py
```

Windows에서 이미 설치된 Chrome을 쓰려면 Chromium 설치를 생략하고 `python tools/browser_check.py --channel chrome`을 실행한다. Windows 실행 파일은 `python tools/build_windows.py`로 만들 수 있다.

- [자동 검사](.github/workflows/check.yml)는 Windows와 Ubuntu에서 121개 테스트, 모델 재학습 대조, 실행 전 점검을 수행한다. Ubuntu에서는 임시 인증서를 이용한 HTTPS 로그인과 중복 실행 방지, 브라우저로 실시간 관제 및 재생, 화면 너비, 동시 저장, 보고서 분리, 읽기 전용 재시작도 검사한다.
- 실제 WmsCore 연동을 다시 검사하려면 [별도 실습 절차](docs/wms-lab.md)를 따른다. WmsCore의 기존 소스는 그대로 두고 임시 빌드의 런타임과 전이 종속성 버전을 조정한 내역도 포함했다.
- [실험 시점별 응답](data/wms-capture.json)은 합성 품목을 사용한 관측 자료다. 첫 실패 관측부터 세 번째 성공 확인까지의 경과 시간은 실제 현장의 평균 복구 시간이 아니다.

[2.0 기능 검사 기록](https://github.com/mycom0216/InfraScope/actions/runs/51547032034)과 [kind 연동 기록](https://github.com/mycom0216/InfraScope/actions/runs/51547032098)에서 OS별 테스트 수, 권한 차단과 배치 진단 검증 결과를 확인할 수 있다.

OpenSSL이 설치된 환경에서는 `python tools/https_check.py`로 루프백 HTTPS를 검사할 수 있다. [Kubernetes 통합 검사](tools/kube_smoke.py)는 GitHub Actions에서만 일회용 kind 클러스터를 생성해 조회 권한, 인증된 API와 배치 실패 근거를 검사한다.

## 설계·운영 문서

| 문서 | 열람 | 발표 | 한글 |
|---|---|---|---|
| 요구사항분석서 | [PDF](docs/01_요구사항분석서.pdf) | [PPTX](docs/01_요구사항분석서.pptx) | [HWP](docs/01_요구사항분석서.hwp) |
| 요구사항명세서 | [PDF](docs/02_요구사항명세서.pdf) | [PPTX](docs/02_요구사항명세서.pptx) | [HWP](docs/02_요구사항명세서.hwp) |
| 데이터정의서 | [PDF](docs/03_데이터정의서.pdf) | [PPTX](docs/03_데이터정의서.pptx) | [HWP](docs/03_데이터정의서.hwp) |
| 순서도 | [PDF](docs/04_순서도.pdf) | [PPTX](docs/04_순서도.pptx) | [HWP](docs/04_순서도.hwp) |
| 시스템 아키텍처 설계서 | [PDF](docs/05_시스템%20아키텍처%20설계서.pdf) | [PPTX](docs/05_시스템%20아키텍처%20설계서.pptx) | [HWP](docs/05_시스템%20아키텍처%20설계서.hwp) |
| 화면설계서 | [PDF](docs/06_화면설계서.pdf) | [PPTX](docs/06_화면설계서.pptx) | [HWP](docs/06_화면설계서.hwp) |
| API 명세서 | [PDF](docs/07_API%20명세서.pdf) | [PPTX](docs/07_API%20명세서.pptx) | [HWP](docs/07_API%20명세서.hwp) |
| 설치 및 구축 가이드 | [PDF](docs/08_설치%20및%20구축%20가이드.pdf) | [PPTX](docs/08_설치%20및%20구축%20가이드.pptx) | [HWP](docs/08_설치%20및%20구축%20가이드.hwp) |
| 장애 대응 절차서 | [PDF](docs/09_장애%20대응%20절차서.pdf) | [PPTX](docs/09_장애%20대응%20절차서.pptx) | [HWP](docs/09_장애%20대응%20절차서.hwp) |
| 테스트 결과보고서 | [PDF](docs/10_테스트%20결과보고서.pdf) | [PPTX](docs/10_테스트%20결과보고서.pptx) | [HWP](docs/10_테스트%20결과보고서.hwp) |
| 고객 교육 매뉴얼 | [PDF](docs/11_고객%20교육%20매뉴얼.pdf) | [PPTX](docs/11_고객%20교육%20매뉴얼.pptx) | [HWP](docs/11_고객%20교육%20매뉴얼.hwp) |
| 포트폴리오 | [PDF](docs/12_포트폴리오.pdf) | [PPTX](docs/12_포트폴리오.pptx) | [HWP](docs/12_포트폴리오.hwp) |

## 운영 범위와 출처

한 인스턴스와 로컬 SQLite를 사용하는 소규모 관제·학습 프로젝트다. 실행 PC나 서비스가 꺼지면 관측도 멈춘다. 실제 고객망 배포, 장기간 부하, 고가용성 구성, 외부 보안 감사는 검증하지 않았다. 계정에는 같은 팀에서 공유해도 되는 대상만 연결한다. 운영 정보, 인증서 키, 사용자 DB, kubeconfig는 공개 저장소에 올리지 않는다.

코드, 문서 및 테스트 작성에는 생성형 AI를 활용했다. 앱에 포함된 원인 분석은 [공개된 학습 코드](tools/train_diagnosis.py)와 [합성 데이터](data/diagnosis/cases.csv)로 재현할 수 있다. 실습 관측과 합성 시나리오, 현재 측정치는 각 화면에서 구분한다.
