"""Mô hình dữ liệu khớp ERD v2 (24 bảng) + bảng BaiViet. Nguồn sự thật: ThietKeCSDL/sql/01_erd_v2_schema.sql,
02_erd_v2_rules.sql, 03_bai_viet.sql. Các ràng buộc CHECK/UNIQUE/trigger nằm ở CSDL, mô hình chỉ khai báo cột và khóa."""
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy import (LargeBinary, Column, String, Boolean, Date, Time, Numeric, DateTime, ForeignKey, Integer, Text,
                        SmallInteger, CheckConstraint, Index, text)
from sqlalchemy.orm import relationship
from app.core.database import Base


class TaiKhoan(Base):
    __tablename__ = 'TaiKhoan'
    MaTaiKhoan = Column(String(10), primary_key=True)
    TenDangNhap = Column(String(50), unique=True, nullable=False)
    MatKhau = Column(String(255), nullable=False)
    Email = Column(String(100), unique=True)
    VaiTro = Column(String(20), nullable=False)  # ADMIN | BENHNHAN | BACSI | NHANVIEN
    TrangThai = Column(Boolean, nullable=False, server_default=text('true'))
    EmailDaXacMinh = Column(Boolean, nullable=False, server_default=text('false'))   # 33_xac_minh_email_ban_sao.sql
    NgayXacMinhEmail = Column(DateTime)


class BenhNhan(Base):
    __tablename__ = 'BenhNhan'
    MaBenhNhan = Column(String(10), primary_key=True)
    MaTaiKhoan = Column(String(10), ForeignKey('TaiKhoan.MaTaiKhoan'), unique=True)
    HoTen = Column(String(100), nullable=False)
    NgaySinh = Column(Date, nullable=False)
    GioiTinh = Column(String(10), nullable=False)  # Nam | Nữ | Khác
    CCCD = Column(String(12), unique=True)  # 12 chữ số
    SDT = Column(String(15), nullable=False)  # 10-11 chữ số
    DiaChi = Column(String(255))
    SoBHYT = Column(String(15), unique=True)
    TienSuDiUng = Column(String(255))
    AnhDaiDien = Column(String(255))
    TrangThai = Column(Boolean, nullable=False, server_default=text('true'))
    NhanQuangCao = Column(Boolean, nullable=False, server_default=text('false'))   # đồng ý nhận thư quảng cáo (31_thu_quang_cao.sql)
    NgayDongYQuangCao = Column(DateTime)

    taikhoan = relationship("TaiKhoan")


class NguoiNha(Base):
    __tablename__ = 'NguoiNha'
    MaNguoiNha = Column(String(10), primary_key=True)
    HoTen = Column(String(100), nullable=False)
    SDT = Column(String(15), nullable=False)
    CCCD = Column(String(12), unique=True)
    DiaChi = Column(String(255))


class BenhNhanNguoiNha(Base):
    """Bảng nối BenhNhan_NguoiNha: quan hệ nằm ở đây (một người nhà có thể liên quan nhiều bệnh nhân)."""
    __tablename__ = 'BenhNhan_NguoiNha'
    MaBenhNhan = Column(String(10), ForeignKey('BenhNhan.MaBenhNhan'), primary_key=True)
    MaNguoiNha = Column(String(10), ForeignKey('NguoiNha.MaNguoiNha'), primary_key=True)
    QuanHe = Column(String(50), nullable=False)


class HoSoBenhAn(Base):
    __tablename__ = 'HoSoBenhAn'
    MaHoSo = Column(String(10), primary_key=True)
    MaBenhNhan = Column(String(10), ForeignKey('BenhNhan.MaBenhNhan'), nullable=False, unique=True)
    NgayLap = Column(Date, nullable=False)
    TienSuBenh = Column(String(255))
    GhiChu = Column(String(255))


class NhanVien(Base):
    __tablename__ = 'NhanVien'
    MaNhanVien = Column(String(10), primary_key=True)
    MaTaiKhoan = Column(String(10), ForeignKey('TaiKhoan.MaTaiKhoan'), nullable=False, unique=True)
    HoTen = Column(String(100), nullable=False)
    NgaySinh = Column(Date)
    GioiTinh = Column(String(10))
    SDT = Column(String(15))
    DiaChi = Column(String(255))
    ChucVu = Column(String(50))
    AnhDaiDien = Column(String(255))
    TrangThai = Column(Boolean, nullable=False, server_default=text('true'))

    taikhoan = relationship("TaiKhoan")


