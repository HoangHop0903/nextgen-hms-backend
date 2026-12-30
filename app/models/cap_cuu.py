"""Yêu cầu cấp cứu. Nguồn sự thật: ThietKeCSDL/sql/28_cap_cuu.sql."""
from sqlalchemy import BigInteger, Boolean, Column, DateTime, Float, ForeignKey, String, Text, text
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
    MaBacSiTuVan = Column(String(10), ForeignKey('BacSi.MaBacSi'))   # bác sĩ trực nhận tư vấn (51_bac_si_cap_cuu.sql); không phải bên đi đón
    NgayNhanTuVan = Column(DateTime)
    ChiDan = Column(String(1000))


class NhatKyXemCapCuu(Base):
    __tablename__ = 'NhatKyXemCapCuu'
    MaYeuCau = Column(String(10), ForeignKey('YeuCauCapCuu.MaYeuCau', ondelete='CASCADE'), primary_key=True)
    MaBacSi = Column(String(10), ForeignKey('BacSi.MaBacSi'), primary_key=True)
    LucXem = Column(DateTime, nullable=False, server_default=text('now()'))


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
    DaXemHoSo = Column(DateTime)   # lần đầu đội tải hồ sơ bệnh nhân qua lời mời này (43_loi_moi_da_xem_ho_so.sql)


class DangKyDay(Base):
    """Đăng ký nhận thông báo đẩy của một thiết bị (37_dang_ky_thong_bao_day.sql)."""
    __tablename__ = 'DangKyDay'
    MaDangKy = Column(String(10), primary_key=True)
    MaTaiKhoan = Column(String(10), ForeignKey('TaiKhoan.MaTaiKhoan', ondelete='CASCADE'), nullable=False)
    Endpoint = Column(String(500), nullable=False, unique=True)
    P256dh = Column(String(120), nullable=False)
    Auth = Column(String(40), nullable=False)
    NgayTao = Column(DateTime, nullable=False, server_default=text('now()'))


class ViTriBenhNhan(Base):
    """Bệnh nhân cho phép dùng vị trí điện thoại để gọi cấp cứu khi phát hiện nguy kịch + vị trí gần nhất (45_giam_sat_nguy_kich.sql)."""
    __tablename__ = 'ViTriBenhNhan'
    MaBenhNhan = Column(String(10), ForeignKey('BenhNhan.MaBenhNhan', ondelete='CASCADE'), primary_key=True)
    ChoPhep = Column(Boolean, nullable=False, server_default=text('false'))
    ViDo = Column(Float)
    KinhDo = Column(Float)
    DoChinhXac = Column(REAL)
    CapNhat = Column(DateTime)


class GiamSatNguyKich(Base):
    """Ca theo dõi khẩn đang chạy cho một bệnh nhân (45_giam_sat_nguy_kich.sql); một dòng mỗi bệnh nhân."""
    __tablename__ = 'GiamSatNguyKich'
    MaBenhNhan = Column(String(10), ForeignKey('BenhNhan.MaBenhNhan', ondelete='CASCADE'), primary_key=True)
    BatDau = Column(DateTime, nullable=False)
    DaPhatHien = Column(Boolean, nullable=False, server_default=text('false'))
    ThongSo = Column(String(200))
    MaYeuCau = Column(String(10), ForeignKey('YeuCauCapCuu.MaYeuCau', ondelete='SET NULL'))
    TuTao = Column(Boolean, nullable=False, server_default=text('false'))
    KetThuc = Column(DateTime)
    MaTaiKhoanBat = Column(String(10))


class CuocGoiSos(Base):
    """Cuộc gọi thoại mới nhất của một ca cấp cứu (52_goi_thoai_sos.sql)."""
    __tablename__ = 'CuocGoiSos'
    MaYeuCau = Column(String(10), ForeignKey('YeuCauCapCuu.MaYeuCau', ondelete='CASCADE'), primary_key=True)
    MaCuocGoi = Column(String(32), nullable=False)
    MaBacSi = Column(String(10), ForeignKey('BacSi.MaBacSi'), nullable=False)
    NguoiGoi = Column(String(2), nullable=False)
    TrangThai = Column(String(8), nullable=False)
    LoiMoi = Column(Text)
    TraLoi = Column(Text)
    NgayTao = Column(DateTime, nullable=False)
    ThayBN = Column(DateTime, nullable=False)
    ThayBS = Column(DateTime, nullable=False)


class HoiChanThanhVien(Base):
    """Bác sĩ trong phòng hội chẩn của một ca (53_phong_hoi_chan.sql)."""
    __tablename__ = 'HoiChanThanhVien'
    MaYeuCau = Column(String(10), ForeignKey('YeuCauCapCuu.MaYeuCau', ondelete='CASCADE'), primary_key=True)
    MaBacSi = Column(String(10), ForeignKey('BacSi.MaBacSi'), primary_key=True)
    MaBacSiMoi = Column(String(10), ForeignKey('BacSi.MaBacSi'), nullable=False)
    ThayLuc = Column(DateTime)


class HoiChanTin(Base):
    """Chat, chỉ định và số đo tại chỗ trong phòng hội chẩn (53_phong_hoi_chan.sql)."""
    __tablename__ = 'HoiChanTin'
    MaTin = Column(String(10), primary_key=True)
    MaYeuCau = Column(String(10), ForeignKey('YeuCauCapCuu.MaYeuCau', ondelete='CASCADE'), nullable=False)
    Loai = Column(String(7), nullable=False)
    MaBacSi = Column(String(10), ForeignKey('BacSi.MaBacSi'))
    MaDoi = Column(String(10), ForeignKey('DoiCuuHo.MaDoi'))
    NoiDung = Column(String(500), nullable=False)
    NgayTao = Column(DateTime, nullable=False)
    NgayNhan = Column(DateTime)
    NgayLam = Column(DateTime)
    NgayHuy = Column(DateTime)


class HoiChanVideo(Base):
    """Ai đang trong cuộc gọi video của phòng hội chẩn (54_hoi_chan_video.sql)."""
    __tablename__ = 'HoiChanVideo'
    MaYeuCau = Column(String(10), ForeignKey('YeuCauCapCuu.MaYeuCau', ondelete='CASCADE'), primary_key=True)
    MaBacSi = Column(String(10), ForeignKey('BacSi.MaBacSi'), primary_key=True)
    Phien = Column(String(32), nullable=False)
    NhipLuc = Column(DateTime, nullable=False)


class HoiChanTinHieu(Base):
    """Offer / answer WebRTC giữa hai người trong cuộc (54_hoi_chan_video.sql)."""
    __tablename__ = 'HoiChanTinHieu'
    Id = Column(BigInteger, primary_key=True, autoincrement=True)
    MaYeuCau = Column(String(10), ForeignKey('YeuCauCapCuu.MaYeuCau', ondelete='CASCADE'), nullable=False)
    TuPhien = Column(String(32), nullable=False)
    DenPhien = Column(String(32), nullable=False)
    Loai = Column(String(6), nullable=False)
    Sdp = Column(Text, nullable=False)
    NgayTao = Column(DateTime, nullable=False)
