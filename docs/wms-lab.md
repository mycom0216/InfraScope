# WmsCore 발주 추천 장애 재현

이 실습은 “예측 서비스가 멈추면 입출고도 할 수 없을까?”를 같은 시간대에 별개 요청으로 검사한다. **2026년 12월 24일 Windows 실습에서는 예측 서버를 내린 동안 발주 추천이 503으로 실패했지만 입고·주문·출하가 성공하고 재고는 7개였다.** [동봉된 7개 관측](../data/wms-capture.json)은 한 번의 실험 기록이다. 기본 화면은 이 파일을 읽어 재생한다. 새 실험은 [실습 도구](../tools/wms_lab.py)를 직접 실행해야 한다.

## 1. 실험 경계

- [WmsCore 고정 커밋](https://github.com/mycom0216/WmsCore/tree/ee421bd9418fd137366d8c944e56961e2257d5d8)의 .NET API와 Python 예측 프로세스를 실제로 실행한다. 상품, 출고 이력, 주문은 실험용 합성 자료다. 고객 시스템, 운영 DB, 실제 계정은 사용하지 않는다.
- 도구는 임시 폴더에 해당 커밋의 API와 예측 코드만 추출한다. 최신 체크아웃의 미커밋 내용을 실행하지 않는다. 두 서비스는 이 PC의 `127.0.0.1`에서 각기 다른 임시 포트에만 바인딩한다.
- 포트나 연결 주소를 실행 인자로 받지 않는다. 스크립트가 생성한 두 프로세스만 종료한다. WmsCore의 초기 계정명은 고정이고 비밀번호, JWT 서명 키, SQLite 파일은 실행마다 새로 만든다.
- 소스 복제와 패키지 복원에는 인터넷 연결이 필요할 수 있다. 재생에는 WmsCore나 .NET이 필요 없다.

## 2. 같은 실험 다시 하기

Git, .NET 10 SDK, Python 3.14 가상환경을 사용할 수 있어야 한다. 아래 명령은 InfraScope 루트에서 시작한다. WmsCore 저장소가 이미 있다면 같은 커밋이 존재하는지 확인하고 복제 단계를 생략한다. 서버용 Python 가상환경은 InfraScope 앱 환경과 분리한다.

```sh
git clone https://github.com/mycom0216/WmsCore.git ../WmsCore
git -C ../WmsCore checkout --detach ee421bd9418fd137366d8c944e56961e2257d5d8
```

위 `checkout`은 새로 복제한 폴더에서만 사용한다. 기존 작업 폴더를 사용한다면 프로젝트 파일을 바꾸지 않도록 별도 복제본에서 아래 의존성 설치를 진행한다.

**Windows PowerShell**

```powershell
python -m venv ../wms-lab-env
../wms-lab-env/Scripts/python.exe -m pip install -r ../WmsCore/ai-service/requirements.txt
../wms-lab-env/Scripts/python.exe tools/wms_lab.py --source ../WmsCore --output ../observed.json
```

**Linux Bash**

```bash
python3 -m venv ../wms-lab-env
../wms-lab-env/bin/python -m pip install -r ../WmsCore/ai-service/requirements.txt
../wms-lab-env/bin/python tools/wms_lab.py --source ../WmsCore --output ../observed.json
```

실험의 기대 결과를 모두 만족했을 때만 새 경로에 JSON을 쓴다. 기존 파일은 덮어쓰지 않으므로 매번 새 이름을 지정한다. 포트 충돌 또는 컴파일 오류가 나면 문제를 확인하고 다시 실행한다. Linux에서는 실행 파일을 시작할 수 있는 임시 경로가 필요하다. 이번 실측 환경은 Windows x64다.

아래 명령은 InfraScope 실행용 가상환경에서 사용한다.

```sh
python launcher.py --check --capture ../observed.json
python launcher.py --capture ../observed.json
```

목록에서 **추가 기록**을 선택한다. 업로드 기능이나 브라우저에서 서버를 종료하는 기능은 없다.

## 3. 관측값 읽기

`t`는 실험의 첫 검사 직전부터 해당 단계의 검증을 마칠 때까지 누적된 시간이다. 빌드·초기 데이터 준비는 포함하지 않는다. 표의 각 행은 한 시점의 원자적 스냅샷이 아니라 같은 단계에서 순서대로 수행한 요청들의 요약이다.

| 경과 ms | 단계 | WmsCore 기본 검사 | 발주 추천 | 예측 서버 직접 검사 | 추가 근거 |
|---:|---|---:|---:|---|---|
| 503 | 정상 | 200 | 200 | 정상 | 상품 일치, 예측 14일과 제안 수량 필드 확인 |
| 521 | 인증 누락 | 200 | 401 | 정상 | 인증 헤더만 제외 |
| 915 | 이력 부족 | 200 | 422 | 정상 | 10일 품목과 별도로 140일 품목은 200 |
| 9,608 | 예측 프로세스 중단 | 200 | 503 | 연결 거부 | 입고 10, 출하 3, 잔량 7 |
| 12,185 | 복구 1회 | 200 | 200 | 정상 | 재시작 후 첫 응답 |
| 12,518 | 복구 2회 | 200 | 200 | 정상 | 동일 상품 재검사 |
| 12,848 | 복구 3회 | 200 | 200 | 정상 | 실습의 연속 성공 기준 도달 |

- WmsCore의 [기본 검사](https://github.com/mycom0216/WmsCore/blob/ee421bd9418fd137366d8c944e56961e2257d5d8/src/WmsCore.Api/Program.cs#L48-L57)는 DB 연결을 포함한다. [발주 추천](https://github.com/mycom0216/WmsCore/blob/ee421bd9418fd137366d8c944e56961e2257d5d8/src/WmsCore.Api/Controllers/ReplenishmentController.cs#L27-L39)은 별도로 예측 서비스를 호출한다. 따라서 이 실험에서는 기본 검사가 성공해도 추천 요청이 실패했다.
- [예측 코드](https://github.com/mycom0216/WmsCore/blob/ee421bd9418fd137366d8c944e56961e2257d5d8/ai-service/app/forecast.py)는 최초 60일 검사 외에 백테스트용 구간도 필요로 한다. 기본 14일 예측에 검증 4구간이면 60 + 14 × 4 = 116일이 필요하다. 짧은 이력과 충분한 이력이 있는 두 상품의 합성 원장만 임시 DB에서 직접 준비하고, API 조회값과 대조한다. 일반적인 422는 다른 입력 오류도 가능하다.
- 거래 시험에는 위 두 상품과 다른 새 품목을 사용한다. 예측 프로세스 종료 뒤 발주 추천 503과 연결 거부를 확인한다. 이 상태에서 웹 API로 입고·주문·출하를 처리하고, 잔량과 원장을 검증한 뒤 추천 503과 연결 거부를 다시 확인한다. [재고 차감](https://github.com/mycom0216/WmsCore/blob/ee421bd9418fd137366d8c944e56961e2257d5d8/src/WmsCore.Api/Services/StockService.cs#L50-L96)은 주문 할당 시 일어난다. 출하 완료 때 다시 차감되지 않아야 한다.
- `stock: null`은 해당 단계에서 별도 거래를 시험하지 않았다는 의미다. 다른 시점에 입출고가 정상이라고 해석할 수 없다. 재기동 시간, 검사 시간, 운영 장애의 실제 복구 시간도 서로 구분해야 한다. 세 번의 성공은 이 실습의 복구 판정 기준이다.

## 4. 빌드 조건과 임시 버전 변경

이 기록에 사용한 버전은 Python 3.14.6, FastAPI 0.168.4, Uvicorn 0.58.0, pandas 3.1.2, NumPy 2.5.5, scikit-learn 1.10.0, .NET SDK 10.0.403이다. 원본의 Python 의존성 파일은 허용 범위를 지정하므로 재설치 시 버전이 달라질 수 있다.

첫 NuGet 복원에서 전이 패키지 `Microsoft.Bcl.Cryptography 10.0.2`에 대해 NU1903 경고가 나왔다. [GitHub 보안 공지 GHSA-jhxf-6qff-p2jg](https://github.com/advisories/GHSA-jhxf-6qff-p2jg)에 따른 수정 버전으로 **실습용 임시 빌드만** 변경했다. 원본 Git 저장소, C#·Python 업무 코드, 전역 런타임을 수정하지 않았다.

- 임시 폴더의 `Directory.Build.targets`에 `<PackageReference Include="Microsoft.Bcl.Cryptography" Version="10.0.16" />`를 추가했다.
- `dotnet publish`에 `--self-contained true -p:RuntimeFrameworkVersion=10.0.16`을 지정했다. 실행 직전에 배포물의 `.runtimeconfig.json`에서 .NET과 ASP.NET Core, `.deps.json`에서 해당 패키지가 모두 10.0.16인지 검사한다.
- 아래는 해당 변경을 적용한 재시험 로그의 출력 부분이다. 사용자의 디렉터리 경로와 인증 정보는 수록하지 않는다.

```text
Runtime and dependency versions verified: 10.0.16
WmsCore lab OK: [200, 401, 422, 503, 200, 200, 200]
```

[실습 도구의 단위 테스트](../tests/test_wms_lab.py)는 응답 오류, 잘못된 원장, 측정 중단 시나리오를 가짜 응답으로 검사한다. 실제 서버 두 개를 실행한 위 실험과 검증 범위가 다르다.