class ChuyenKhoa(Base):
    __tablename__ = 'ChuyenKhoa'
    MaChuyenKhoa = Column(String(10), primary_key=True)
    TenChuyenKhoa = Column(String(100), nullable=False, unique=True)
    MoTa = Column(String(255))
    TrangThai = Column(Boolean, nullable=False, server_default=text('true'))
    MauKham = Column(String(10))  # mẫu khám áp dụng (PK-NTQ...), null = mẫu chung


class PhongKham(Base):
    __tablename__ = 'PhongKham'
    MaPhong = Column(String(10), primary_key=True)
    MaChuyenKhoa = Column(String(10), ForeignKey('ChuyenKhoa.MaChuyenKhoa'), nullable=False)
    TenPhong = Column(String(100), nullable=False, unique=True)
    Tang = Column(Integer)
    Khu = Column(String(50))
    TrangThai = Column(Boolean, nullable=False, server_default=text('true'))

    chuyenkhoa = relationship("ChuyenKhoa")


class BacSi(Base):
    __tablename__ = 'BacSi'
    MaBacSi = Column(String(10), primary_key=True)
    MaTaiKhoan = Column(String(10), ForeignKey('TaiKhoan.MaTaiKhoan'), nullable=False, unique=True)
    MaChuyenKhoa = Column(String(10), ForeignKey('ChuyenKhoa.MaChuyenKhoa'), nullable=False)
    HoTen = Column(String(100), nullable=False)
    HocVi = Column(String(50))
    SDT = Column(String(15))
    Email = Column(String(100))
    AnhDaiDien = Column(String(255))
    TrangThai = Column(Boolean, nullable=False, server_default=text('true'))
    TapTaiNha = Column(Boolean, nullable=False, server_default=text('false'))  # được lập liệu trình tập tại nhà
    KinhNghiemNam = Column(SmallInteger)   # hiện ở popup bác sĩ trên trang chủ
    GioiThieu = Column(String(600))
    ChuyenMon = Column(String(300))
    ThanhTich = Column(String(1500))       # mỗi dòng một thành tích

    taikhoan = relationship("TaiKhoan")
    chuyenkhoa = relationship("ChuyenKhoa")


class CaKham(Base):
    __tablename__ = 'CaKham'
    MaCaKham = Column(String(10), primary_key=True)
    TenCa = Column(String(50), nullable=False, unique=True)
    GioBatDau = Column(Time, nullable=False)
    GioKetThuc = Column(Time, nullable=False)
    TrangThai = Column(Boolean, nullable=False, server_default=text('true'))


class LichPhongKham(Base):
    """Số lượt đã đặt KHÔNG lưu ở đây (v2 bỏ cột SoLuongDaDat); tính từ DatLichKham hoặc view v_lich_con_cho."""
    __tablename__ = 'LichPhongKham'
    MaLichPhong = Column(String(10), primary_key=True)
    MaPhong = Column(String(10), ForeignKey('PhongKham.MaPhong'), nullable=False)
    MaCaKham = Column(String(10), ForeignKey('CaKham.MaCaKham'), nullable=False)
    NgayKham = Column(Date, nullable=False)
    SoLuongToiDa = Column(Integer, nullable=False)
    TrangThai = Column(String(20), nullable=False, server_default='HoatDong')  # HoatDong | Ngung

    phong = relationship("PhongKham")
    cakham = relationship("CaKham")


class LichLamViec(Base):
    __tablename__ = 'LichLamViec'
    MaLichLamViec = Column(String(10), primary_key=True)
    MaBacSi = Column(String(10), ForeignKey('BacSi.MaBacSi'), nullable=False)
    MaLichPhong = Column(String(10), ForeignKey('LichPhongKham.MaLichPhong'), nullable=False)
    TrangThai = Column(String(20), nullable=False, server_default='HoatDong')  # HoatDong | Ngung

    bacsi = relationship("BacSi")
    lichphong = relationship("LichPhongKham")


class BangGiaKham(Base):
    __tablename__ = 'BangGiaKham'
    MaBangGia = Column(String(10), primary_key=True)
    MaChuyenKhoa = Column(String(10), ForeignKey('ChuyenKhoa.MaChuyenKhoa'), nullable=False)
    TenDichVu = Column(String(100), nullable=False)
    GiaKham = Column(Numeric(18, 2), nullable=False)
    TrangThai = Column(Boolean, nullable=False, server_default=text('true'))

    chuyenkhoa = relationship("ChuyenKhoa")


