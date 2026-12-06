# 블랙박스별 원본 데이터 -> 표준 Telemetry CSV 변환기 (Data Adapter)
#
# inavi_v3000k.py : 아이나비 V3000K MP4 안의 G센서(자막 트랙)를 꺼내 CSV로 저장
#                   convert(mp4_path) -> 같은 폴더에 <영상이름>_sensor.csv 생성, 경로 반환
#                   명령줄: python inavi_v3000k.py <mp4 파일 또는 폴더>
# comma2k19.py    : comma2k19 공개 데이터(속도, GPS 포함) -> mp4 + 센서 CSV
#                   명령줄 전용 (python comma2k19.py --help)
