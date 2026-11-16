# RiskZero Demo User 생성
#
# 현재 졸업작품 범위에서는 로그인 기능을 구현하지 않고
# 시연용 사용자 1명을 PostgreSQL에 미리 생성한다.

from sqlalchemy import select

from database import SessionLocal
from models import User


DEMO_EMAIL = "demo@riskzero.local"
DEMO_NAME = "RiskZero Demo User"


def create_demo_user():

    db = SessionLocal()

    try:

        existing_user = db.scalar(
            select(User).where(
                User.email == DEMO_EMAIL
            )
        )

        if existing_user is not None:

            print("이미 시연용 사용자가 존재합니다.")
            print(f"user_id: {existing_user.user_id}")
            print(f"email: {existing_user.email}")
            print(f"name: {existing_user.name}")

            return

        demo_user = User(
            email=DEMO_EMAIL,
            name=DEMO_NAME,
        )

        db.add(
            demo_user
        )

        db.commit()

        db.refresh(
            demo_user
        )

        print("=" * 60)
        print("RiskZero 시연용 사용자 생성 완료")
        print("=" * 60)

        print(f"user_id: {demo_user.user_id}")
        print(f"email: {demo_user.email}")
        print(f"name: {demo_user.name}")

    except Exception as error:

        db.rollback()

        print("시연용 사용자 생성 실패")
        print(error)

        raise

    finally:

        db.close()


if __name__ == "__main__":

    create_demo_user()