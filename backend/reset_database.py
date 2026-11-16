# RiskZero Development Database Reset
#
# 주의:
# 개발용 riskzero_db의 기존 테스트 테이블을 삭제하고
# 최신 ERD 기준 5개 테이블을 다시 생성한다.
#
# 생성 테이블:
# 1. users
# 2. trips
# 3. videos
# 4. telemetry
# 5. risk_events

from sqlalchemy import text

from database import Base, engine
import models


# =========================================================
# 데이터베이스 초기화
# =========================================================

def reset_database():

    print("=" * 60)
    print("RiskZero 데이터베이스 초기화를 시작합니다.")
    print("=" * 60)

    with engine.begin() as connection:

        # -------------------------------------------------
        # 기존 개발 테이블 제거
        #
        # sensors는 이전 구조에서 사용했던 테이블이므로
        # 함께 제거한다.
        # -------------------------------------------------

        connection.execute(
            text(
                """
                DROP TABLE IF EXISTS risk_events CASCADE;
                DROP TABLE IF EXISTS telemetry CASCADE;
                DROP TABLE IF EXISTS sensors CASCADE;
                DROP TABLE IF EXISTS videos CASCADE;
                DROP TABLE IF EXISTS trips CASCADE;
                DROP TABLE IF EXISTS users CASCADE;
                """
            )
        )

    print("기존 테스트 테이블 삭제 완료")

    # -----------------------------------------------------
    # 최신 models.py 기준 테이블 생성
    # -----------------------------------------------------

    Base.metadata.create_all(
        bind=engine
    )

    print("새 테이블 생성 완료")

    print()
    print("생성된 테이블:")
    print(" - users")
    print(" - trips")
    print(" - videos")
    print(" - telemetry")
    print(" - risk_events")

    print()
    print("=" * 60)
    print("RiskZero 데이터베이스 초기화 완료")
    print("=" * 60)


# =========================================================
# 실행
# =========================================================

if __name__ == "__main__":

    reset_database()