class DatLichKham(Base):
    __tablename__ = 'DatLichKham'
    MaDatLich = Column(String(10), primary_key=True)
    MaBenhNhan = Column(String(10), ForeignKey('BenhNhan.MaBenhNhan'), nullable=False)
    MaLichLamViec = Column(String(10), ForeignKey('LichLamViec.MaLichLamViec'), nullable=False)
    MaBangGia = Column(String(10), ForeignKey('BangGiaKham.MaBangGia'), nullable=False)
    NgayDat = Column(DateTime, nullable=False)
    KhungGio = Column(Time, nullable=False)
    LyDoKham = Column(String(255))
    TrangThai = Column(String(20), nullable=False, server_default='Chờ xác nhận')
    LoaiDat = Column(String(20), nullable=False)  # Online | TaiQuay

    benhnhan = relationship("BenhNhan")
    lichlamviec = relationship("LichLamViec")
    banggia = relationship("BangGiaKham")


class LichSuDatLich(Base):
    __tablename__ = 'LichSuDatLich'
    MaLichSu = Column(String(10), primary_key=True)
    MaDatLich = Column(String(10), ForeignKey('DatLichKham.MaDatLich'), nullable=False)
    ThoiGianThayDoi = Column(DateTime, nullable=False)
    NoiDung = Column(String(255))
    TrangThai = Column(String(20))


class PhieuTiepNhan(Base):
    __tablename__ = 'PhieuTiepNhan'
    MaPhieuTiepNhan = Column(String(10), primary_key=True)
    MaDatLich = Column(String(10), ForeignKey('DatLichKham.MaDatLich'), nullable=False, unique=True)
    MaNhanVien = Column(String(10), ForeignKey('NhanVien.MaNhanVien'), nullable=False)
    NgayTiepNhan = Column(DateTime, nullable=False)
    SoThuTu = Column(Integer, nullable=False)
    TrangThai = Column(String(20), nullable=False, server_default='Chờ khám')

    datlich = relationship("DatLichKham")
    nhanvien = relationship("NhanVien")


class PhieuKham(Base):
    """v2: không còn MaBenhNhan, MaBacSi, MaPhong; suy ra qua PhieuTiepNhan -> DatLichKham -> LichLamViec -> LichPhongKham
    (xem view v_phieu_kham_day_du)."""
    __tablename__ = 'PhieuKham'
    MaPhieuKham = Column(String(10), primary_key=True)
    MaPhieuTiepNhan = Column(String(10), ForeignKey('PhieuTiepNhan.MaPhieuTiepNhan'), nullable=False, unique=True)
    NgayKham = Column(DateTime, nullable=False)
    TrieuChung = Column(String(255))
    ChanDoan = Column(String(255))
    KetLuan = Column(String(255))
    GhiChu = Column(String(255))
    MaICD = Column(String(10), ForeignKey('ICD10.MaICD'))   # chẩn đoán xác định theo ICD-10
    HuongXuTri = Column(String(500))
    LoiDan = Column(String(1000))
    NgayTaiKham = Column(Date)

    tiepnhan = relationship("PhieuTiepNhan")


class Thuoc(Base):
    __tablename__ = 'Thuoc'
    MaThuoc = Column(String(10), primary_key=True)
    TenThuoc = Column(String(100), nullable=False)
    DonViTinh = Column(String(30), nullable=False)
    GiaThuoc = Column(Numeric(18, 2), nullable=False)
    CachDung = Column(String(255))
    TrangThai = Column(Boolean, nullable=False, server_default=text('true'))


class DonThuoc(Base):
    __tablename__ = 'DonThuoc'
    MaDonThuoc = Column(String(10), primary_key=True)
    MaPhieuKham = Column(String(10), ForeignKey('PhieuKham.MaPhieuKham'), nullable=False, unique=True)
    NgayKe = Column(DateTime, nullable=False)
    GhiChu = Column(String(255))


class ChiTietDonThuoc(Base):
    __tablename__ = 'ChiTietDonThuoc'
    MaCTDT = Column(String(10), primary_key=True)
    MaDonThuoc = Column(String(10), ForeignKey('DonThuoc.MaDonThuoc'), nullable=False)
    MaThuoc = Column(String(10), ForeignKey('Thuoc.MaThuoc'), nullable=False)
    SoLuong = Column(Integer, nullable=False)
    LieuDung = Column(String(255))
    SoNgayDung = Column(Integer, nullable=False)

    thuoc = relationship("Thuoc")


