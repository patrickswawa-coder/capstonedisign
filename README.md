# RiskZero

블랙박스 영상과 GPS·G센서로 운전 중 위험한 순간을 찾고, 안전운전 점수와 코칭을 주는 웹 플랫폼입니다.
한라대학교 컴퓨터공학과 캡스톤디자인 · 김민석(AI 분석) · 이재준(백엔드, DB)

## 구조

```
backend/
  main.py               FastAPI 서버 (주행 생성, 업로드, 분석 파이프라인, 결과 조회)
  integrated_api.py     POST /analysis: 영상(+CSV)을 한 번에 올리면 주행 생성부터 분석까지 자동
                        (CSV가 없으면 원본 영상 안의 GPS·G센서 기록을 자동으로 꺼내 씀)
  database.py, models.py  PostgreSQL 연결과 테이블 (users, trips, videos, telemetry, risk_events)
  ai_analyzer.py        영상 분석: YOLO11n + ByteTrack, 앞차 급접근, 보행자 근접, 차선 이탈
  sensor_analyzer.py    Telemetry 분석: 급가속, 급제동, 급감속, 급회전 (GPS 속도로 확인)
  speed_limit.py        과속 판단: 표준노드링크 제한속도와 GPS 속도 비교
  fusion_analyzer.py    영상 이벤트와 센서 이벤트가 1초 안이면 하나로 묶음
  score_analyzer.py     안전운전 점수와 등급 (감점마다 이유를 붙임)
  rescore_trips.py      점수 기준을 바꾼 뒤 저장된 주행의 점수·코칭만 다시 계산
  coaching_analyzer.py  코칭 문장
  evaluation.py         정확도 평가: 사람이 표시한 정답과 분석 결과 비교
  lap_fallback.py       Windows에서 lap 라이브러리가 막힐 때 쓰는 추적용 계산
  adapters/             블랙박스별 원본 → 표준 Telemetry CSV 변환기
frontend/               React + Vite 웹 화면
```

## 실행

```
pip install -r requirements.txt          # torch는 GPU에 맞게 따로 설치

cd backend
# backend/.env 에 DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD (저장소에 올리지 않음)
python reset_database.py                 # 처음 한 번: 테이블 만들기
python seed_user.py                      # 처음 한 번: 데모 사용자
python -m uvicorn integrated_api:app --reload   # http://127.0.0.1:8000

cd frontend
npm install
npm run dev                              # http://localhost:5173 (/api → 8000)
```

- `integrated_api.py`는 `main.py`의 API 전체에 `POST /analysis`(영상과 CSV를 한 번에 올리고 분석 시작), `GET /analysis/history`(최근 분석 목록), `GET /videos/{video_id}/file`(저장된 영상 재생)을 더한 것입니다. 웹 화면은 이 API를 먼저 쓰고, 없으면 단계별 API를 씁니다.
- 결과 화면 주소에 `?trip=<trip_id>`가 붙습니다. 새로고침하거나 '최근 분석'에서 다시 열어도 영상(서버에 저장된 파일)과 결과가 그대로 나옵니다.
- 서버를 8000이 아닌 포트로 켰다면 화면은 `RISKZERO_API_URL=http://127.0.0.1:<포트>`를 주고 `npm run dev`로 켭니다.
- 과속 판단에는 표준노드링크 `MOCT_LINK` 파일이 필요합니다. `RISKZERO_LINK_DIR` 환경변수, `backend/nodelink`, `바탕화면/블박영상` 순서로 찾고, 없으면 과속만 빼고 분석합니다.

### VS Code에서 한 번에 실행

1. 저장소 폴더를 VS Code로 연다.
2. 처음 한 번만: `Ctrl+Shift+P` → **Python: Select Interpreter** → 패키지를 설치한 가상환경의 python 선택
3. `Ctrl+Shift+B` → **RiskZero 실행**: 서버(8000)와 화면을 같이 켜고 브라우저를 연다.
4. 최신 코드는 `Ctrl+Shift+P` → **Tasks: Run Task** → **최신 코드 받기** (또는 소스 제어의 동기화 버튼)

