# =========================================================
# comma2k19 주행 구간 → RiskZero 입력 형식 변환
#
# comma2k19(https://github.com/commaai/comma2k19)는 실제 주행 영상과
# 같은 시계로 기록된 IMU(가속도)·CAN(차량 속도)·레이더 데이터를 1분 단위로 제공한다.
#
# 사용법 (프로젝트 최상위에서, 가상환경 켠 상태)
#   python scripts\convert_comma2k19.py "<구간 폴더>" --name 이름
#
#   <구간 폴더> : video.hevc, global_pose\, processed_log\ 가 들어 있는 폴더
#                 예) Example_1\b0c9d2329ad1606b|2018-08-02--08-34-47\40
#
# 만들어지는 파일 (test_videos 폴더)
#   <이름>.mp4          : 영상 (20fps)
#   <이름>_sensor.csv   : time, ax, ay, az (m/s²), speed_ms
#                         time = 영상 첫 프레임 기준 경과 초 (영상과 시간이 맞음)
#   <이름>_radar.csv    : 참고용 앞차 레이더 (time, distance_m, lateral_m, rel_speed_ms, track_id)
#
# 가속도 축: comma 기기 기준 0번 = 차량 진행 방향, 1번 = 좌우, 2번 = 위아래
# =========================================================

from pathlib import Path
import argparse
import sys

import cv2
import numpy as np


ROOT = Path(__file__).resolve().parent.parent
FPS = 20.0  # comma2k19 영상은 20fps


def load(segment, key):
    folder = segment / "processed_log" / key
    return np.load(folder / "t"), np.load(folder / "value")


def convert_video(segment, out_path):
    source = segment / "video.hevc"
    cap = cv2.VideoCapture(str(source))
    if not cap.isOpened():
        sys.exit(f"영상을 열 수 없습니다: {source}")

    writer = None
    count = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if writer is None:
            h, w = frame.shape[:2]
            writer = cv2.VideoWriter(
                str(out_path), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (w, h)
            )
        writer.write(frame)
        count += 1

    cap.release()
    if writer is not None:
        writer.release()
    return count


def main():
    parser = argparse.ArgumentParser(description="comma2k19 구간을 RiskZero 형식으로 변환")
    parser.add_argument("segment", help="video.hevc가 있는 구간 폴더")
    parser.add_argument("--name", default="comma2k19", help="만들 파일 이름 (확장자 없이)")
    parser.add_argument("--out", default=str(ROOT / "test_videos"), help="저장 폴더")
    args = parser.parse_args()

    segment = Path(args.segment)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    frame_times = np.load(segment / "global_pose" / "frame_times")
    t0 = float(frame_times[0])

    # 1) 센서 CSV
    acc_t, acc = load(segment, "IMU/accelerometer")
    spd_t, spd = load(segment, "CAN/speed")
    speed_at_acc = np.interp(acc_t, spd_t, spd[:, 0])

    keep = (acc_t >= t0) & (acc_t <= float(frame_times[-1]))
    sensor_path = out_dir / f"{args.name}_sensor.csv"
    with open(sensor_path, "w", encoding="utf-8", newline="") as f:
        f.write("time,ax,ay,az,speed_ms\n")
        for t, a, v in zip(acc_t[keep], acc[keep], speed_at_acc[keep]):
            f.write(f"{t - t0:.3f},{a[0]:.4f},{a[1]:.4f},{a[2]:.4f},{v:.3f}\n")
    print(f"센서 CSV : {sensor_path} ({int(keep.sum())}행)")

    # 2) 레이더 (참고용)
    try:
        rad_t, rad = load(segment, "CAN/radar")
        radar_path = out_dir / f"{args.name}_radar.csv"
        with open(radar_path, "w", encoding="utf-8", newline="") as f:
            f.write("time,distance_m,lateral_m,rel_speed_ms,track_id\n")
            for t, r in zip(rad_t, rad):
                if t < t0 or not np.isfinite(r[0]):
                    continue
                f.write(f"{t - t0:.3f},{r[0]:.2f},{r[1]:.2f},{r[2]:.2f},{int(r[5])}\n")
        print(f"레이더   : {radar_path}")
    except FileNotFoundError:
        pass

    # 3) 영상
    video_path = out_dir / f"{args.name}.mp4"
    frames = convert_video(segment, video_path)
    print(f"영상     : {video_path} ({frames}프레임, {frames / FPS:.1f}초)")
    print("\n시험:")
    print(f"  python scripts\\run_demo.py --video {video_path.relative_to(ROOT) if video_path.is_relative_to(ROOT) else video_path}")


if __name__ == "__main__":
    main()
