# 이미 분석한 주행의 점수와 코칭을 지금 점수 기준으로 다시 계산한다.
#
# 영상·G센서·과속 분석 결과(DB에 저장된 것)는 그대로 쓰고,
# score_analyzer.py / coaching_analyzer.py 만 다시 돌린다. 영상 AI는 다시 돌리지 않는다.
#
# 사용법 (backend 폴더에서):
#   python rescore_trips.py            바뀌는 점수만 보여 준다
#   python rescore_trips.py --apply    DB와 score_results/, coaching_results/ 에 저장한다

import argparse
import json
from pathlib import Path

from sqlalchemy import select

import models
from coaching_analyzer import generate_coaching
from database import SessionLocal
from score_analyzer import calculate_safety_score

BASE_DIR = Path(__file__).resolve().parent
SCORE_RESULT_DIR = BASE_DIR / "score_results"
COACHING_RESULT_DIR = BASE_DIR / "coaching_results"


def save_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description="저장된 분석 결과로 점수와 코칭을 다시 계산합니다.")
    parser.add_argument("--apply", action="store_true", help="계산한 점수를 저장합니다 (없으면 보여 주기만)")
    args = parser.parse_args()

    with SessionLocal() as db:
        trips = db.scalars(
            select(models.Trip).where(models.Trip.fusion_result.is_not(None)).order_by(models.Trip.start_time)
        ).all()
        changed = 0
        for trip in trips:
            speed_result = (trip.telemetry_result or {}).get("speed_result")
            score = calculate_safety_score(trip.fusion_result, speed_result)
            old = float(trip.safety_score) if trip.safety_score is not None else None
            mark = "" if old == score["safety_score"] else " *"
            changed += bool(mark)
            print(f"{trip.trip_id}  {old if old is not None else '-':>5} -> {score['safety_score']:5.1f} {score['grade']}{mark}")
            if args.apply and mark:
                coaching = generate_coaching(fusion_result=trip.fusion_result, score_result=score)
                trip.score_result = score
                trip.safety_score = score["safety_score"]
                trip.coaching = coaching
                save_json(SCORE_RESULT_DIR / f"{trip.trip_id}.json", score)
                save_json(COACHING_RESULT_DIR / f"{trip.trip_id}.json", coaching)
        if args.apply:
            db.commit()
        if args.apply:
            print(f"{len(trips)}개 중 {changed}개 점수를 새로 저장했습니다.")
        else:
            print(f"{len(trips)}개 중 {changed}개 점수가 바뀝니다. 저장하려면 --apply 를 붙여 실행하세요.")


if __name__ == "__main__":
    main()