## 테스트

영상 AI(YOLO)와 DB 없이, 판단·점수·변환 규칙을 확인합니다. GitHub에 올리거나 PR을 열 때마다 자동으로 돕니다 (`.github/workflows/tests.yml`).

```
cd backend
python -m unittest discover -s tests -b      # 서버용 가상환경이면 그대로, 따로 돌릴 때는 pip install -r requirements-test.txt

cd frontend
npm test
```

| 파일 | 확인하는 것 |
|---|---|
| `backend/tests/test_score_analyzer.py` | 감점 범위, 과속 감점, 영상·센서 동시, 같은 순간 중복, 등급, 코칭 순서 |
| `backend/tests/test_speed_limit.py` | 도로 고르기(진행 방향, 가까운 도로), 제한속도가 내려가는 곳, 과속 구간 묶기, 작은 가짜 표준노드링크로 처음부터 끝까지 |
| `backend/tests/test_sensor_analyzer.py` | GPS 속도만으로 급제동·급가속, 약한 감속은 아님, 속도 변화 없는 노면 충격은 뺌 |
| `backend/tests/test_fusion_and_evaluation.py` | 영상·센서 시간 맞춤(offset)과 묶기, 정확도 평가 짝짓기·점수, 정답 파일 저장 |
| `backend/tests/test_adapters.py` | 뷰게라·아이나비 원본 형식으로 만든 가짜 MP4 → 표준 CSV (시각, 축, GPS 없음), 다른 영상은 건너뜀 |
| `frontend/tests/labels.test.ts` | 시간 표시, 파일 이름의 녹화 시각, 한국 시간 변환 |

## 입력 데이터

영상은 필수, GPS·G센서는 블랙박스에서 꺼낼 수 있으면 함께 씁니다.

**영상 원본만 올려도 됩니다.** CSV 없이 올리면 서버가 아래 변환기로 영상 안의 기록을 자동으로 꺼내
(`adapters.extract_telemetry`) GPS·G센서 분석과 표준노드링크(MOCT_LINK) 과속 판단까지 합니다.
카톡 등으로 다시 압축한 영상에는 기록이 빠지므로 블랙박스 원본 파일을 올려야 합니다.

| 블랙박스 | 데이터 위치 | 변환기 |
|---|---|---|
| 카네비컴 뷰게라 VG-EyeQ PLUS | 원본 MP4 안 (GPS 1Hz, G센서 5Hz) | `adapters/vugera_vg_eyeq.py` |
| 아이나비 V3000K | MP4 자막 트랙 (G센서 약 12Hz, GPS 없음) | `adapters/inavi_v3000k.py` |

```
python backend/adapters/vugera_vg_eyeq.py <mp4 파일 또는 폴더>     # → <영상이름>_telemetry.csv
python backend/adapters/inavi_v3000k.py <mp4 파일 또는 폴더>      # → <영상이름>_sensor.csv
#   파일 이름에 녹화 시각이 없으면  --start 2026-11-14T09:29:09+09:00
```

두 변환기 모두 같은 표준 Telemetry CSV를 만듭니다. 다른 기종이거나 기록을 직접 고친 경우에는 CSV를 영상과 함께 올리면 됩니다.

```
timestamp,speed,latitude,longitude,heading,accel_x,accel_y,accel_z,source
2026-11-30T23:57:40.000Z,98.2,37.40552139,126.85984039,,0.0195,-0.0039,0.0273,dashcam
```

- `timestamp`는 UTC ISO 8601(`Z` 또는 `+09:00`), `speed`는 km/h, `accel_*`는 g (`accel_x` 앞뒤·가속 +, `accel_y` 좌우, `accel_z` 위아래). 없는 값은 빈칸.
- 분석 모드는 데이터에 따라 정해집니다: `video_only`, `video_gps`(속도·위치만), `video_gsensor`(G센서만, 아이나비), `video_gps_gsensor`.