class YeuCauHoTro(Base):
    __tablename__ = 'YeuCauHoTro'
    MaYeuCau = Column(String(10), primary_key=True)
    MaBenhNhan = Column(String(10), ForeignKey('BenhNhan.MaBenhNhan'), nullable=False)
    NoiDung = Column(String(500), nullable=False)
    NgayGui = Column(DateTime, nullable=False)
    TrangThai = Column(String(20), nullable=False, server_default='ChoXuLy')  # ChoXuLy|DangXuLy|DaPhanHoi|DaDong
    BenhNhanXemLuc = Column(DateTime)   # lần cuối bệnh nhân mở hội thoại (null = chưa)
    NhanVienXemLuc = Column(DateTime)   # lần cuối nhân viên mở hội thoại


class PhanHoiHoTro(Base):
    __tablename__ = 'PhanHoiHoTro'
    MaPhanHoi = Column(String(10), primary_key=True)
    MaYeuCau = Column(String(10), ForeignKey('YeuCauHoTro.MaYeuCau'), nullable=False)
    MaNhanVien = Column(String(10), ForeignKey('NhanVien.MaNhanVien'))   # null khi người gửi là bệnh nhân
    NguoiGui = Column(String(10), nullable=False, server_default='NhanVien')   # NhanVien|BenhNhan
    NoiDung = Column(String(500), nullable=False)
    NgayPhanHoi = Column(DateTime, nullable=False)


class HoaDon(Base):
    """v2: không còn MaBenhNhan (suy ra qua DatLichKham); có LoaiHoaDon (Khám | Thuốc), NgayThanhToan.
    TongTien do trigger CSDL tính từ ChiTietHoaDon, KHÔNG gán từ mã ứng dụng."""
    __tablename__ = 'HoaDon'
    MaHoaDon = Column(String(10), primary_key=True)
    MaDatLich = Column(String(10), ForeignKey('DatLichKham.MaDatLich'), nullable=False)
    LoaiHoaDon = Column(String(10), nullable=False)
    TongTien = Column(Numeric(18, 2), nullable=False, server_default=text('0'))
    NgayLap = Column(DateTime, nullable=False)
    NgayThanhToan = Column(DateTime)
    TrangThai = Column(String(20), nullable=False, server_default='Chưa thanh toán')  # Chưa thanh toán | Đã thanh toán
    PhuongThucThanhToan = Column(String(20))  # VNPay | TienMat
    MaNhanVienThu = Column(String(10), ForeignKey('NhanVien.MaNhanVien'))  # nhân viên ghi nhận thu tiền mặt (null: VNPay hoặc hóa đơn cũ)

    datlich = relationship("DatLichKham")


class ChiTietHoaDon(Base):
    """Một dòng là phí khám (MaBangGia), một thuốc (MaCTDT) hoặc một dịch vụ cận lâm sàng (MaCTCD), đúng một trong ba. DonGia chụp tại thời điểm lập."""
    __tablename__ = 'ChiTietHoaDon'
    MaCTHD = Column(String(10), primary_key=True)
    MaHoaDon = Column(String(10), ForeignKey('HoaDon.MaHoaDon'), nullable=False)
    MaBangGia = Column(String(10), ForeignKey('BangGiaKham.MaBangGia'))
    MaCTDT = Column(String(10), ForeignKey('ChiTietDonThuoc.MaCTDT'), unique=True)
    MaCTCD = Column(String(10), ForeignKey('ChiTietChiDinhCLS.MaCTCD'), unique=True)   # dòng cận lâm sàng
    SoLuong = Column(Integer, nullable=False, server_default=text('1'))
    DonGia = Column(Numeric(18, 2), nullable=False)


