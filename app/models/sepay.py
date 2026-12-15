"""Giao dịch SePay đã nhận. Nguồn sự thật: ThietKeCSDL/sql/41_sepay.sql."""
from sqlalchemy import BigInteger, Boolean, Column, DateTime, String, text

from app.core.database import Base


class GiaoDichSePay(Base):
    __tablename__ = 'GiaoDichSePay'
    MaSePay = Column(BigInteger, primary_key=True, autoincrement=False)   # mã giao dịch của SePay: khóa chống tính tiền trùng
    MaHoaDon = Column(String(10))
    SoTien = Column(BigInteger, nullable=False)
    NoiDung = Column(String(300))
    NganHang = Column(String(60))
    SoTaiKhoan = Column(String(40))
    ThoiGianGD = Column(String(30))
    MaThamChieu = Column(String(80))
    KetQua = Column(String(20), nullable=False)
    GhiChu = Column(String(300))
    NgayNhan = Column(DateTime, nullable=False, server_default=text('now()'))
    DaXuLy = Column(Boolean, nullable=False, server_default=text('false'))
    NgayXuLy = Column(DateTime)
    NguoiXuLy = Column(String(10))
    GhiChuXuLy = Column(String(200))
