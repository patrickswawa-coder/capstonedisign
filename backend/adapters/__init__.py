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
# 명령줄: python <파일> <mp4 파일 또는 폴더>
# 서버: CSV 없이 영상만 올리면 extract_telemetry()로 영상 안의 기록을 자동으로 꺼낸다.

from pathlib import Path

from . import inavi_v3000k, vugera_vg_eyeq

# 서버 응답·화면에 보여 줄 이름
SOURCE_LABELS = {
    "vugera_vg_eyeq": "뷰게라 VG-EyeQ (GPS·G센서)",
    "inavi_v3000k": "아이나비 V3000K (G센서)",
}


def extract_telemetry(video_path, out_path, start=None):
    """블랙박스 원본 영상 안의 GPS·G센서 기록을 표준 Telemetry CSV(out_path)로 꺼낸다.

    뷰게라(GPS+G센서) → 아이나비(G센서) 순서로 시도한다.
    아이나비 기록에는 시각이 없어 녹화 시작 시각(start, 시간대 포함)이 있어야 한다.
    꺼냈으면 변환기 이름("vugera_vg_eyeq" 등), 기록이 없거나 읽지 못하면 None.
    """
    video_path, out_path = Path(video_path), Path(out_path)
    attempts = [("vugera_vg_eyeq", lambda: vugera_vg_eyeq.convert(video_path, out=out_path))]
    if start is not None:
        attempts.append(("inavi_v3000k", lambda: inavi_v3000k.convert(video_path, start=start, out=out_path)))

    for name, convert in attempts:
        try:
            if convert():
                return name
        except Exception as error:  # 다른 기종 영상이면 구조가 달라 읽다 실패할 수 있다
            print(f"  {name}: 읽지 못함 ({error})")
        out_path.unlink(missing_ok=True)
    return None