class BaiViet(Base):
    """Bài viết/tin tức do quản trị viên đăng. ThuTuNoiBat 1 hoặc 2 = bài nổi bật ở trang chủ (tối đa 2 bài)."""
    __tablename__ = 'BaiViet'
    MaBaiViet = Column(String(10), primary_key=True)
    Slug = Column(String(200), unique=True, nullable=False)
    TieuDe = Column(String(200), nullable=False)
    TomTat = Column(String(500))
    NoiDung = Column(Text, nullable=False)
    AnhDaiDien = Column(String(500))
    TrangThai = Column(String(20), nullable=False, server_default='Nháp')
    ThuTuNoiBat = Column(SmallInteger)
    NgayDang = Column(DateTime)
    NgayTao = Column(DateTime, nullable=False, server_default=text('now()'))
    NgayCapNhat = Column(DateTime, nullable=False, server_default=text('now()'))
    MaTaiKhoan = Column(String(10), ForeignKey('TaiKhoan.MaTaiKhoan'), nullable=False)

    taikhoan = relationship("TaiKhoan")

    __table_args__ = (
        CheckConstraint("\"TrangThai\" IN ('Nháp','Đã đăng','Ẩn')", name='ck_bv_trangthai'),
        CheckConstraint('"ThuTuNoiBat" IS NULL OR "ThuTuNoiBat" IN (1,2)', name='ck_bv_thutu'),
        CheckConstraint("\"ThuTuNoiBat\" IS NULL OR \"TrangThai\" = 'Đã đăng'", name='ck_bv_noibat_da_dang'),
        CheckConstraint("\"TrangThai\" <> 'Đã đăng' OR \"NgayDang\" IS NOT NULL", name='ck_bv_ngaydang'),
        Index('uq_bv_thutu_noibat', 'ThuTuNoiBat', unique=True, postgresql_where=text('"ThuTuNoiBat" IS NOT NULL')),
        Index('ix_bv_trangthai_ngaydang', 'TrangThai', 'NgayDang'),
    )


class AnhBacSi(Base):
    """Ảnh đại diện bác sĩ (JPG/PNG/WEBP, tối đa 400.000 byte), lưu trong CSDL. Xem sql/12_anh_bac_si.sql."""
    __tablename__ = 'AnhBacSi'
    MaBacSi = Column(String(10), ForeignKey('BacSi.MaBacSi', ondelete='CASCADE'), primary_key=True)
    KieuMime = Column(String(20), nullable=False)
    DuLieu = Column(LargeBinary, nullable=False)
    NgayCapNhat = Column(DateTime, nullable=False, server_default=text('now()'))


class AnhNhanVien(Base):
    """Ảnh đại diện nhân viên (không công khai). Xem sql/13_anh_nhan_vien_benh_nhan.sql."""
    __tablename__ = 'AnhNhanVien'
    MaNhanVien = Column(String(10), ForeignKey('NhanVien.MaNhanVien', ondelete='CASCADE'), primary_key=True)
    KieuMime = Column(String(20), nullable=False)
    DuLieu = Column(LargeBinary, nullable=False)
    NgayCapNhat = Column(DateTime, nullable=False, server_default=text('now()'))


class AnhBenhNhan(Base):
    """Ảnh đại diện bệnh nhân (dữ liệu cá nhân, không công khai)."""
    __tablename__ = 'AnhBenhNhan'
    MaBenhNhan = Column(String(10), ForeignKey('BenhNhan.MaBenhNhan', ondelete='CASCADE'), primary_key=True)
    KieuMime = Column(String(20), nullable=False)
    DuLieu = Column(LargeBinary, nullable=False)
    NgayCapNhat = Column(DateTime, nullable=False, server_default=text('now()'))


class AnhTrangWeb(Base):
    """Ảnh trang chủ do quản trị chọn (banner, ảnh phần giới thiệu); công khai."""
    __tablename__ = 'AnhTrangWeb'
    Khoa = Column(String(30), primary_key=True)
    KieuMime = Column(String(20), nullable=False)
    DuLieu = Column(LargeBinary, nullable=False)
    NgayCapNhat = Column(DateTime, nullable=False, server_default=text('now()'))


class CauHinhTrangWeb(Base):
    """Chữ trang chủ do quản trị chỉnh (tiêu đề, phụ đề banner). Không có dòng = dùng chữ mặc định."""
    __tablename__ = 'CauHinhTrangWeb'
    Khoa = Column(String(30), primary_key=True)
    GiaTri = Column(String(300), nullable=False)
    NgayCapNhat = Column(DateTime, nullable=False, server_default=text('now()'))


