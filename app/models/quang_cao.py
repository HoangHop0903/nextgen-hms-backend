"""Thư quảng cáo. Nguồn sự thật: ThietKeCSDL/sql/31_thu_quang_cao.sql."""
from sqlalchemy import Column, DateTime, ForeignKey, String, text

from app.core.database import Base


class ChienDichQuangCao(Base):
    __tablename__ = 'ChienDichQuangCao'
    MaChienDich = Column(String(10), primary_key=True)
    TieuDe = Column(String(120), nullable=False)
    NoiDung = Column(String(5000), nullable=False)
    TrangThai = Column(String(8), nullable=False, server_default='Nhap')    # Nhap | DangGui | Xong | Dung
    NgayTao = Column(DateTime, nullable=False, server_default=text('now()'))
    MaTaiKhoanTao = Column(String(10), ForeignKey('TaiKhoan.MaTaiKhoan'))
    NgayBatDauGui = Column(DateTime)


class NhatKyQuangCao(Base):
    __tablename__ = 'NhatKyQuangCao'
    MaChienDich = Column(String(10), ForeignKey('ChienDichQuangCao.MaChienDich', ondelete='CASCADE'), primary_key=True)
    MaBenhNhan = Column(String(10), ForeignKey('BenhNhan.MaBenhNhan'), primary_key=True)
    TrangThai = Column(String(7), nullable=False, server_default='ChoGui')  # ChoGui | DaGui | Loi | BoQua
    NgayGui = Column(DateTime)
