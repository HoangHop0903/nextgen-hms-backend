"""Schema Pydantic khớp ERD v2. Các kiểu SDT/CCCD phản ánh ràng buộc CHECK ở CSDL để trả 422 thay vì lỗi 500."""
from datetime import date, time, datetime
from decimal import Decimal
from typing import Annotated, Optional

from pydantic import BaseModel, ConfigDict, StringConstraints

SDT = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[0-9]{10,11}$")]
CCCD = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[0-9]{12}$")]
GIOI_TINH = ("Nam", "Nữ", "Khác")
VAI_TRO = ("ADMIN", "BENHNHAN", "BACSI", "NHANVIEN", "CUUHO")


class _Doc(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- Xác thực ---
class LoginRequest(BaseModel):
    username: str
    password: str
    remember: bool = False  # "Ghi nhớ đăng nhập": chỉ có tác dụng với vai trò BENHNHAN, CUUHO


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    role: str
    ma_tai_khoan: str


# --- Phản hồi (không bao giờ có MatKhau) ---
class TaiKhoanResponse(_Doc):
    MaTaiKhoan: str
    TenDangNhap: str
    Email: Optional[str] = None
    VaiTro: str
    TrangThai: bool


class BenhNhanResponse(_Doc):
    MaBenhNhan: str
    MaTaiKhoan: Optional[str] = None
    HoTen: str
    NgaySinh: date
    GioiTinh: str
    CCCD: Optional[str] = None
    SDT: str
    DiaChi: Optional[str] = None
    SoBHYT: Optional[str] = None
    TienSuDiUng: Optional[str] = None
    AnhDaiDien: Optional[str] = None
    TrangThai: bool


class NguoiNhaResponse(_Doc):
    MaNguoiNha: str
    HoTen: str
    SDT: str
    CCCD: Optional[str] = None
    DiaChi: Optional[str] = None


class BenhNhanNguoiNhaResponse(_Doc):
    MaBenhNhan: str
    MaNguoiNha: str
    QuanHe: str


class HoSoBenhAnResponse(_Doc):
    MaHoSo: str
    MaBenhNhan: str
    NgayLap: date
    TienSuBenh: Optional[str] = None
    GhiChu: Optional[str] = None


class ChuyenKhoaResponse(_Doc):
    MaChuyenKhoa: str
    TenChuyenKhoa: str
    MoTa: Optional[str] = None
    TrangThai: bool


class BacSiResponse(_Doc):
    MaBacSi: str
    MaTaiKhoan: str
    MaChuyenKhoa: str
    HoTen: str
    HocVi: Optional[str] = None
    SDT: Optional[str] = None
    Email: Optional[str] = None
    AnhDaiDien: Optional[str] = None
    TrangThai: bool


class NhanVienResponse(_Doc):
    MaNhanVien: str
    MaTaiKhoan: str
    HoTen: str
    NgaySinh: Optional[date] = None
    GioiTinh: Optional[str] = None
    SDT: Optional[str] = None
    DiaChi: Optional[str] = None
    ChucVu: Optional[str] = None
    AnhDaiDien: Optional[str] = None
    TrangThai: bool


class PhongKhamResponse(_Doc):
    MaPhong: str
    MaChuyenKhoa: str
    TenPhong: str
    Tang: Optional[int] = None
    Khu: Optional[str] = None
    TrangThai: bool


class CaKhamResponse(_Doc):
    MaCaKham: str
    TenCa: str
    GioBatDau: time
    GioKetThuc: time
    TrangThai: bool


class LichPhongKhamResponse(_Doc):
    MaLichPhong: str
    MaPhong: str
    MaCaKham: str
    NgayKham: date
    SoLuongToiDa: int
    TrangThai: str


class LichLamViecResponse(_Doc):
    MaLichLamViec: str
    MaBacSi: str
    MaLichPhong: str
    TrangThai: str


class BangGiaKhamResponse(_Doc):
    MaBangGia: str
    MaChuyenKhoa: str
    TenDichVu: str
    GiaKham: Decimal
    TrangThai: bool


class DatLichKhamResponse(_Doc):
    MaDatLich: str
    MaBenhNhan: str
    MaLichLamViec: str
    MaBangGia: str
    NgayDat: datetime
    KhungGio: time
    LyDoKham: Optional[str] = None
    TrangThai: str
    LoaiDat: str


class PhieuKhamResponse(_Doc):
    MaPhieuKham: str
    MaPhieuTiepNhan: str
    NgayKham: datetime
    TrieuChung: Optional[str] = None
    ChanDoan: Optional[str] = None
    KetLuan: Optional[str] = None
    GhiChu: Optional[str] = None


class ThuocResponse(_Doc):
    MaThuoc: str
    TenThuoc: str
    DonViTinh: str
    GiaThuoc: Decimal
    CachDung: Optional[str] = None
    TrangThai: bool


class DonThuocResponse(_Doc):
    MaDonThuoc: str
    MaPhieuKham: str
    NgayKe: datetime
    GhiChu: Optional[str] = None


class HoaDonResponse(_Doc):
    MaHoaDon: str
    MaDatLich: str
    LoaiHoaDon: str
    TongTien: Decimal
    NgayLap: datetime
    NgayThanhToan: Optional[datetime] = None
    TrangThai: str
    PhuongThucThanhToan: Optional[str] = None


class ChiTietHoaDonResponse(_Doc):
    MaCTHD: str
    MaHoaDon: str
    MaBangGia: Optional[str] = None
    MaCTDT: Optional[str] = None
    SoLuong: int
    DonGia: Decimal
