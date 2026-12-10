"""Khóa xác thực (passkey/WebAuthn) của tài khoản. Nguồn sự thật: ThietKeCSDL/sql/25_xac_thuc_sinh_trac.sql.
Chỉ lưu khóa CÔNG KHAI; dữ liệu khuôn mặt/vân tay không bao giờ rời thiết bị."""
from sqlalchemy import BigInteger, Boolean, Column, DateTime, ForeignKey, String, Text, text

from app.core.database import Base


class KhoaXacThuc(Base):
    __tablename__ = 'KhoaXacThuc'
    MaKhoa = Column(String(10), primary_key=True)
    MaTaiKhoan = Column(String(10), ForeignKey('TaiKhoan.MaTaiKhoan'), nullable=False)
    IdThongTin = Column(String(512), nullable=False, unique=True)     # credential id (base64url)
    KhoaCongKhai = Column(Text, nullable=False)                        # khóa công khai COSE (base64url)
    SoLanKy = Column(BigInteger, nullable=False, server_default=text('0'))
    RpId = Column(String(255), nullable=False)
    TenThietBi = Column(String(60))
    NgayTao = Column(DateTime, nullable=False, server_default=text('now()'))
    LanDungCuoi = Column(DateTime)
    DaThuHoi = Column(Boolean, nullable=False, server_default=text('false'))