주의
- 카톡 등으로 다시 압축한 영상은 GPS·G센서가 지워집니다. 원본을 쓰세요.
- 녹화 시작 시각은 파일 이름(`MDR_20261201_085740F`, `EVT_2026_11_14_09_29_09_F`, 한국 시간)에서 읽습니다. 뷰게라처럼 실제 첫 기록이 파일 이름과 10초 안으로 다르면 CSV 첫 줄 timestamp를 씁니다. 뷰게라 영상에서 직접 꺼낸 기록은 첫 기록 시각이 곧 영상 시작 시각입니다.
- 시간대 없는 시각을 직접 넣으면 한국 시간으로 봅니다.

### 시간 기준

- 영상 이벤트 timestamp는 **영상 시작부터 초**, 센서·과속 이벤트는 **CSV 첫 기록부터 초**입니다.
- 두 시작 시각이 다르면 그 차이(`telemetry_result.video_offset_sec` = Telemetry 시작 − 영상 시작)를 영상·센서 묶기(Fusion)와 화면 타임라인에 함께 적용합니다.
- DB에는 `occurred_at = 각 데이터 시작 시각 + timestamp`로 넣고, Fusion 이벤트는 원래 영상·센서 이벤트를 `matched_event_id`로 서로 잇습니다.
- 영상 AI는 영상 앞 60초까지만 봅니다 (`ai_analyzer.MAX_SECONDS`). 그 뒤는 타임라인에 '분석 범위 밖'으로 표시됩니다.

## 위험운전 판단 기준

차량 움직임은 한국교통안전공단 운행기록 위험운전행동 정의를 따릅니다.

| 이벤트 | 기준 |
|---|---|
| 급가속 | 초당 11km/h 이상 가속 (약 0.3g) |
| 급제동 | 초당 11km/h 이상 감속 (약 0.3g) |
| 급감속 | 초당 7.5km/h 이상 감속 (약 0.21g) |
| 급회전 | 좌우 가속도 0.3g 이상 |
| 과속 | 제한속도 +20km/h 초과 (3초 이내 끊김은 한 건) |
| 장기과속 | 그 상태로 3분 이상 |
| 앞차 급접근 | 충돌 예상 시간 3초 이내 (영상) |
| 보행자 근접, 차선 이탈 | 영상 |

