import os

from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool
from sqlalchemy.orm import declarative_base, sessionmaker
from app.core.config import settings

# Trên Vercel (serverless) mỗi lần gọi có thể là một tiến trình mới, giữ hàng đợi kết nối sẽ làm cạn kết nối của Supabase: dùng NullPool (mở rồi đóng ngay).
if os.environ.get("VERCEL"):
    engine = create_engine(settings.database_url, echo=False, poolclass=NullPool)
else:
    engine = create_engine(settings.database_url, echo=False, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)

Base = declarative_base()


def get_db():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
