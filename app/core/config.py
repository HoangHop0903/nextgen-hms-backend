"""Cấu hình đọc từ biến môi trường (hoặc tệp .env khi chạy cục bộ). Không có giá trị bí mật nào nằm trong mã nguồn."""
from pydantic import Field
from pydantic_settings import BaseSettings
from dotenv import load_dotenv

load_dotenv()


class Settings(BaseSettings):
    PROJECT_NAME: str = "NextGen HMS"
    API_V1_STR: str = "/api/v1"

    # Chuỗi kết nối PostgreSQL (bắt buộc). Lược đồ do 01_erd_v2_schema.sql, 02_erd_v2_rules.sql, 03_bai_viet.sql tạo; backend không tự tạo bảng.
    DATABASE_URL: str

    SECRET_KEY: str = Field(min_length=32)  # bắt buộc, tối thiểu 32 ký tự
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24  # 24 giờ
    GHI_NHO_DANG_NHAP_NGAY: int = 30  # phiên "ghi nhớ đăng nhập" (chỉ BENHNHAN, CUUHO)

    @property
    def database_url(self) -> str:
        url = self.DATABASE_URL.strip()
        if url.startswith("postgres://"):  # một số nhà cung cấp trả dạng cũ
            url = "postgresql://" + url[len("postgres://"):]
        if url.startswith("postgresql://"):  # chỉ định rõ thư viện psycopg2 (SQLAlchemy mới có thể mặc định sang psycopg đời 3)
            url = "postgresql+psycopg2://" + url[len("postgresql://"):]
        return url


settings = Settings()