- G센서는 과속방지턱 같은 노면 충격에도 크게 튑니다. GPS 속도가 있으면 이벤트 앞뒤로 속도가 5km/h 이상 바뀌었을 때만 급가속·급제동·급감속으로 인정합니다.
- 과속은 국토교통부 표준노드링크(https://www.its.go.kr/nodelink/nodelinkRef)의 `MOCT_LINK` 파일에서 도로별 `MAX_SPD`를 읽습니다. 파일이 커서 저장소에는 넣지 않습니다.
- 제한속도가 내려가는 곳(예: 고속도로 100 → 진출로 60)에서는 판단에 쓰는 제한속도를 초당 7.5km/h씩만 내립니다. 공단 급감속 기준과 같은 값이라, 급감속 없이 속도를 줄여 들어가는 차는 과속이 아니고, 속도를 줄이지 않으면 몇 초 안에 과속으로 잡힙니다. 넘은 속도는 그 도로의 제한속도 기준으로 적습니다.

## 점수

주행 1회 점수 = 100 − 이벤트별 감점의 합 (`score_analyzer.py`)

이벤트별 감점은 얼마나 심했는지에 따라 기본 감점과 최대 감점 사이에서 정합니다. 분석기가 주는 위험도는 모두 0.5~1.0입니다. 판단 기준에 막 닿으면 0.5(기본 감점), 기준의 2배이거나 충돌 직전이면 1.0(최대 감점)입니다.

| 이벤트 | 기본 감점 | 최대 감점 |
|---|---|---|
| 앞차 급접근, 보행자 근접 | 10 | 25 |
| 급제동 | 8 | 20 |
| 측면 접근 | 6 | 15 |
| 급회전, 차선 이탈 | 5 | 12 |
| 급가속, 급감속 | 4 | 10 |

- **과속:** 위험도 대신 실제로 넘은 속도와 시간으로 깎습니다.
  - 제한 +20km/h에서 10점, 1km/h 더 넘을 때마다 0.5점 (최대 30점)
  - 10초 넘게 이어지면 10초마다 1점 더 (최대 10점, 장기과속은 10점)
- **영상·센서 동시:** 1초 안에 같이 잡힌 순간(예: 앞차 급접근 + 급제동)은 한 건으로 묶고 두 감점을 더합니다.
- **같은 순간 중복:** 같은 종류가 3초 안에 다시 잡히면 한 상황으로 보고 가장 큰 감점 하나만 씁니다.

등급: 90 이상 매우 안전 · 80 이상 안전 · 70 이상 보통 · 60 이상 주의 · 그 아래 위험

| 예 | 감점 | 점수 |
|---|---|---|
| 제한 80 도로에서 최고 110km/h(+30)로 10초 | 15.0 | 85.0 안전 |
| 급제동 0.37g 한 번 | 10.6 | 89.4 안전 |
| 앞차 급접근, 충돌 예상 1.1초 | 22.8 | 77.2 보통 |

분석 화면의 점수 카드에 감점이 큰 순서로 이유와 함께 나오고, 누르면 그 장면으로 갑니다.

점수 기준을 바꾼 뒤 이미 분석한 주행에 다시 적용하려면 `backend`에서 `python rescore_trips.py`(미리 보기), `python rescore_trips.py --apply`(저장)를 실행합니다. 영상 분석은 다시 하지 않습니다.

운전자 종합 지표는 여러 주행을 합친 **100km당 위험운전 건수**와 거리 가중 평균 점수입니다 (`score_analyzer.summarize_driver`).

## 정확도 평가

사람이 영상을 보고 표시한 정답과 분석 결과를 비교해 이벤트 종류별 정밀도·재현율을 계산합니다.

1. 웹 화면 오른쪽 위 **정확도 평가** → 영상을 고르고(여러 개 가능) 보면서, 위험한 순간에 숫자 키 1~8을 누릅니다.
   분석 결과는 일부러 보여 주지 않습니다 (정답이 분석 결과에 끌려가지 않도록).
2. 영상을 끝까지 봤으면 **끝까지 다 봤어요**를 체크합니다. 체크한 영상만 평가에 씁니다.
   위험한 순간이 없었던 영상도 비워 둔 채 체크하면 오탐을 세는 데 쓰입니다.
3. **평가 실행**을 누르면 서버가 별도 프로세스로 같은 영상을 분석해 정답과 비교하고, 결과를 같은 화면에 보여 줍니다.

```
python backend/evaluation.py --videos <영상 폴더> [--tolerance 2] [--fresh]
```

- 정답: `evaluation/labels/<영상이름>.json` (git에 올려 팀원과 함께 씀)
- 결과: `evaluation/report.md`, `evaluation/report.json`
- 맞힘 기준: 종류가 같고 시각 차이 2초 이내. 과속처럼 길게 이어지는 탐지는 그 구간 안이면 맞힘.
- G센서·GPS가 없는 영상(카톡으로 받은 영상 등)은 그 종류의 평가에서 뺍니다.
- 영상 AI 결과는 `evaluation/cache`에 저장해 두고, 영상이나 `ai_analyzer.py`가 바뀔 때만 다시 분석합니다.
- G센서 기준값(급제동·급가속·급회전)은 0.10~0.40g로 바꿔 보며 가장 잘 맞는 값을 함께 보여 줍니다.

## 분석 함수

```python
video  = analyze_video(mp4, "video.json")
sensor = analyze_sensor(telemetry_csv, "sensor.json")
speed  = analyze_speed(telemetry_csv, "MOCT_LINK 폴더", "speed.json")   # 선택
fusion = analyze_fusion(video, sensor, "fusion.json", sensor_offset_sec=0.0)  # Telemetry 시작 - 영상 시작(초)
score  = calculate_safety_score(fusion, speed)
coach  = generate_coaching(fusion, score)
```

모든 결과는 dict이고, 이벤트는 `risk_events`에 `timestamp`, `event_type`, `risk_score`와 근거 값으로 들어 있습니다.
