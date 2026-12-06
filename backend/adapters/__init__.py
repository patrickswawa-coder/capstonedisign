# 블랙박스별 원본 데이터 -> 표준 Telemetry CSV 변환기 (Data Adapter)
#
# vugera_vg_eyeq.py : 카네비컴 뷰게라 VG-EyeQ PLUS
#                     원본 MP4 안의 GPS(1Hz)·G센서(5Hz) -> <영상이름>_telemetry.csv
# inavi_v3000k.py   : 아이나비 V3000K
#                     MP4 자막 트랙의 G센서(약 12Hz) -> <영상이름>_sensor.csv (GPS 없음)
#
# 출력은 둘 다 같은 표준 Telemetry CSV
#   timestamp,speed,latitude,longitude,heading,accel_x,accel_y,accel_z,source
#
# 둘 다 명령줄: python <파일> <mp4 파일 또는 폴더>
