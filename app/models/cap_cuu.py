"""Yêu cầu cấp cứu. Nguồn sự thật: ThietKeCSDL/sql/28_cap_cuu.sql."""
from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, String, text
from sqlalchemy.types import REAL

from app.core.database import Base


class BacSiTruc(Base):
    __tablename__ = 'BacSiTruc'
    MaBacSi = Column(String(10), ForeignKey('BacSi.MaBacSi'), primary_key=True)
    DangTruc = Column(Boolean, nullable=False, server_default=text('false'))
    ViDo = Column(Float)
    KinhDo = Column(Float)
    DoChinhXac = Column(REAL)
    CapNhat = Column(DateTime, nullable=False, server_default=text('now()'))


class DoiCuuHo(Base):
    """Đội cứu hộ (35_doi_cuu_ho.sql): một tài khoản dùng chung cho cả đội."""
    __tablename__ = 'DoiCuuHo'
    MaDoi = Column(String(10), primary_key=True)
    MaTaiKhoan = Column(String(10), ForeignKey('TaiKhoan.MaTaiKhoan'), nullable=False, unique=True)
    TenDoi = Column(String(100), nullable=False)
    BienSo = Column(String(20), nullable=False)
    SDT = Column(String(15), nullable=False)
    TrangThai = Column(Boolean, nullable=False, server_default=text('true'))
    DangTruc = Column(Boolean, nullable=False, server_default=text('false'))
    ViDo = Column(Float)
    KinhDo = Column(Float)
    DoChinhXac = Column(REAL)
    CapNhat = Column(DateTime, nullable=False, server_default=text('now()'))


class YeuCauCapCuu(Base):
    __tablename__ = 'YeuCauCapCuu'
    MaYeuCau = Column(String(10), primary_key=True)
    MaBenhNhan = Column(String(10), ForeignKey('BenhNhan.MaBenhNhan'), nullable=False)
    ViDo = Column(Float, nullable=False)
    KinhDo = Column(Float, nullable=False)
    DoChinhXac = Column(REAL)
    MoTa = Column(String(300))
    TrangThai = Column(String(12), nullable=False, server_default='TimBacSi')
    MaBacSi = Column(String(10), ForeignKey('BacSi.MaBacSi'))
    MaDoi = Column(String(10), ForeignKey('DoiCuuHo.MaDoi'))
    NgayTao = Column(DateTime, nullable=False, server_default=text('now()'))
    BatDauTim = Column(DateTime, nullable=False, server_default=text('now()'))
    NgayNhan = Column(DateTime)
    NgayKetThuc = Column(DateTime)
    KetQua = Column(String(500))


class LoiMoiCapCuu(Base):
    __tablename__ = 'LoiMoiCapCuu'
    MaLoiMoi = Column(String(10), primary_key=True)
    MaYeuCau = Column(String(10), ForeignKey('YeuCauCapCuu.MaYeuCau', ondelete='CASCADE'), nullable=False)
    MaBacSi = Column(String(10), ForeignKey('BacSi.MaBacSi'))
    MaDoi = Column(String(10), ForeignKey('DoiCuuHo.MaDoi'))
    KhoangCachKm = Column(REAL, nullable=False)
    TrangThai = Column(String(10), nullable=False, server_default='ChoPhanHoi')
    NgayGui = Column(DateTime, nullable=False, server_default=text('now()'))
    HetHan = Column(DateTime, nullable=False)
