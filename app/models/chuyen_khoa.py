"""Đề nghị chuyển chuyên khoa của bác sĩ. Nguồn sự thật: ThietKeCSDL/sql/23_chuyen_khoa_de_nghi.sql."""
from sqlalchemy import Boolean, Column, Date, DateTime, ForeignKey, String, text

from app.core.database import Base


class DeNghiChuyenKhoa(Base):
    __tablename__ = 'DeNghiChuyenKhoa'
    MaDeNghi = Column(String(10), primary_key=True)
    MaPhieuKham = Column(String(10), ForeignKey('PhieuKham.MaPhieuKham'), nullable=False)
    MaBenhNhan = Column(String(10), ForeignKey('BenhNhan.MaBenhNhan'), nullable=False)
    MaBacSi = Column(String(10), ForeignKey('BacSi.MaBacSi'), nullable=False)
    MaChuyenKhoaDen = Column(String(10), ForeignKey('ChuyenKhoa.MaChuyenKhoa'), nullable=False)
    LyDo = Column(String(255), nullable=False)
    NgayTao = Column(DateTime, nullable=False, server_default=text('now()'))
    HanDen = Column(Date, nullable=False)
    DaHuy = Column(Boolean, nullable=False, server_default=text('false'))