class PhieuKhamMoRong(Base):
    """Phần hỏi bệnh, sinh hiệu, khám chuyên khoa của phiếu khám (khóa-giá trị theo mẫu khám)."""
    __tablename__ = 'PhieuKhamMoRong'
    MaPhieuKham = Column(String(10), ForeignKey('PhieuKham.MaPhieuKham', ondelete='CASCADE'), primary_key=True)
    MauKham = Column(String(10), nullable=False)
    DuLieu = Column(JSONB, nullable=False)
    NgayLap = Column(DateTime, nullable=False, server_default=text('now()'))


# ====================================================================== Phiếu khám chi tiết và cận lâm sàng (sql/21)
class ICD10(Base):
    __tablename__ = 'ICD10'
    MaICD = Column(String(10), primary_key=True)
    TenBenh = Column(String(200), nullable=False)
    Nhom = Column(String(60))


class KhamLamSang(Base):
    """Khám lâm sàng gắn với PHIẾU TIẾP NHẬN (phiếu khám chỉ được tạo lúc hoàn tất), bác sĩ lưu dần và tiếp tục sau khi chờ kết quả."""
    __tablename__ = 'KhamLamSang'
    MaPhieuTiepNhan = Column(String(10), ForeignKey('PhieuTiepNhan.MaPhieuTiepNhan'), primary_key=True)
    BenhSu = Column(String(2000))
    TienSuBanThan = Column(String(1000))
    TienSuGiaDinh = Column(String(1000))
    Mach = Column(SmallInteger)
    HuyetApTamThu = Column(SmallInteger)
    HuyetApTamTruong = Column(SmallInteger)
    NhietDo = Column(Numeric(3, 1))
    NhipTho = Column(SmallInteger)
    SpO2 = Column(SmallInteger)
    CanNang = Column(Numeric(5, 1))
    ChieuCao = Column(Numeric(5, 1))
    KhamToanThan = Column(String(1500))
    KhamBoPhan = Column(String(2000))
    ChanDoanSoBo = Column(String(500))
    MaTaiKhoanCapNhat = Column(String(10), ForeignKey('TaiKhoan.MaTaiKhoan'))
    NgayCapNhat = Column(DateTime, nullable=False, server_default=text('now()'))


class DichVuCanLamSang(Base):
    __tablename__ = 'DichVuCanLamSang'
    MaDichVuCLS = Column(String(10), primary_key=True)
    TenDichVu = Column(String(150), nullable=False, unique=True)
    Nhom = Column(String(10), nullable=False)          # XetNghiem | HinhAnh | ThamDo
    DonGia = Column(Numeric(18, 2), nullable=False)
    MoTa = Column(String(300))
    TrangThai = Column(Boolean, nullable=False, server_default=text('true'))


class PhieuChiDinhCLS(Base):
    """Một đợt chỉ định cận lâm sàng của một ca; mỗi đợt có một hóa đơn loại 'CLS'."""
    __tablename__ = 'PhieuChiDinhCLS'
    MaChiDinh = Column(String(10), primary_key=True)
    MaPhieuTiepNhan = Column(String(10), ForeignKey('PhieuTiepNhan.MaPhieuTiepNhan'), nullable=False)
    MaBacSi = Column(String(10), ForeignKey('BacSi.MaBacSi'), nullable=False)
    NgayChiDinh = Column(DateTime, nullable=False, server_default=text('now()'))
    GhiChuLamSang = Column(String(500))
    MaHoaDon = Column(String(10), ForeignKey('HoaDon.MaHoaDon'), unique=True)


class ChiTietChiDinhCLS(Base):
    __tablename__ = 'ChiTietChiDinhCLS'
    MaCTCD = Column(String(10), primary_key=True)
    MaChiDinh = Column(String(10), ForeignKey('PhieuChiDinhCLS.MaChiDinh'), nullable=False)
    MaDichVuCLS = Column(String(10), ForeignKey('DichVuCanLamSang.MaDichVuCLS'), nullable=False)
    DonGia = Column(Numeric(18, 2), nullable=False)
    TrangThai = Column(String(12), nullable=False, server_default='ChoThucHien')   # ChoThucHien | CoKetQua | DaHuy
    KetQua = Column(String(2000))
    BatThuong = Column(Boolean)
    MaTaiKhoanNhap = Column(String(10), ForeignKey('TaiKhoan.MaTaiKhoan'))
    NgayCoKetQua = Column(DateTime)
    LyDoHuy = Column(String(200))
    NgayHuy = Column(DateTime)
    HoanTienLuc = Column(DateTime)
    MaNhanVienHoan = Column(String(10), ForeignKey('NhanVien.MaNhanVien'))
