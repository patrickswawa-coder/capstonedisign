# AI 분석 모듈 (ai-analysis 브랜치)

이 브랜치는 `main`의 백엔드 구조(FastAPI + PostgreSQL)는 그대로 두고, 분석 모듈과 웹 화면만 추가·교체합니다.
`main.py`, `database.py`, `models.py`는 건드리지 않았습니다.

## 바뀐 파일

| 파일 | 내용 |
|---|---|
| backend/ai_analyzer.py | Mock → 실제 영상 분석. YOLO11n + ByteTrack, 앞차 충돌 예상 시간, 보행자 근접, 차선 이탈, 보닛 자동 제외 |
| backend/sensor_analyzer.py | Mock → 실제 Telemetry 분석. 급제동, 급가속, 급회전. 단위·축 자동 판별 |
| backend/lap_fallback.py | 새 파일. ai_analyzer가 import. Windows가 lap 라이브러리를 막을 때 쓰는 대체 계산 |
| backend/adapters/ | 새 폴더. 아이나비 V3000K MP4 → G센서 CSV 변환기, comma2k19 변환기 |
| frontend/ | 새 폴더. React + Vite 웹 화면 |
| requirements.txt | 필요한 라이브러리 목록 |
| .gitignore | 영상, YOLO 가중치(*.pt), 실행 중 생기는 폴더 제외 |

fusion_analyzer.py, score_analyzer.py, coaching_analyzer.py는 main과 같아서 바꾸지 않았습니다.

## main.py와 연결

함수 이름과 인자가 main의 Mock과 같습니다. main.py를 고치지 않아도 그대로 불립니다.

```python
analyze_video(input_path, output_path) -> dict
analyze_sensor(input_path, output_path) -> dict
```

결과 형식도 Mock과 같습니다. `risk_events` 목록의 각 이벤트는 `timestamp`, `event_type`, `risk_score`가 공통이고 나머지는 근거 값입니다.

- 영상 event_type: front_vehicle_risk, pedestrian_risk, lane_departure
- 센서 event_type: hard_braking, hard_acceleration, hard_cornering

YOLO 가중치 `yolo11n.pt`는 저장소에 넣지 않았습니다. 처음 실행할 때 Ultralytics가 자동으로 받습니다. 따로 학습한 모델은 없습니다.

## timestamp 기준

**risk_events의 timestamp는 각 파일 시작 기준 초입니다. 주행 시작 기준이 아닙니다.**

- 영상: 그 MP4 파일의 0초부터 (프레임 번호 / fps)
- 센서: 그 CSV의 첫 행을 0초로 (CSV에 실제 시각이 있어도 첫 행 기준으로 바꿈)

DB에 넣을 때:

```
occurred_at     = recorded_start_time + timestamp
trip_offset_sec = occurred_at - trip 시작 시각
```

아이나비는 파일 이름(EVT_2026_11_22_12_31_25_F → 2026-11-22 12:31:25 KST)이 녹화 시작 시각이고, 변환한 CSV 첫 행 recorded_at 열에도 같은 값이 들어갑니다.
이 시각이 영상 첫 프레임과 정확히 같은지는 아직 검증하지 않았습니다.

## 아이나비 V3000K

- G센서는 MP4 자막 트랙에 `gsensori,4,2048,x,y,z` 형식으로 들어 있습니다 (약 12Hz, 512 = 1g).
- 변환: `python backend/adapters/inavi_v3000k.py <mp4 파일 또는 폴더>` → 영상 옆에 `<영상이름>_sensor.csv` 생성
- CSV 열: `time, ax, ay, az, recorded_at` (단위 g, ax = 앞뒤, ay = 좌우, az = 위아래)
- **GPS와 자이로는 없습니다.** 지금 분석 모드(video_only / video_gps / video_gps_gsensor) 어디에도 맞지 않아서 `video_gsensor` 같은 모드가 필요합니다.

## 웹 화면 (frontend)

React 18 + Vite + TypeScript + Tailwind. 실행 방법은 frontend/README.md에 있습니다.
Vite가 `/api` 요청을 `http://127.0.0.1:8000`으로 넘겨 줍니다.

**주의:** 이 화면은 민석 쪽 메모리 기반 서버의 응답 형식에 맞춰 만들었습니다.
main의 PostgreSQL 서버와 엔드포인트 이름은 같지만(POST /trips, /trips/{id}/video, /sensor, /analyze, GET /trips/{id})
요청 본문과 응답 필드가 다를 수 있으니 `frontend/src/api.ts`를 맞춰야 합니다.

## 시험 데이터

영상은 용량 때문에 저장소에 넣지 않았습니다. 시험 영상, 맞는 G센서 CSV, 실제 분석 결과 JSON은 따로 전달한 `RiskZero_AI_분석코드_1130.zip`에 있습니다.
