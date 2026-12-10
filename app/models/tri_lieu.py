"""Mô hình nhóm bảng phục hồi chức năng tại nhà (8 bảng, ERD v3). Nguồn sự thật: ThietKeCSDL/sql/04_erd_v3_tri_lieu.sql.
Mọi CHECK/UNIQUE/trigger (RB-48..RB-56) nằm ở CSDL; mô hình chỉ khai báo cột và khóa."""
from sqlalchemy import Boolean, Column, Date, DateTime, ForeignKey, Numeric, SmallInteger, String, text
from sqlalchemy.dialects.postgresql import JSONB

from app.core.database import Base


class BaiTap(Base):
    __tablename__ = 'BaiTap'
    MaBaiTap = Column(String(10), primary_key=True)
    TenBaiTap = Column(String(100), nullable=False, unique=True)
    MoTa = Column(String(1000))
    VideoHuongDan = Column(String(500))
    NhomCo = Column(String(50))
    MucDo = Column(String(20), nullable=False, server_default='De')        # De | TrungBinh | Kho
    GocNhin = Column(String(10), nullable=False)                           # Truoc | Nghieng
    KhopChinh = Column(String(10), nullable=False)                         # KHUYU | VAI | GOI | HONG
    ChongChiDinh = Column(String(500))
    TrangThai = Column(Boolean, nullable=False, server_default=text('true'))


class PhaBaiTap(Base):
    __tablename__ = 'PhaBaiTap'
    MaBaiTap = Column(String(10), ForeignKey('BaiTap.MaBaiTap'), primary_key=True)
    ThuTuPha = Column(SmallInteger, primary_key=True)
    TenPha = Column(String(50), nullable=False)
    ThoiGianGiuGiay = Column(SmallInteger, nullable=False, server_default=text('0'))


class GocMucTieu(Base):
    __tablename__ = 'GocMucTieu'
    MaBaiTap = Column(String(10), primary_key=True)
    ThuTuPha = Column(SmallInteger, primary_key=True)
    Khop = Column(String(10), primary_key=True)                            # KHUYU | VAI | GOI | HONG | THAN
    GocMucTieu = Column(Numeric(5, 1), nullable=False)
    DungSai = Column(Numeric(4, 1), nullable=False)
    LoiNhac = Column(String(100))


class LieuTrinhPhucHoi(Base):
    __tablename__ = 'LieuTrinhPhucHoi'
    MaLieuTrinh = Column(String(10), primary_key=True)
    MaBenhNhan = Column(String(10), ForeignKey('BenhNhan.MaBenhNhan'), nullable=False)
    MaBacSi = Column(String(10), ForeignKey('BacSi.MaBacSi'), nullable=False)
    MucTieu = Column(String(500))
    NgayBatDau = Column(Date, nullable=False)
    NgayKetThuc = Column(Date, nullable=False)
    TrangThai = Column(String(20), nullable=False, server_default='Nhap')  # Nhap | DangThucHien | HoanThanh | Huy
    NgayTao = Column(DateTime, nullable=False)


class ChiTietLieuTrinh(Base):
    __tablename__ = 'ChiTietLieuTrinh'
    MaLieuTrinh = Column(String(10), ForeignKey('LieuTrinhPhucHoi.MaLieuTrinh'), primary_key=True)
    MaBaiTap = Column(String(10), ForeignKey('BaiTap.MaBaiTap'), primary_key=True)
    Ben = Column(String(5), primary_key=True)                              # Trai | Phai
    SoHiep = Column(SmallInteger, nullable=False)
    SoLanMoiHiep = Column(SmallInteger, nullable=False)
    TanSuatTuan = Column(SmallInteger, nullable=False)
    GhiChu = Column(String(255))


class DongYGhiNhan(Base):
    __tablename__ = 'DongYGhiNhan'
    MaDongY = Column(String(10), primary_key=True)
    MaBenhNhan = Column(String(10), ForeignKey('BenhNhan.MaBenhNhan'), nullable=False)
    LoaiDongY = Column(String(30), nullable=False)
    PhienBanVanBan = Column(String(20), nullable=False)
    NgayDongY = Column(DateTime, nullable=False)
    NgayThuHoi = Column(DateTime)


class BuoiTap(Base):
    __tablename__ = 'BuoiTap'
    MaBuoiTap = Column(String(10), primary_key=True)
    MaLieuTrinh = Column(String(10), ForeignKey('LieuTrinhPhucHoi.MaLieuTrinh'), nullable=False)
    ThoiGianBatDau = Column(DateTime, nullable=False)
    ThoiGianKetThuc = Column(DateTime)
    DiemDauTruoc = Column(SmallInteger)
    DiemDauSau = Column(SmallInteger)
    DungSom = Column(Boolean, nullable=False, server_default=text('false'))
    LyDoDung = Column(String(200))
    GhiChu = Column(String(500))
    NguoiTap = Column(String(10), nullable=False, server_default='BanThan')       # BanThan | NguoiNha | Khac
    MaNguoiNha = Column(String(10), ForeignKey('NguoiNha.MaNguoiNha'))
    TenNguoiKhac = Column(String(100))
    ChiSoCoThe = Column(JSONB)                                                     # tỷ lệ cơ thể đo trong buổi (không có ảnh)
    CanhBaoNguoiTap = Column(Boolean, nullable=False, server_default=text('false'))
    DoLechCoThe = Column(Numeric(5, 3))
    VoHieu = Column(Boolean, nullable=False, server_default=text('false'))
    LyDoXuLy = Column(String(200))
    MaBacSiXuLy = Column(String(10), ForeignKey('BacSi.MaBacSi'))
    NgayXuLy = Column(DateTime)
    DaXacThuc = Column(Boolean, nullable=False, server_default=text('false'))   # mở buổi sau khi xác thực bằng Face ID/vân tay (passkey)


class MauCoThe(Base):
    __tablename__ = 'MauCoThe'
    MaBenhNhan = Column(String(10), ForeignKey('BenhNhan.MaBenhNhan'), primary_key=True)
    Truoc = Column(JSONB)
    Nghieng = Column(JSONB)
    NgayCapNhat = Column(DateTime, nullable=False, server_default=text('now()'))


class KetQuaBaiTap(Base):
    __tablename__ = 'KetQuaBaiTap'
    MaBuoiTap = Column(String(10), ForeignKey('BuoiTap.MaBuoiTap'), primary_key=True)
    MaBaiTap = Column(String(10), ForeignKey('BaiTap.MaBaiTap'), primary_key=True)
    Ben = Column(String(5), primary_key=True)
    SoLanDat = Column(SmallInteger, nullable=False, server_default=text('0'))
    SoLanSai = Column(SmallInteger, nullable=False, server_default=text('0'))
    GocLonNhat = Column(Numeric(5, 1))
    GocNhoNhat = Column(Numeric(5, 1))
