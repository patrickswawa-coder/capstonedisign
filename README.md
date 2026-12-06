# RiskZero

블랙박스 영상과 GPS·G센서로 운전 중 위험한 순간을 찾고, 안전운전 점수와 코칭을 주는 웹 플랫폼입니다.
한라대학교 컴퓨터공학과 캡스톤디자인 · 김민석(AI 분석) · 이재준(백엔드, DB)

## 구조

```
backend/
  main.py               FastAPI 서버 (주행 생성, 업로드, 분석 파이프라인, 결과 조회)
  integrated_api.py     POST /analysis: 영상(+CSV)을 한 번에 올리면 주행 생성부터 분석까지 자동
  database.py, models.py  PostgreSQL 연결과 테이블 (users, trips, videos, telemetry, risk_events)
  ai_analyzer.py        영상 분석: YOLO11n + ByteTrack, 앞차 급접근, 보행자 근접, 차선 이탈
  sensor_analyzer.py    Telemetry 분석: 급가속, 급제동, 급감속, 급회전 (GPS 속도로 확인)
  speed_limit.py        과속 판단: 표준노드링크 제한속도와 GPS 속도 비교
  fusion_analyzer.py    영상 이벤트와 센서 이벤트가 1초 안이면 하나로 묶음
  score_analyzer.py     안전운전 점수와 등급
  coaching_analyzer.py  코칭 문장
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

- `integrated_api.py`는 `main.py`의 API 전체에 `POST /analysis`(영상과 CSV를 한 번에 올리고 분석 시작)를 더한 것입니다. 웹 화면은 이 API를 먼저 쓰고, 없으면 단계별 API를 씁니다.
- 과속 판단에는 표준노드링크 `MOCT_LINK` 파일이 필요합니다. `RISKZERO_LINK_DIR` 환경변수, `backend/nodelink`, `바탕화면/블박영상` 순서로 찾고, 없으면 과속만 빼고 분석합니다.

### VS Code에서 한 번에 실행

1. 저장소 폴더를 VS Code로 연다.
2. 처음 한 번만: `Ctrl+Shift+P` → **Python: Select Interpreter** → 패키지를 설치한 가상환경의 python 선택
3. `Ctrl+Shift+B` → **RiskZero 실행**: 서버(8000)와 화면을 같이 켜고 브라우저를 연다.
4. 최신 코드는 `Ctrl+Shift+P` → **Tasks: Run Task** → **최신 코드 받기** (또는 소스 제어의 동기화 버튼)

## 입력 데이터

영상은 필수, GPS·G센서는 블랙박스에서 꺼낼 수 있으면 함께 씁니다.

| 블랙박스 | 데이터 위치 | 변환기 |
|---|---|---|
| 카네비컴 뷰게라 VG-EyeQ PLUS | 원본 MP4 안 (GPS 1Hz, G센서 5Hz) | `adapters/vugera_vg_eyeq.py` |
| 아이나비 V3000K | MP4 자막 트랙 (G센서 약 12Hz, GPS 없음) | `adapters/inavi_v3000k.py` |

```
python backend/adapters/vugera_vg_eyeq.py <mp4 파일 또는 폴더>
```

주의
- 카톡 등으로 다시 압축한 영상은 GPS·G센서가 지워집니다. 원본을 쓰세요.
- 뷰게라 영상의 실제 시작 시각은 파일 이름보다 약 2초 늦습니다. CSV 첫 줄 timestamp를 기준으로 씁니다.
- risk_events의 timestamp는 **각 파일 시작 기준 초**입니다. DB에는 `occurred_at = 녹화 시작 시각 + timestamp`로 넣습니다.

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

## 점수

주행 1회 점수 = 100 − Σ(가중치 × 위험도 0~1)

| 이벤트 | 가중치 |
|---|---|
| 영상+센서 동시(복합 위험) | 20 |
| 앞차 급접근, 보행자 근접 | 15 |
| 급제동 | 10 |
| 급회전, 차선 이탈, 측면 접근 | 8 |
| 급가속, 급감속 | 6 |
| 과속 | 1분마다 3 (장기과속은 +5) |

등급: 90 이상 매우 안전 · 80 이상 안전 · 70 이상 보통 · 60 이상 주의 · 그 아래 위험

운전자 종합 지표는 여러 주행을 합친 **100km당 위험운전 건수**와 거리 가중 평균 점수입니다 (`score_analyzer.summarize_driver`).

## 분석 함수

```python
video  = analyze_video(mp4, "video.json")
sensor = analyze_sensor(telemetry_csv, "sensor.json")
speed  = analyze_speed(telemetry_csv, "MOCT_LINK 폴더", "speed.json")   # 선택
fusion = analyze_fusion(video, sensor, "fusion.json")
score  = calculate_safety_score(fusion, speed)
coach  = generate_coaching(fusion, score)
```

모든 결과는 dict이고, 이벤트는 `risk_events`에 `timestamp`, `event_type`, `risk_score`와 근거 값으로 들어 있습니다.
