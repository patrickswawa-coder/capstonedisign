# RiskZero 웹 화면 (React)

Streamlit 대신 쓰는 화면입니다. 백엔드(FastAPI)는 그대로 씁니다.

## 실행 (터미널 2개)

터미널 1 — 서버
```
cd capstonedisign\backend
..\venv\Scripts\activate      (venv 위치에 맞게)
python -m uvicorn main:app --reload
```

터미널 2 — 화면
```
cd capstonedisign\frontend
npm install        (처음 한 번만)
npm run dev
```
브라우저에서 http://localhost:5173 을 엽니다.

## 쓰는 법
1. 블랙박스 영상을 고릅니다. G센서 CSV는 있으면 같이 고르고, 없으면 영상만으로 분석합니다.
2. "분석 시작"을 누르면 진행 상황이 단계별로 보입니다.
3. 끝나면 "위험한 순간" 도로 그림에서 표시를 누르면 그 장면 1.5초 전부터 재생됩니다.
   - 노란 중앙선 위 = 영상이 찾은 위험, 아래 = G센서가 찾은 위험, 빨간 띠 = 둘이 같은 사건

## 참고
- 화면은 /api 로 요청하고 Vite가 http://127.0.0.1:8000 으로 넘겨 줍니다. 그래서 CORS 설정이 필요 없습니다.
- 브라우저는 H.264 영상만 재생합니다. 재생용 시험 영상은 test_videos\web 에 있습니다.
- 파일 구성: src/App.tsx(화면 전체), src/RoadTimeline.tsx(도로 타임라인), src/api.ts(서버 요청), src/labels.ts(한글 이름)
