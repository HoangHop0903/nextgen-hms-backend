"""Đánh giá lượt khám. Nguồn sự thật: ThietKeCSDL/sql/26_danh_gia_kham.sql."""
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, SmallInteger, String, text

from app.core.database import Base


class DanhGiaKham(Base):
    __tablename__ = 'DanhGiaKham'
    MaDanhGia = Column(String(10), primary_key=True)
    MaDatLich = Column(String(10), ForeignKey('DatLichKham.MaDatLich'), nullable=False, unique=True)
    MaBenhNhan = Column(String(10), ForeignKey('BenhNhan.MaBenhNhan'), nullable=False)
    SoSao = Column(SmallInteger, nullable=False)
    NoiDung = Column(String(300), nullable=False)
    TrangThai = Column(String(10), nullable=False, server_default='ChoDuyet')     # ChoDuyet | DaDuyet | An
    LaMau = Column(Boolean, nullable=False, server_default=text('false'))
    NgayTao = Column(DateTime, nullable=False, server_default=text('now()'))
    NgayDuyet = Column(DateTime)
