"""Nhật ký gửi bản sao phiếu khám. Nguồn sự thật: ThietKeCSDL/sql/33_xac_minh_email_ban_sao.sql."""
from sqlalchemy import Column, DateTime, ForeignKey, String, text

from app.core.database import Base


class NhatKyGuiBanSao(Base):
    __tablename__ = 'NhatKyGuiBanSao'
    MaNhatKy = Column(String(10), primary_key=True)
    MaBenhNhan = Column(String(10), ForeignKey('BenhNhan.MaBenhNhan'), nullable=False)
    MaPhieuKham = Column(String(10), ForeignKey('PhieuKham.MaPhieuKham'), nullable=False)
    NgayGui = Column(DateTime, nullable=False, server_default=text('now()'))
    TrangThai = Column(String(6), nullable=False, server_default='DaGui')   # DaGui | Loi
