# RiskZero PostgreSQL Database 설정

import os

from dotenv import load_dotenv
from sqlalchemy import URL, create_engine, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker


# =========================================================
# 환경 변수 로드
# =========================================================

load_dotenv()


DB_HOST = os.getenv(
    "DB_HOST",
    "localhost"
)

DB_PORT = int(
    os.getenv(
        "DB_PORT",
        "5432"
    )
)

DB_NAME = os.getenv(
    "DB_NAME",
    "riskzero_db"
)

DB_USER = os.getenv(
    "DB_USER",
    "postgres"
)

DB_PASSWORD = os.getenv(
    "DB_PASSWORD"
)


if not DB_PASSWORD:
    raise RuntimeError(
        "DB_PASSWORD가 설정되지 않았습니다. "
        ".env 파일을 확인하세요."
    )


# =========================================================
# PostgreSQL 연결 URL
# =========================================================

DATABASE_URL = URL.create(
    drivername="postgresql+psycopg",
    username=DB_USER,
    password=DB_PASSWORD,
    host=DB_HOST,
    port=DB_PORT,
    database=DB_NAME
)


# =========================================================
# SQLAlchemy Engine
# =========================================================

engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True
)


# =========================================================
# DB Session
# =========================================================

SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False
)


# =========================================================
# SQLAlchemy Base
# =========================================================

class Base(
    DeclarativeBase
):
    pass


# =========================================================
# FastAPI Dependency
# =========================================================

def get_db():

    db = SessionLocal()

    try:

        yield db

    finally:

        db.close()


# =========================================================
# DB 연결 테스트
# =========================================================

def test_database_connection():

    try:

        with engine.connect() as connection:

            result = connection.execute(
                text(
                    "SELECT current_database(), current_user;"
                )
            )

            database_name, user_name = result.one()

            print(
                "PostgreSQL 연결 성공"
            )

            print(
                f"Database: {database_name}"
            )

            print(
                f"User: {user_name}"
            )

    except Exception as error:

        print(
            "PostgreSQL 연결 실패"
        )

        print(
            error
        )


# =========================================================
# 직접 실행 시 연결 테스트
# =========================================================

if __name__ == "__main__":

    test_database_connection()