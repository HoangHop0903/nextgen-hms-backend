"""Cổng bệnh nhân: dịch vụ, bác sĩ, đặt lịch, hóa đơn, thanh toán VNPay, hồ sơ, người nhà, hỗ trợ."""
import datetime
import logging
import os
import secrets
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.security import OAuth2PasswordBearer
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import desc, func, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import ho_tro, sepay as cong_sepay
from app.core.database import get_db
from app.core.gioi_han import GioiHan, lay_ip
from app.core.ho_so import chi_tiet_benh_nhan, dien_bien_sinh_hieu, lich_su_kham
from app.core.security import get_password_hash
from app.core.thu_dien_tu import gui_phieu
from app.core.tien_ich import bay_gio_vn, tao_ma
from app.core.xac_thuc import tai_khoan_tu_token
from app.models.models import (BacSi, BangGiaKham, BenhNhan, BenhNhanNguoiNha, CaKham, ChiTietChiDinhCLS, ChiTietHoaDon, ChuyenKhoa, DatLichKham, DichVuCanLamSang,
                               HoaDon, HoSoBenhAn, LichLamViec, LichPhongKham, LichSuDatLich, NguoiNha, PhanHoiHoTro, PhieuChiDinhCLS, PhieuTiepNhan,
                               PhongKham, TaiKhoan, Thuoc, ChiTietDonThuoc, YeuCauHoTro)
from app.models.tri_lieu import BuoiTap
from app.schemas.schemas import CCCD as KieuCCCD, GIOI_TINH, SDT as KieuSDT
from app.utils.vnpay import vnpay

router = APIRouter()
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login")
GIOI_HAN_DAT_LICH_KHACH = GioiHan(toi_da=10, cua_so_giay=15 * 60)

CHO_XAC_NHAN, DA_XAC_NHAN, DA_HUY = "Chờ xác nhận", "Đã xác nhận", "Đã hủy"
CHUA_TT, DA_TT = "Chưa thanh toán", "Đã thanh toán"
NOI_DUNG_THU_TRUNG = "CẦN HOÀN TIỀN: VNPay thu trùng sau khi đã thu tiền mặt"  # + " (<mã hóa đơn>)"; staff_portal dùng để lọc /refunds-needed


def get_current_patient(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)) -> BenhNhan:
    tk = tai_khoan_tu_token(token, db)
    if (tk.VaiTro or '').upper() != 'BENHNHAN':
        raise HTTPException(status_code=403, detail='Chỉ tài khoản bệnh nhân mới dùng được chức năng này')
    bn = db.query(BenhNhan).filter(BenhNhan.MaTaiKhoan == tk.MaTaiKhoan).first()
    if not bn:
        raise HTTPException(status_code=404, detail="Không tìm thấy hồ sơ bệnh nhân cho tài khoản này")
    if not bn.TrangThai:
        raise HTTPException(status_code=403, detail="Hồ sơ bệnh nhân đã bị khóa")
    return bn


def _thong_tin_benh_nhan(bn: BenhNhan) -> dict:
    return {"MaBenhNhan": bn.MaBenhNhan, "HoTen": bn.HoTen, "NgaySinh": bn.NgaySinh, "GioiTinh": bn.GioiTinh, "SDT": bn.SDT,
            "AnhDaiDien": bn.AnhDaiDien, "CCCD": bn.CCCD, "SoBHYT": bn.SoBHYT, "TienSuDiUng": bn.TienSuDiUng, "DiaChi": bn.DiaChi}


@router.get("/me")
def get_my_info(patient: BenhNhan = Depends(get_current_patient)):
    return _thong_tin_benh_nhan(patient)


class HoSoYTeReq(BaseModel):
    """Chỉ các trường gửi lên mới được đổi. Chuỗi rỗng ở CCCD/SoBHYT/TienSuDiUng/DiaChi nghĩa là xóa giá trị."""
    CCCD: Optional[str] = None
    SoBHYT: Optional[str] = Field(default=None, max_length=15)
    TienSuDiUng: Optional[str] = Field(default=None, max_length=255)
    DiaChi: Optional[str] = Field(default=None, max_length=255)
    NgaySinh: Optional[datetime.date] = None
    GioiTinh: Optional[str] = None

    @field_validator("CCCD")
    @classmethod
    def cccd_hop_le(cls, v):
        v = (v or "").strip()
        if v and not (len(v) == 12 and v.isascii() and v.isdigit()):
            raise ValueError("CCCD phải gồm đúng 12 chữ số")
        return v

    @field_validator("SoBHYT")
    @classmethod
    def bhyt_hop_le(cls, v):
        v = (v or "").strip()
        if len(v) > 15 or (v and not (v.isascii() and v.isalnum())):
            raise ValueError("Số BHYT chỉ gồm chữ và số, tối đa 15 ký tự")
        return v

    @field_validator("GioiTinh")
    @classmethod
    def gioi_tinh(cls, v):
        if v is not None and v not in GIOI_TINH:
            raise ValueError("Giới tính phải là Nam, Nữ hoặc Khác")
        return v

    @field_validator("NgaySinh")
    @classmethod
    def ngay_sinh(cls, v):
        if v is not None and (v > bay_gio_vn().date() or v < datetime.date(1900, 1, 1)):
            raise ValueError("Ngày sinh không được ở tương lai hoặc trước năm 1900")
        return v


def cap_nhat_ho_so(db: Session, bn: BenhNhan, req) -> None:
    """Áp các trường đã gửi lên hồ sơ bệnh nhân, kiểm trùng CCCD/BHYT (409) rồi commit. Dùng chung cho bệnh nhân tự sửa và nhân viên sửa
    (nhân viên có thêm trường SDT ở lớp con của HoSoYTeReq)."""
    co = req.model_fields_set
    if "NgaySinh" in co and req.NgaySinh is None or "GioiTinh" in co and req.GioiTinh is None:
        raise HTTPException(status_code=422, detail="Ngày sinh và giới tính không được để trống")
    if "CCCD" in co and req.CCCD:
        if db.query(BenhNhan.MaBenhNhan).filter(BenhNhan.CCCD == req.CCCD, BenhNhan.MaBenhNhan != bn.MaBenhNhan).first():
            raise HTTPException(status_code=409, detail="Số CCCD này đã được đăng ký cho một hồ sơ khác")
    if "SoBHYT" in co and req.SoBHYT:
        if db.query(BenhNhan.MaBenhNhan).filter(BenhNhan.SoBHYT == req.SoBHYT, BenhNhan.MaBenhNhan != bn.MaBenhNhan).first():
            raise HTTPException(status_code=409, detail="Số BHYT này đã được đăng ký cho một hồ sơ khác")
    if "CCCD" in co:
        bn.CCCD = req.CCCD or None
    if "SoBHYT" in co:
        bn.SoBHYT = req.SoBHYT or None
    if "TienSuDiUng" in co:
        bn.TienSuDiUng = (req.TienSuDiUng or "").strip() or None
    if "DiaChi" in co:
        bn.DiaChi = (req.DiaChi or "").strip() or None
    if "NgaySinh" in co:
        bn.NgaySinh = req.NgaySinh
    if "GioiTinh" in co:
        bn.GioiTinh = req.GioiTinh
    if "SDT" in co and getattr(req, "SDT", None):
        bn.SDT = req.SDT
    try:
        db.commit()  # hai yêu cầu đồng thời cùng số CCCD/BHYT: ràng buộc UNIQUE của CSDL là chốt cuối
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="CCCD hoặc số BHYT này vừa được đăng ký cho một hồ sơ khác")
    db.refresh(bn)


@router.put("/profile")
def update_medical_profile(req: HoSoYTeReq, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    cap_nhat_ho_so(db, patient, req)
    return {"message": "Cập nhật hồ sơ y tế thành công", **_thong_tin_benh_nhan(patient)}


# ------------------------------------------------------------------ Danh mục công khai
@router.get("/services")
def get_services(db: Session = Depends(get_db)):
    rows = (db.query(BangGiaKham, ChuyenKhoa.TenChuyenKhoa).join(ChuyenKhoa, ChuyenKhoa.MaChuyenKhoa == BangGiaKham.MaChuyenKhoa)
            .filter(BangGiaKham.TrangThai.is_(True), ChuyenKhoa.TrangThai.is_(True)).order_by(BangGiaKham.MaBangGia).all())
    return [{"MaBangGia": p.MaBangGia, "TenDichVu": p.TenDichVu, "GiaKham": p.GiaKham, "TenChuyenKhoa": ten} for p, ten in rows]


@router.get("/doctors")
def get_doctors(db: Session = Depends(get_db)):
    rows = (db.query(BacSi, ChuyenKhoa.TenChuyenKhoa).join(ChuyenKhoa, BacSi.MaChuyenKhoa == ChuyenKhoa.MaChuyenKhoa)
            .filter(BacSi.TrangThai.is_(True), ChuyenKhoa.TrangThai.is_(True)).order_by(BacSi.HoTen).all())
    return [{"MaBacSi": bs.MaBacSi, "HoTen": bs.HoTen, "HocVi": bs.HocVi, "TenChuyenKhoa": ten, "AnhDaiDien": bs.AnhDaiDien} for bs, ten in rows]


def _tao_khung_gio(bat_dau: datetime.time, ket_thuc: datetime.time, phut: int = 30) -> list:
    """Các khung giờ đầu mỗi 30 phút, khung cuối phải kết thúc trước hoặc đúng giờ kết thúc ca."""
    ds = []
    hom_nay = datetime.date.today()
    cur, end, delta = datetime.datetime.combine(hom_nay, bat_dau), datetime.datetime.combine(hom_nay, ket_thuc), datetime.timedelta(minutes=phut)
    while cur + delta <= end:
        ds.append(cur.time().replace(second=0, microsecond=0))
        cur += delta
    return ds


def _hhmm(t: datetime.time) -> str:
    return t.strftime("%H:%M")


@router.get("/doctors/{ma_bac_si}/schedule")
def get_doctor_schedule(ma_bac_si: str, db: Session = Depends(get_db)):
    bay_gio = bay_gio_vn()
    rows = (db.query(LichLamViec, LichPhongKham, CaKham)
            .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
            .join(CaKham, CaKham.MaCaKham == LichPhongKham.MaCaKham)
            .filter(LichLamViec.MaBacSi == ma_bac_si.strip(), LichLamViec.TrangThai == "HoatDong", LichPhongKham.TrangThai == "HoatDong",
                    CaKham.TrangThai.is_(True), LichPhongKham.NgayKham >= bay_gio.date())
            .order_by(LichPhongKham.NgayKham, CaKham.GioBatDau).all())
    if not rows:
        return []
    ma_llv = [l.MaLichLamViec for l, _, _ in rows]
    ma_lp = [p.MaLichPhong for _, p, _ in rows]
    da_dat = {}
    for ma, gio in db.query(DatLichKham.MaLichLamViec, DatLichKham.KhungGio).filter(DatLichKham.MaLichLamViec.in_(ma_llv), DatLichKham.TrangThai != DA_HUY):
        da_dat.setdefault(ma, set()).add(_hhmm(gio))
    dem = dict(db.query(LichLamViec.MaLichPhong, func.count(DatLichKham.MaDatLich)).join(DatLichKham, DatLichKham.MaLichLamViec == LichLamViec.MaLichLamViec)
               .filter(LichLamViec.MaLichPhong.in_(ma_lp), DatLichKham.TrangThai != DA_HUY).group_by(LichLamViec.MaLichPhong).all())
    ket_qua = []
    for llv, lp, ca in rows:
        con_lai = max(0, lp.SoLuongToiDa - dem.get(lp.MaLichPhong, 0))
        slots = []
        for gio in _tao_khung_gio(ca.GioBatDau, ca.GioKetThuc):
            if lp.NgayKham == bay_gio.date() and gio <= bay_gio.time():
                continue
            slots.append({"time": _hhmm(gio), "booked": con_lai == 0 or _hhmm(gio) in da_dat.get(llv.MaLichLamViec, ())})
        if slots:
            ket_qua.append({"MaLichLamViec": llv.MaLichLamViec, "NgayKham": lp.NgayKham, "TenCa": ca.TenCa,
                            "GioBatDau": str(ca.GioBatDau), "GioKetThuc": str(ca.GioKetThuc), "ConLai": con_lai, "slots": slots})
    return ket_qua


# ------------------------------------------------------------------ Đặt lịch (dùng chung cho /book và /guest-booking)
def _ghi_lich_su(db: Session, ma_dat_lich: str, noi_dung: str, trang_thai: str):
    db.add(LichSuDatLich(MaLichSu=tao_ma("LS"), MaDatLich=ma_dat_lich, ThoiGianThayDoi=bay_gio_vn(), NoiDung=noi_dung[:255], TrangThai=trang_thai))


def _khoa_lich_phong(db: Session, ma_lich_phong: str):
    """Khóa tư vấn theo lịch phòng (cùng khóa với trigger RB-38) để hai người không cùng chiếm một khung giờ hay lượt cuối."""
    if db.bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": ma_lich_phong})


def _tao_lich_va_hoa_don(db: Session, ma_benh_nhan: str, ma_lich_lam_viec: str, khung_gio: str, ly_do: str,
                         ma_bang_gia: Optional[str] = None, loai_dat: str = "Online", trang_thai: str = CHO_XAC_NHAN,
                         noi_dung_ls: str = "Bệnh nhân đặt lịch trực tuyến") -> tuple:
    """Tạo DatLichKham (mặc định Online, Chờ xác nhận; nhân viên đặt tại quầy truyền TaiQuay, Đã xác nhận) + HoaDon 'Khám' + ChiTietHoaDon cùng một giao dịch. Số tiền lấy từ BangGiaKham
    trong CSDL, tuyệt đối không nhận từ client. Chưa commit; trả (đặt lịch, hóa đơn)."""
    try:
        gio = datetime.datetime.strptime(khung_gio.strip(), "%H:%M").time()
    except ValueError:
        raise HTTPException(status_code=422, detail="Khung giờ phải có dạng HH:MM")
    llv = db.query(LichLamViec).filter(LichLamViec.MaLichLamViec == ma_lich_lam_viec).first()
    if not llv:
        raise HTTPException(status_code=404, detail="Không tìm thấy lịch làm việc")
    lp = db.query(LichPhongKham).filter(LichPhongKham.MaLichPhong == llv.MaLichPhong).first()
    _khoa_lich_phong(db, lp.MaLichPhong)
    db.refresh(llv)
    db.refresh(lp)
    ca = db.query(CaKham).filter(CaKham.MaCaKham == lp.MaCaKham).first()
    bs = db.query(BacSi).filter(BacSi.MaBacSi == llv.MaBacSi).first()
    bay_gio = bay_gio_vn()
    if llv.TrangThai != "HoatDong" or lp.TrangThai != "HoatDong" or not ca.TrangThai or not bs.TrangThai:
        raise HTTPException(status_code=409, detail="Lịch làm việc này không còn hoạt động")
    if lp.NgayKham < bay_gio.date() or (lp.NgayKham == bay_gio.date() and gio <= bay_gio.time()):
        raise HTTPException(status_code=409, detail="Khung giờ này đã qua")
    if gio not in _tao_khung_gio(ca.GioBatDau, ca.GioKetThuc):
        raise HTTPException(status_code=422, detail="Khung giờ không nằm trong ca khám")

    if db.query(DatLichKham.MaDatLich).filter(DatLichKham.MaLichLamViec == llv.MaLichLamViec, DatLichKham.KhungGio == gio, DatLichKham.TrangThai != DA_HUY).first():
        raise HTTPException(status_code=409, detail="Khung giờ này đã có người đặt. Vui lòng chọn khung giờ khác.")
    da_dat = (db.query(func.count(DatLichKham.MaDatLich)).join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
              .filter(LichLamViec.MaLichPhong == lp.MaLichPhong, DatLichKham.TrangThai != DA_HUY).scalar())
    if da_dat >= lp.SoLuongToiDa:
        raise HTTPException(status_code=409, detail="Ca khám này đã đủ số lượt đặt")

    q = db.query(BangGiaKham).filter(BangGiaKham.MaChuyenKhoa == bs.MaChuyenKhoa, BangGiaKham.TrangThai.is_(True))
    bang_gia = (q.filter(BangGiaKham.MaBangGia == ma_bang_gia).first() if ma_bang_gia else q.order_by(BangGiaKham.MaBangGia).first())
    if not bang_gia:
        raise HTTPException(status_code=400, detail="Chuyên khoa của bác sĩ này chưa có bảng giá khám" if not ma_bang_gia else "Dịch vụ khám không hợp lệ cho chuyên khoa này")

    dat_lich = DatLichKham(MaDatLich=tao_ma("DL"), MaBenhNhan=ma_benh_nhan, MaLichLamViec=llv.MaLichLamViec, MaBangGia=bang_gia.MaBangGia,
                           NgayDat=bay_gio, KhungGio=gio, LyDoKham=(ly_do or "").strip()[:255] or None, TrangThai=trang_thai, LoaiDat=loai_dat)
    db.add(dat_lich)
    db.flush()
    _ghi_lich_su(db, dat_lich.MaDatLich, noi_dung_ls, trang_thai)
    hd = HoaDon(MaHoaDon=tao_ma("HD"), MaDatLich=dat_lich.MaDatLich, LoaiHoaDon="Khám", TongTien=Decimal(0), NgayLap=bay_gio, TrangThai=CHUA_TT)
    db.add(hd)
    db.flush()
    # DonGia chụp từ giá hiện hành; trigger CSDL tự tính HoaDon.TongTien (RB-37) và kiểm đơn giá khớp bảng giá (RB-39)
    db.add(ChiTietHoaDon(MaCTHD=tao_ma("CT"), MaHoaDon=hd.MaHoaDon, MaBangGia=bang_gia.MaBangGia, SoLuong=1, DonGia=bang_gia.GiaKham))
    db.flush()
    return dat_lich, hd


class BookRequest(BaseModel):
    MaLichLamViec: str
    KhungGio: str  # "09:00"
    LyDoKham: str = Field(default="", max_length=255)
    MaBangGia: Optional[str] = None  # tùy chọn; phải thuộc chuyên khoa của bác sĩ, giá luôn lấy từ CSDL


@router.post("/book")
def book_appointment(req: BookRequest, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    dat_lich, hd = _tao_lich_va_hoa_don(db, patient.MaBenhNhan, req.MaLichLamViec, req.KhungGio, req.LyDoKham, req.MaBangGia)
    db.commit()
    db.refresh(hd)
    gui_phieu(db, dat_lich.MaDatLich, "dat")  # email phiếu điện tử; lỗi gửi không ảnh hưởng đặt lịch
    return {"message": "Đặt lịch thành công", "MaDatLich": dat_lich.MaDatLich, "KhungGio": req.KhungGio.strip(),
            "MaHoaDon": hd.MaHoaDon, "TongTien": float(hd.TongTien)}


class GuestBookingRequest(BaseModel):
    HoTen: str = Field(min_length=1, max_length=100)
    NgaySinh: datetime.date
    GioiTinh: str
    SDT: KieuSDT
    CCCD: Optional[KieuCCCD] = None
    DiaChi: Optional[str] = Field(default=None, max_length=255)
    MaLichLamViec: str
    KhungGio: str
    LyDoKham: str = Field(default="", max_length=255)
    PhuongThucThanhToan: Optional[str] = "Tiền mặt"

    @field_validator("GioiTinh")
    @classmethod
    def gioi_tinh(cls, v):
        if v not in GIOI_TINH:
            raise ValueError("Giới tính phải là Nam, Nữ hoặc Khác")
        return v

    @field_validator("NgaySinh")
    @classmethod
    def ngay_sinh(cls, v):
        if v > bay_gio_vn().date():
            raise ValueError("Ngày sinh không được ở tương lai")
        return v

    @field_validator("CCCD", mode="before")
    @classmethod
    def cccd_rong(cls, v):
        return None if v is not None and str(v).strip() == "" else v


@router.post("/guest-booking")
def guest_booking(req: GuestBookingRequest, request: Request, db: Session = Depends(get_db)):
    ip = lay_ip(request)
    GIOI_HAN_DAT_LICH_KHACH.chan_neu_vuot(ip)
    GIOI_HAN_DAT_LICH_KHACH.ghi(ip)
    vnpay_chon = (req.PhuongThucThanhToan or "").strip() == "VNPay"
    sepay_chon = (req.PhuongThucThanhToan or "").strip() == "SePay"
    if vnpay_chon:
        _cau_hinh_vnpay()  # báo thiếu cấu hình trước khi tạo bất cứ dữ liệu nào
    if sepay_chon and not cong_sepay.mo_phong_bat():
        cong_sepay.cau_hinh()  # như trên: thiếu cấu hình SePay (và không ở chế độ mô phỏng) thì 503 trước khi tạo tài khoản/lịch

    # Dữ liệu y tế: SĐT đã có tài khoản thì KHÔNG cho khách vô danh gắn lịch vào hồ sơ đó (bất kỳ ai biết SĐT cũng đặt được).
    if db.query(TaiKhoan.MaTaiKhoan).filter(TaiKhoan.TenDangNhap == req.SDT).first() is not None:
        raise HTTPException(status_code=409, detail="Không thể đặt lịch khách với số điện thoại này, vui lòng đăng nhập hoặc dùng số khác")
    if req.CCCD and db.query(BenhNhan.MaBenhNhan).filter(BenhNhan.CCCD == req.CCCD).first():
        raise HTTPException(status_code=409, detail="CCCD đã tồn tại trong hệ thống, vui lòng đăng nhập để đặt lịch")
    mat_khau_moi = secrets.token_urlsafe(9)  # mật khẩu ngẫu nhiên, chỉ hiển thị một lần cho người đặt
    ma_tk = tao_ma("TK")
    db.add(TaiKhoan(MaTaiKhoan=ma_tk, TenDangNhap=req.SDT, MatKhau=get_password_hash(mat_khau_moi), VaiTro="BENHNHAN", TrangThai=True))
    db.flush()
    bn = BenhNhan(MaBenhNhan=tao_ma("BN"), MaTaiKhoan=ma_tk, HoTen=req.HoTen.strip(), NgaySinh=req.NgaySinh, GioiTinh=req.GioiTinh,
                  SDT=req.SDT, CCCD=req.CCCD, DiaChi=req.DiaChi, TrangThai=True)
    db.add(bn)
    db.flush()

    dat_lich, hd = _tao_lich_va_hoa_don(db, bn.MaBenhNhan, req.MaLichLamViec, req.KhungGio, req.LyDoKham)
    sepay = None
    if sepay_chon:   # dựng thông tin chuyển khoản TRƯỚC khi commit: nếu số tiền không hợp lệ thì hủy cả đơn, không để lại tài khoản/lịch mồ côi
        db.flush()
        db.refresh(hd)
        if Decimal(hd.TongTien) > 0:
            sepay = (cong_sepay.thong_tin_qr(hd.MaHoaDon, hd.TongTien) if cong_sepay.da_cau_hinh_that() else cong_sepay.thong_tin_mo_phong(hd.MaHoaDon, hd.TongTien))
    db.commit()
    db.refresh(hd)
    payment_url = _url_thanh_toan(request, hd, guest=True) if vnpay_chon else ""
    return {"message": "Tạo đơn đặt lịch thành công", "payment_url": payment_url, "sepay": sepay, "username": req.SDT,
            "password": mat_khau_moi,
            "MaDatLich": dat_lich.MaDatLich, "MaHoaDon": hd.MaHoaDon, "TongTien": float(hd.TongTien)}


def _hoa_don_cua_benh_nhan(db: Session, ma_hoa_don: str, ma_benh_nhan: str) -> HoaDon:
    return (db.query(HoaDon).join(DatLichKham, DatLichKham.MaDatLich == HoaDon.MaDatLich)
            .filter(HoaDon.MaHoaDon == ma_hoa_don, DatLichKham.MaBenhNhan == ma_benh_nhan).first())


def _noi_dung_cong_khai(nd: Optional[str]) -> str:
    """Nội dung lịch sử do chính bệnh nhân tạo thì giữ; nội dung nội bộ (nhân viên, hoàn tiền...) đổi thành nhãn chung."""
    return nd if nd and nd.startswith("Bệnh nhân") else "Trạng thái lịch được cập nhật"


@router.get("/bookings")
def get_my_bookings(patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    rows = (db.query(DatLichKham, BacSi.HoTen, LichPhongKham.NgayKham, CaKham, PhongKham, ChuyenKhoa.TenChuyenKhoa, BangGiaKham)
            .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
            .join(BacSi, BacSi.MaBacSi == LichLamViec.MaBacSi)
            .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
            .join(CaKham, CaKham.MaCaKham == LichPhongKham.MaCaKham)
            .join(PhongKham, PhongKham.MaPhong == LichPhongKham.MaPhong)
            .join(ChuyenKhoa, ChuyenKhoa.MaChuyenKhoa == BacSi.MaChuyenKhoa)
            .join(BangGiaKham, BangGiaKham.MaBangGia == DatLichKham.MaBangGia)
            .filter(DatLichKham.MaBenhNhan == patient.MaBenhNhan).order_by(desc(DatLichKham.NgayDat)).all())
    hd, tiep_nhan, lich_su = {}, {}, {}
    da_huy = {r[0].MaDatLich for r in rows if r[0].TrangThai == DA_HUY}
    ma_dl = [r[0].MaDatLich for r in rows]
    if ma_dl:
        for h in db.query(HoaDon).filter(HoaDon.MaDatLich.in_(ma_dl), HoaDon.LoaiHoaDon == "Khám"):
            if not (h.MaDatLich in da_huy and h.TrangThai != DA_TT):  # lịch đã hủy mà hóa đơn chưa trả: ẩn với bệnh nhân
                hd[h.MaDatLich] = h
        for t in db.query(PhieuTiepNhan).filter(PhieuTiepNhan.MaDatLich.in_(ma_dl)):
            tiep_nhan[t.MaDatLich] = t
        for ls in db.query(LichSuDatLich).filter(LichSuDatLich.MaDatLich.in_(ma_dl)).order_by(LichSuDatLich.ThoiGianThayDoi, LichSuDatLich.MaLichSu):
            lich_su.setdefault(ls.MaDatLich, []).append({"ThoiGianThayDoi": ls.ThoiGianThayDoi, "NoiDung": _noi_dung_cong_khai(ls.NoiDung), "TrangThai": ls.TrangThai})
    return [{"MaDatLich": b.MaDatLich, "NgayDat": b.NgayDat.isoformat() if b.NgayDat else None, "LyDoKham": b.LyDoKham,
             "TrangThai": b.TrangThai, "TenBacSi": ten_bs, "NgayKham": ngay, "CaKham": ca.TenCa, "KhungGio": _hhmm(b.KhungGio),
             "MaHoaDonKham": hd[b.MaDatLich].MaHoaDon if b.MaDatLich in hd else None,
             "TrangThaiThanhToan": hd[b.MaDatLich].TrangThai if b.MaDatLich in hd else None,
             "TenChuyenKhoa": ten_ck, "TenPhong": ph.TenPhong, "Tang": ph.Tang, "Khu": ph.Khu,
             "TenCa": ca.TenCa, "GioBatDauCa": _hhmm(ca.GioBatDau), "GioKetThucCa": _hhmm(ca.GioKetThuc),
             "GiaKham": float(bg.GiaKham or 0), "TenDichVu": bg.TenDichVu,
             "SoThuTu": tiep_nhan[b.MaDatLich].SoThuTu if b.MaDatLich in tiep_nhan else None,
             "TrangThaiTiepNhan": tiep_nhan[b.MaDatLich].TrangThai if b.MaDatLich in tiep_nhan else None,
             "LichSu": lich_su.get(b.MaDatLich, [])}
            for b, ten_bs, ngay, ca, ph, ten_ck, bg in rows]


def _cac_buoc_kham(ptn: PhieuTiepNhan, hoa_don: list, cls: list) -> list:
    """Các bước của một lượt khám theo trạng thái thật. Bước đầu tiên chưa xong là 'dang' (bước hiện tại), sau đó là 'cho'."""
    tt, so = ptn.TrangThai, ptn.SoThuTu
    cls = [c for c in cls if c.TrangThai != "DaHuy"]
    cls_chua_tra = [h for h in hoa_don if h.LoaiHoaDon == "CLS" and h.TrangThai != DA_TT]
    cls_chua_ra = [c for c in cls if c.TrangThai != "CoKetQua"]
    thuoc = [h for h in hoa_don if h.LoaiHoaDon == "Thuốc"]
    xong_kham = tt in ("Chờ kết quả", "Có kết quả", "Hoàn thành") or (tt == "Đang khám" and bool(cls))
    buoc = [("tiep-nhan", "Đã tiếp nhận", "Bạn đã được ghi nhận tại quầy" + (". Số thứ tự của bạn: %s" % so if so is not None else ""), "", True),
            ("cho", "Chờ đến lượt khám", "Ngồi chờ gần phòng khám, nhân viên sẽ gọi số của bạn",
             "Hãy ngồi chờ gần phòng khám. Khi nghe gọi số %s, bạn vào phòng." % so if so is not None else "Hãy ngồi chờ gần phòng khám, nhân viên sẽ gọi bạn.", tt != "Chờ khám"),
            ("kham", "Bác sĩ khám cho bạn", "Bác sĩ hỏi bệnh và khám trực tiếp", "Bạn đang được bác sĩ khám. Hãy trả lời bác sĩ và làm theo hướng dẫn.", xong_kham)]
    if cls:
        if cls_chua_tra:
            viec = "Bác sĩ đã chỉ định xét nghiệm. Hãy đến quầy thu ngân (hoặc mục Hóa đơn) để thanh toán, sau đó đi làm xét nghiệm."
        elif cls_chua_ra:
            viec = "Hãy đến nơi làm xét nghiệm theo chỉ dẫn của bác sĩ, rồi chờ có kết quả."
        else:
            viec = ""
        buoc.append(("cls", "Làm xét nghiệm, chẩn đoán hình ảnh", "Thanh toán, làm xét nghiệm và chờ kết quả: " + ", ".join(c.TenDichVu for c in cls), viec, not cls_chua_tra and not cls_chua_ra))
    buoc.append(("ket-luan", "Bác sĩ kết luận và dặn dò", "Bác sĩ xem kết quả, kết luận và kê đơn thuốc nếu cần",
                 "Đã có kết quả. Hãy quay lại phòng khám để bác sĩ xem kết quả cho bạn." if tt == "Có kết quả" else "Bác sĩ đang hoàn tất kết luận cho bạn. Xin chờ thêm.", tt == "Hoàn thành"))
    if thuoc:
        buoc.append(("thuoc", "Thanh toán và nhận thuốc", "Thanh toán hóa đơn thuốc rồi nhận thuốc tại quầy",
                     "Bác sĩ đã kê đơn thuốc. Hãy thanh toán hóa đơn thuốc tại quầy thu ngân (hoặc mục Hóa đơn), rồi nhận thuốc.",
                     tt == "Hoàn thành" and all(h.TrangThai == DA_TT for h in thuoc)))
    ra, hien = [], False
    for ma, tieu_de, mo_ta, viec, xong in buoc:
        if xong:
            ra.append({"Ma": ma, "TieuDe": tieu_de, "MoTa": mo_ta, "TrangThai": "xong", "Viec": ""})
        else:
            ra.append({"Ma": ma, "TieuDe": tieu_de, "MoTa": mo_ta, "TrangThai": "cho" if hien else "dang", "Viec": "" if hien else viec})
            hien = True
    return ra


@router.get("/visit-progress")
def tien_trinh_kham(patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    """Các lượt khám đang diễn ra (hôm nay hoặc còn dang dở) của bệnh nhân, kèm từng bước và việc cần làm tiếp theo."""
    hom_nay = bay_gio_vn().date()
    rows = (db.query(DatLichKham, PhieuTiepNhan, BacSi.HoTen, LichPhongKham.NgayKham, PhongKham, ChuyenKhoa.TenChuyenKhoa)
            .join(PhieuTiepNhan, PhieuTiepNhan.MaDatLich == DatLichKham.MaDatLich)
            .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
            .join(BacSi, BacSi.MaBacSi == LichLamViec.MaBacSi)
            .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
            .join(PhongKham, PhongKham.MaPhong == LichPhongKham.MaPhong)
            .join(ChuyenKhoa, ChuyenKhoa.MaChuyenKhoa == BacSi.MaChuyenKhoa)
            .filter(DatLichKham.MaBenhNhan == patient.MaBenhNhan, DatLichKham.TrangThai != DA_HUY, PhieuTiepNhan.TrangThai != "Đã hủy",
                    (LichPhongKham.NgayKham == hom_nay) | PhieuTiepNhan.TrangThai.in_(("Chờ khám", "Đang khám", "Chờ kết quả", "Có kết quả")))
            .order_by(desc(PhieuTiepNhan.NgayTiepNhan)).limit(3).all())
    kq = []
    for dl, ptn, ten_bs, ngay, ph, ten_ck in rows:
        hd = db.query(HoaDon).filter(HoaDon.MaDatLich == dl.MaDatLich).all()
        cls = (db.query(ChiTietChiDinhCLS.TrangThai, DichVuCanLamSang.TenDichVu)
               .join(PhieuChiDinhCLS, PhieuChiDinhCLS.MaChiDinh == ChiTietChiDinhCLS.MaChiDinh)
               .join(DichVuCanLamSang, DichVuCanLamSang.MaDichVuCLS == ChiTietChiDinhCLS.MaDichVuCLS)
               .filter(PhieuChiDinhCLS.MaPhieuTiepNhan == ptn.MaPhieuTiepNhan).all())
        buoc = _cac_buoc_kham(ptn, hd, cls)
        hien_tai = next((b for b in buoc if b["TrangThai"] == "dang"), None)
        kham = [h for h in hd if h.LoaiHoaDon == "Khám"]
        kq.append({"MaDatLich": dl.MaDatLich, "NgayKham": ngay, "KhungGio": _hhmm(dl.KhungGio), "TenBacSi": ten_bs, "TenChuyenKhoa": ten_ck,
                   "TenPhong": ph.TenPhong, "Tang": ph.Tang, "Khu": ph.Khu, "SoThuTu": ptn.SoThuTu, "TrangThaiTiepNhan": ptn.TrangThai,
                   "Buoc": buoc, "ViecTiepTheo": hien_tai["Viec"] if hien_tai else "", "DaXong": hien_tai is None,
                   "CanhBao": "Phí khám chưa thanh toán. Vui lòng thanh toán tại quầy hoặc trong mục Hóa đơn." if any(h.TrangThai != DA_TT for h in kham) else ""})
    return kq


@router.put("/bookings/{ma_dat_lich}/cancel")
def cancel_booking(ma_dat_lich: str, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    b = db.query(DatLichKham).filter(DatLichKham.MaDatLich == ma_dat_lich, DatLichKham.MaBenhNhan == patient.MaBenhNhan).first()
    if not b:
        raise HTTPException(status_code=404, detail="Không tìm thấy lịch hẹn")
    lp = (db.query(LichPhongKham).join(LichLamViec, LichLamViec.MaLichPhong == LichPhongKham.MaLichPhong)
          .filter(LichLamViec.MaLichLamViec == b.MaLichLamViec).first())
    _khoa_lich_phong(db, lp.MaLichPhong)
    db.refresh(b, with_for_update=True)  # khóa DatLichKham trước HoaDon, cùng thứ tự với xử lý thanh toán
    if b.TrangThai == DA_HUY:
        return {"message": "Lịch hẹn đã được hủy trước đó"}
    if b.TrangThai not in (CHO_XAC_NHAN, DA_XAC_NHAN):
        raise HTTPException(status_code=409, detail="Lịch hẹn đã được tiếp nhận hoặc hoàn thành, không thể hủy")
    if db.query(HoaDon.MaHoaDon).filter(HoaDon.MaDatLich == b.MaDatLich, HoaDon.TrangThai == DA_TT).first():
        raise HTTPException(status_code=409, detail="Lịch hẹn đã thanh toán, vui lòng liên hệ bệnh viện để được hỗ trợ hoàn tiền")
    # Hóa đơn được GIỮ nguyên (kể cả chưa trả): tiền VNPay về muộn vẫn ghi nhận và có dòng 'CẦN HOÀN TIỀN'. Chỉ ẩn ở phía bệnh nhân.
    b.TrangThai = DA_HUY
    _ghi_lich_su(db, b.MaDatLich, "Bệnh nhân hủy lịch", DA_HUY)
    db.commit()
    gui_phieu(db, b.MaDatLich, "huy")
    return {"message": "Đã hủy lịch hẹn"}


# ------------------------------------------------------------------ Hồ sơ bệnh án, đơn thuốc
@router.get("/medical-records")
def get_medical_records(patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    ct = chi_tiet_benh_nhan(db, patient)
    hs = ct["HoSoBenhAn"]
    return {"HoSo": hs, "TienSuBenh": hs["TienSuBenh"], "TienSuDiUng": patient.TienSuDiUng or "", "GhiChu": hs["GhiChu"],
            "PhieuKham": [{k: p[k] for k in ("MaPhieuKham", "NgayKham", "TrieuChung", "ChanDoan", "KetLuan", "MaICD", "HuongXuTri", "LoiDan", "NgayTaiKham")} | {"TenBacSi": p["BacSiKham"]} for p in ct["LichSuKham"]]}


@router.get("/vitals-history")
def get_vitals_history(patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    """Diễn biến sinh hiệu của CHÍNH bệnh nhân đang đăng nhập (mã lấy từ token, không nhận từ đường dẫn)."""
    return dien_bien_sinh_hieu(db, patient, bay_gio_vn().date())


@router.get("/prescriptions")
def get_prescriptions(patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    ds = [{**p["_don"], "TenBacSi": p["TenBacSi"]} for p in lich_su_kham(db, patient.MaBenhNhan) if p["_don"]]
    ds.sort(key=lambda d: d["NgayKe"], reverse=True)
    return ds


# ------------------------------------------------------------------ Người nhà (bảng nối BenhNhan_NguoiNha)
class NguoiNhaReq(BaseModel):
    HoTen: str = Field(min_length=1, max_length=100)
    SDT: KieuSDT
    CCCD: Optional[KieuCCCD] = None
    QuanHe: str = Field(min_length=1, max_length=50)
    DiaChi: Optional[str] = Field(default=None, max_length=255)

    @field_validator("CCCD", mode="before")
    @classmethod
    def cccd_rong(cls, v):
        return None if v is not None and str(v).strip() == "" else v


def _dong_nguoi_nha(nn: NguoiNha, quan_he: str) -> dict:
    return {"MaNguoiNha": nn.MaNguoiNha, "HoTen": nn.HoTen, "SDT": nn.SDT, "CCCD": nn.CCCD, "QuanHe": quan_he, "DiaChi": nn.DiaChi}


def _lien_ket_cua(db: Session, ma_bn: str, ma_nn: str):
    """(người nhà, liên kết) nếu người nhà này thuộc bệnh nhân đang đăng nhập; không thì None (người khác không sờ được)."""
    return (db.query(NguoiNha, BenhNhanNguoiNha).join(BenhNhanNguoiNha, BenhNhanNguoiNha.MaNguoiNha == NguoiNha.MaNguoiNha)
            .filter(BenhNhanNguoiNha.MaBenhNhan == ma_bn, NguoiNha.MaNguoiNha == ma_nn).first())


def _chuan_hoa_ten(t: str) -> str:
    return " ".join((t or "").split()).casefold()


def _kiem_tra_dung_lai(nn: NguoiNha, req: NguoiNhaReq):
    """Chỉ dùng lại bản ghi người nhà theo CCCD khi họ tên và SĐT khớp; không thì không để lộ thông tin do người khác nhập."""
    if _chuan_hoa_ten(nn.HoTen) != _chuan_hoa_ten(req.HoTen) or nn.SDT != req.SDT:
        raise HTTPException(status_code=409, detail="CCCD này đã được đăng ký với thông tin khác, vui lòng liên hệ bệnh viện")


def _chan_trung_chinh_benh_nhan(patient: BenhNhan, req: NguoiNhaReq):
    if req.CCCD and patient.CCCD and req.CCCD == patient.CCCD:
        raise HTTPException(status_code=409, detail="CCCD của người nhà trùng với CCCD của chính bệnh nhân")
    if req.SDT == patient.SDT:
        raise HTTPException(status_code=409, detail="Số điện thoại của người nhà trùng với số điện thoại của chính bệnh nhân")


@router.get("/family")
def get_family(patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    """Danh sách người nhà (mảng, có thể rỗng). Đổi so với bản cũ: trước đây trả một đối tượng hoặc null."""
    rows = (db.query(NguoiNha, BenhNhanNguoiNha.QuanHe).join(BenhNhanNguoiNha, BenhNhanNguoiNha.MaNguoiNha == NguoiNha.MaNguoiNha)
            .filter(BenhNhanNguoiNha.MaBenhNhan == patient.MaBenhNhan).order_by(NguoiNha.MaNguoiNha).all())
    return [_dong_nguoi_nha(nn, qh) for nn, qh in rows]


@router.post("/family")
def add_family(req: NguoiNhaReq, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    """THÊM một người nhà (không thay người cũ). Cùng CCCD với người nhà đã có trong hệ thống thì dùng lại bản ghi đó."""
    _chan_trung_chinh_benh_nhan(patient, req)
    nn = db.query(NguoiNha).filter(NguoiNha.CCCD == req.CCCD).first() if req.CCCD else None
    if nn is not None and db.query(BenhNhanNguoiNha).filter(BenhNhanNguoiNha.MaBenhNhan == patient.MaBenhNhan, BenhNhanNguoiNha.MaNguoiNha == nn.MaNguoiNha).first():
        raise HTTPException(status_code=409, detail="Người nhà có CCCD này đã có trong danh sách của bạn")
    if nn is not None:
        _kiem_tra_dung_lai(nn, req)
    else:
        nn = NguoiNha(MaNguoiNha=tao_ma("NN"), HoTen=req.HoTen.strip(), SDT=req.SDT, CCCD=req.CCCD, DiaChi=req.DiaChi)
        db.add(nn)
        db.flush()
    db.add(BenhNhanNguoiNha(MaBenhNhan=patient.MaBenhNhan, MaNguoiNha=nn.MaNguoiNha, QuanHe=req.QuanHe.strip()))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="CCCD của người nhà đã tồn tại hoặc đã có trong danh sách của bạn")
    return {"message": "Đã thêm người nhà", **_dong_nguoi_nha(nn, req.QuanHe.strip()), "DiaChi": req.DiaChi}


@router.put("/family/{ma_nguoi_nha}")
def edit_family(ma_nguoi_nha: str, req: NguoiNhaReq, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    cu = _lien_ket_cua(db, patient.MaBenhNhan, ma_nguoi_nha.strip())
    if not cu:
        raise HTTPException(status_code=404, detail="Không tìm thấy người nhà")
    nn, lien_ket = cu
    _chan_trung_chinh_benh_nhan(patient, req)
    ho_ten = req.HoTen.strip()
    doi_thong_tin = (nn.HoTen, nn.SDT, nn.CCCD, nn.DiaChi) != (ho_ten, req.SDT, req.CCCD, req.DiaChi)
    dung_chung = db.query(BenhNhanNguoiNha).filter(BenhNhanNguoiNha.MaNguoiNha == nn.MaNguoiNha, BenhNhanNguoiNha.MaBenhNhan != patient.MaBenhNhan).count() > 0
    if req.CCCD and db.query(NguoiNha.MaNguoiNha).filter(NguoiNha.CCCD == req.CCCD, NguoiNha.MaNguoiNha != nn.MaNguoiNha).first() and not dung_chung:
        raise HTTPException(status_code=409, detail="CCCD này đã thuộc một người nhà khác")
    if not doi_thong_tin:
        lien_ket.QuanHe = req.QuanHe.strip()
    elif not dung_chung:
        nn.HoTen, nn.SDT, nn.CCCD, nn.DiaChi = ho_ten, req.SDT, req.CCCD, req.DiaChi
        lien_ket.QuanHe = req.QuanHe.strip()
    else:
        # Bản ghi đang dùng chung với bệnh nhân khác: không sửa lên đầu người khác; tách ra bản ghi riêng cho bệnh nhân này.
        moi = db.query(NguoiNha).filter(NguoiNha.CCCD == req.CCCD).first() if req.CCCD else None
        if moi is not None:
            _kiem_tra_dung_lai(moi, req)
        if moi is None:
            moi = NguoiNha(MaNguoiNha=tao_ma("NN"), HoTen=ho_ten, SDT=req.SDT, CCCD=req.CCCD, DiaChi=req.DiaChi)
            db.add(moi)
            db.flush()
        elif db.query(BenhNhanNguoiNha).filter(BenhNhanNguoiNha.MaBenhNhan == patient.MaBenhNhan, BenhNhanNguoiNha.MaNguoiNha == moi.MaNguoiNha).first():
            raise HTTPException(status_code=409, detail="Người nhà có CCCD này đã có trong danh sách của bạn")
        db.delete(lien_ket)
        db.flush()
        db.add(BenhNhanNguoiNha(MaBenhNhan=patient.MaBenhNhan, MaNguoiNha=moi.MaNguoiNha, QuanHe=req.QuanHe.strip()))
        nn = moi
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="CCCD của người nhà đã tồn tại trong hệ thống")
    return {"message": "Đã cập nhật người nhà", **_dong_nguoi_nha(nn, req.QuanHe.strip()), "DiaChi": req.DiaChi}


@router.delete("/family/{ma_nguoi_nha}")
def delete_family(ma_nguoi_nha: str, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    """Chỉ gỡ liên kết của bệnh nhân này; bản ghi NguoiNha chỉ bị xóa khi không còn liên kết với ai."""
    cu = _lien_ket_cua(db, patient.MaBenhNhan, ma_nguoi_nha.strip())
    if not cu:
        raise HTTPException(status_code=404, detail="Không tìm thấy người nhà")
    nn, lien_ket = cu
    db.delete(lien_ket)
    db.flush()
    con_lien_ket = db.query(BenhNhanNguoiNha).filter(BenhNhanNguoiNha.MaNguoiNha == nn.MaNguoiNha).count()
    da_tap = db.query(BuoiTap).filter(BuoiTap.MaNguoiNha == nn.MaNguoiNha).count()   # còn buổi tập ghi tên người nhà này: giữ bản ghi, chỉ gỡ liên kết
    if not con_lien_ket and not da_tap:
        db.delete(nn)
    try:
        db.commit()
    except IntegrityError:  # vd. người khác vừa liên kết cùng người nhà này
        db.rollback()
        raise HTTPException(status_code=409, detail="Người nhà này vừa được cập nhật ở nơi khác, vui lòng tải lại danh sách rồi thử lại")
    return {"message": "Đã gỡ người nhà"}


# ------------------------------------------------------------------ Hỗ trợ
class TinNhanReq(BaseModel):
    """Tin nhắn trong hội thoại. DaThayDen: thời điểm tin cuối mà bệnh nhân đã thấy trên màn hình (để tin mới đến cùng lúc không bị coi là đã đọc)."""
    NoiDung: str = Field(min_length=1, max_length=500)
    DaThayDen: Optional[datetime.datetime] = None

    @field_validator("NoiDung")
    @classmethod
    def khong_chi_khoang_trang(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("Nội dung không được để trống")
        return v


class SupportReq(BaseModel):
    NoiDung: str = Field(min_length=1, max_length=500)

    @field_validator("NoiDung")
    @classmethod
    def khong_chi_khoang_trang(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("Nội dung không được để trống")
        return v


@router.post("/support")
def create_support_request(req: SupportReq, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    ma = tao_ma("YC")
    db.add(YeuCauHoTro(MaYeuCau=ma, MaBenhNhan=patient.MaBenhNhan, NoiDung=req.NoiDung.strip(), NgayGui=bay_gio_vn(), TrangThai="ChoXuLy"))
    db.commit()
    return {"message": "Đã gửi yêu cầu hỗ trợ", "MaYeuCau": ma}


@router.get("/support")
def get_support_requests(patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    """Danh sách hội thoại của tôi (mới nhất trước): tin cuối, số tin nhân viên chưa đọc. PhanHoi = phản hồi gần nhất của nhân viên (như cũ)."""
    ds = db.query(YeuCauHoTro).filter(YeuCauHoTro.MaBenhNhan == patient.MaBenhNhan).order_by(desc(YeuCauHoTro.NgayGui), YeuCauHoTro.MaYeuCau).all()
    tin, chua_doc = ho_tro.tin_nhan(db, ds, hien_ten_nhan_vien=False), ho_tro.so_tin_nhan_chua_doc_cua_benh_nhan(db, ds)
    result = []
    for r in ds:
        ds_tin = tin[r.MaYeuCau]; nv = [t for t in ds_tin if t["NguoiGui"] == "NhanVien"]; cuoi = ds_tin[-1]
        result.append({"MaYeuCau": r.MaYeuCau, "NoiDung": r.NoiDung, "NgayGui": r.NgayGui, "TrangThai": r.TrangThai,
                       "PhanHoi": nv[-1]["NoiDung"] if nv else None, "NgayPhanHoi": nv[-1]["Ngay"] if nv else None,
                       "SoTin": len(ds_tin), "TinCuoi": cuoi["NoiDung"], "NguoiGuiCuoi": cuoi["NguoiGui"], "NgayTinCuoi": cuoi["Ngay"], "ChuaDoc": chua_doc[r.MaYeuCau]})
    return result


@router.get("/support/unread-count")
def so_ho_tro_chua_doc(patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    """Số hội thoại có tin nhân viên chưa đọc (hiện ở thanh điều hướng)."""
    ds = db.query(YeuCauHoTro).filter(YeuCauHoTro.MaBenhNhan == patient.MaBenhNhan).all()
    return {"SoYeuCau": sum(1 for v in ho_tro.so_tin_nhan_chua_doc_cua_benh_nhan(db, ds).values() if v)}


def _yeu_cau_cua_toi(db: Session, patient: BenhNhan, ma: str, khoa: bool = False) -> YeuCauHoTro:
    q = db.query(YeuCauHoTro).filter(YeuCauHoTro.MaYeuCau == ma, YeuCauHoTro.MaBenhNhan == patient.MaBenhNhan)   # của người khác = 404 (che việc tồn tại)
    yc = (q.with_for_update() if khoa else q).first()
    if yc is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy yêu cầu hỗ trợ")
    return yc


@router.get("/support/{ma_yeu_cau}")
def hoi_thoai_ho_tro(ma_yeu_cau: str, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    """Toàn bộ hội thoại (tin cũ trước). Mở hội thoại = đã đọc."""
    yc = _yeu_cau_cua_toi(db, patient, ma_yeu_cau)
    kq = ho_tro.tin_nhan(db, [yc], hien_ten_nhan_vien=False)[yc.MaYeuCau]
    yc.BenhNhanXemLuc = kq[-1]["Ngay"]   # đã đọc tới tin mới nhất hiện có
    db.commit()
    return {"MaYeuCau": yc.MaYeuCau, "TrangThai": yc.TrangThai, "NgayGui": yc.NgayGui, "TinNhan": kq}


@router.post("/support/{ma_yeu_cau}/messages")
def gui_tin_ho_tro(ma_yeu_cau: str, req: TinNhanReq, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    """Bệnh nhân nhắn thêm trong hội thoại của mình. Hội thoại đã đóng thì không nhắn được; nhân viên chưa trả lời thì tối đa
    5 tin liên tiếp (ho_tro.TOI_DA_TIN_LIEN_TIEP). Tin mới đưa hội thoại về 'Chờ xử lý' để nhân viên thấy."""
    yc = _yeu_cau_cua_toi(db, patient, ma_yeu_cau, khoa=True)
    if yc.TrangThai == "DaDong":
        raise HTTPException(status_code=409, detail="Yêu cầu đã đóng. Hãy gửi một yêu cầu hỗ trợ mới.")
    tin = ho_tro.tin_nhan(db, [yc], hien_ten_nhan_vien=False)[yc.MaYeuCau]
    if len(tin) >= ho_tro.TOI_DA_TIN_MOI_YEU_CAU:
        raise HTTPException(status_code=409, detail="Hội thoại đã quá dài. Hãy gửi một yêu cầu hỗ trợ mới.")
    lien_tiep = 0
    for t in reversed(tin):
        if t["NguoiGui"] != "BenhNhan":
            break
        lien_tiep += 1
    if lien_tiep >= ho_tro.TOI_DA_TIN_LIEN_TIEP:
        raise HTTPException(status_code=429, detail="Bạn đã gửi %d tin liên tiếp. Vui lòng chờ nhân viên trả lời." % ho_tro.TOI_DA_TIN_LIEN_TIEP)
    bay_gio = ho_tro.thoi_diem_tin_tiep(db, yc)
    moc_doc = ho_tro.moc_da_thay(db, yc, req.DaThayDen)   # tính TRƯỚC khi thêm tin: tin nhân viên đến sau mốc này vẫn là chưa đọc
    db.add(PhanHoiHoTro(MaPhanHoi=tao_ma("PH"), MaYeuCau=yc.MaYeuCau, MaNhanVien=None, NguoiGui="BenhNhan", NoiDung=req.NoiDung.strip(), NgayPhanHoi=bay_gio))
    yc.TrangThai = "ChoXuLy"
    if yc.BenhNhanXemLuc is None or moc_doc > yc.BenhNhanXemLuc:
        yc.BenhNhanXemLuc = moc_doc
    db.commit()
    return {"message": "Đã gửi tin nhắn", "MaYeuCau": yc.MaYeuCau, "TrangThai": yc.TrangThai}


# ------------------------------------------------------------------ Hóa đơn và thanh toán VNPay
VNPAY_URL_MAC_DINH = "https://sandbox.vnpayment.vn/paymentv2/vpcpay.html"


def _cau_hinh_vnpay() -> tuple:
    """(mã đơn vị, khóa bí mật, URL cổng). Thiếu khóa thì từ chối: khóa rỗng làm chữ ký HMAC giả mạo được."""
    tmn, khoa = os.environ.get("VNPAY_TMN_CODE", ""), os.environ.get("VNPAY_HASH_SECRET", "")
    if not tmn or not khoa:
        raise HTTPException(status_code=503, detail="Chưa cấu hình cổng thanh toán VNPay")
    return tmn, khoa, os.environ.get("VNPAY_URL", VNPAY_URL_MAC_DINH)


def _url_thanh_toan(request: Request, hd: HoaDon, guest: bool = False) -> str:
    tmn, khoa, url_cong = _cau_hinh_vnpay()
    so_tien = int((Decimal(hd.TongTien) * 100).to_integral_value())  # luôn lấy từ CSDL
    return_url = os.environ.get("VNPAY_RETURN_URL", "").strip() or str(request.url_for("vnpay_return"))
    if guest:
        return_url += ("&" if "?" in return_url else "?") + "guest=1"
    bay_gio = bay_gio_vn()
    v = vnpay()
    v.requestData.update({
        'vnp_Version': '2.1.0', 'vnp_Command': 'pay', 'vnp_TmnCode': tmn, 'vnp_Amount': str(so_tien), 'vnp_CurrCode': 'VND',
        # mỗi lần thử thanh toán một mã giao dịch riêng (VNPay không cho trùng); ghép lại hóa đơn bằng phần trước dấu "-"
        'vnp_TxnRef': "%s-%s" % (hd.MaHoaDon, bay_gio.strftime('%H%M%S')) + secrets.token_hex(2),
        'vnp_OrderInfo': "Thanh toan hoa don %s" % hd.MaHoaDon, 'vnp_OrderType': 'billpayment', 'vnp_Locale': 'vn',
        'vnp_CreateDate': bay_gio.strftime('%Y%m%d%H%M%S'),
        # Liên kết chỉ có hiệu lực 15 phút: tiền về muộn sau khi lịch đã hủy/hết chỗ sẽ hiếm hơn nhiều
        'vnp_ExpireDate': (bay_gio + datetime.timedelta(minutes=15)).strftime('%Y%m%d%H%M%S'),
        'vnp_IpAddr': lay_ip(request) if request.client else "127.0.0.1", 'vnp_ReturnUrl': return_url})
    return v.get_payment_url(url_cong, khoa)


def _dong_hoa_don(hd: HoaDon, ten_bs: str, so_dong: int) -> dict:
    return {"MaHoaDon": hd.MaHoaDon, "MaDatLich": hd.MaDatLich, "LoaiHoaDon": hd.LoaiHoaDon, "NgayLap": hd.NgayLap,
            "NgayThanhToan": hd.NgayThanhToan, "TongTien": float(hd.TongTien or 0), "TrangThai": hd.TrangThai,
            "PhuongThucThanhToan": hd.PhuongThucThanhToan, "TenBacSi": ten_bs, "SoDong": so_dong}


@router.get("/invoices")
def get_invoices(patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    rows = (db.query(HoaDon, BacSi.HoTen).join(DatLichKham, DatLichKham.MaDatLich == HoaDon.MaDatLich)
            .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec).join(BacSi, BacSi.MaBacSi == LichLamViec.MaBacSi)
            .filter(DatLichKham.MaBenhNhan == patient.MaBenhNhan, ~((DatLichKham.TrangThai == DA_HUY) & (HoaDon.TrangThai != DA_TT)))
            .order_by(desc(HoaDon.NgayLap)).all())
    dem = {}
    if rows:
        dem = dict(db.query(ChiTietHoaDon.MaHoaDon, func.count(ChiTietHoaDon.MaCTHD))
                   .filter(ChiTietHoaDon.MaHoaDon.in_([h.MaHoaDon for h, _ in rows])).group_by(ChiTietHoaDon.MaHoaDon).all())
    return [_dong_hoa_don(hd, ten, dem.get(hd.MaHoaDon, 0)) for hd, ten in rows]


def chi_tiet_hoa_don(db: Session, hd: HoaDon) -> dict:
    """Hóa đơn kèm các dòng chi tiết (dùng chung cho bệnh nhân và nhân viên)."""
    ten_bs = (db.query(BacSi.HoTen).join(LichLamViec, LichLamViec.MaBacSi == BacSi.MaBacSi)
              .join(DatLichKham, DatLichKham.MaLichLamViec == LichLamViec.MaLichLamViec).filter(DatLichKham.MaDatLich == hd.MaDatLich).scalar())
    ct = (db.query(ChiTietHoaDon, BangGiaKham.TenDichVu, Thuoc.TenThuoc, Thuoc.DonViTinh, DichVuCanLamSang.TenDichVu)
          .outerjoin(BangGiaKham, BangGiaKham.MaBangGia == ChiTietHoaDon.MaBangGia)
          .outerjoin(ChiTietDonThuoc, ChiTietDonThuoc.MaCTDT == ChiTietHoaDon.MaCTDT)
          .outerjoin(Thuoc, Thuoc.MaThuoc == ChiTietDonThuoc.MaThuoc)
          .outerjoin(ChiTietChiDinhCLS, ChiTietChiDinhCLS.MaCTCD == ChiTietHoaDon.MaCTCD)
          .outerjoin(DichVuCanLamSang, DichVuCanLamSang.MaDichVuCLS == ChiTietChiDinhCLS.MaDichVuCLS)
          .filter(ChiTietHoaDon.MaHoaDon == hd.MaHoaDon).order_by(ChiTietHoaDon.MaCTHD).all())
    dong = [{"Ten": ten_dv or ten_thuoc or ten_cls, "Loai": "Khám" if c.MaBangGia else ("Cận lâm sàng" if c.MaCTCD else "Thuốc"), "SoLuong": c.SoLuong,
             "DonViTinh": "Lượt" if c.MaBangGia else ("Lần" if c.MaCTCD else dvt),
             "DonGia": float(c.DonGia), "ThanhTien": float(c.DonGia * c.SoLuong)} for c, ten_dv, ten_thuoc, dvt, ten_cls in ct]
    return {**_dong_hoa_don(hd, ten_bs, len(dong)), "ChiTiet": dong}


@router.get("/invoices/{ma_hoa_don}")
def get_invoice_detail(ma_hoa_don: str, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    hd = _hoa_don_cua_benh_nhan(db, ma_hoa_don.strip(), patient.MaBenhNhan)
    if hd and hd.TrangThai != DA_TT and db.query(DatLichKham.TrangThai).filter(DatLichKham.MaDatLich == hd.MaDatLich).scalar() == DA_HUY:
        hd = None  # hóa đơn chưa trả của lịch đã hủy: ẩn với bệnh nhân
    if not hd:
        raise HTTPException(status_code=404, detail="Không tìm thấy hoá đơn")
    return chi_tiet_hoa_don(db, hd)


class PaymentReq(BaseModel):
    MaHoaDon: str


@router.post("/payment/create_url")
def create_payment_url(req: PaymentReq, request: Request, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    hd = _hoa_don_cua_benh_nhan(db, req.MaHoaDon.strip(), patient.MaBenhNhan)
    if not hd:
        raise HTTPException(status_code=404, detail="Không tìm thấy hoá đơn")
    if hd.TrangThai == DA_TT:
        raise HTTPException(status_code=400, detail="Hoá đơn đã được thanh toán")
    if hd.LoaiHoaDon == "CLS":   # hóa đơn cận lâm sàng có thể đổi số tiền/bị xóa khi bác sĩ hủy chỉ định; thu tại quầy để không có liên kết VNPay "treo" thu sai số
        raise HTTPException(status_code=400, detail="Hóa đơn cận lâm sàng thanh toán tại quầy (tiền mặt). Hãy đến quầy thu ngân.")
    if Decimal(hd.TongTien) <= 0:
        raise HTTPException(status_code=400, detail="Hoá đơn không có số tiền cần thanh toán")
    dl = db.query(DatLichKham).filter(DatLichKham.MaDatLich == hd.MaDatLich).first()
    if dl.TrangThai == DA_HUY:
        raise HTTPException(status_code=409, detail="Lịch hẹn đã hủy, không thể thanh toán")
    return {"payment_url": _url_thanh_toan(request, hd)}


def xu_ly_ket_qua_vnpay(db: Session, params: dict) -> dict:
    """Dùng chung cho trang quay lại (return) và IPN. Chỉ đánh dấu đã thanh toán khi: chữ ký đúng, đúng đơn vị bán, hóa đơn có thật,
    số tiền khớp TongTien trong CSDL, VNPay báo thành công. Khóa dòng hóa đơn để gọi lặp/đồng thời không tính hai lần.
    Trả {rsp, msg, paid, ma_hd}; rsp theo quy ước IPN của VNPay (00, 01, 02, 04, 97, 99)."""
    tmn, khoa, _ = _cau_hinh_vnpay()
    v = vnpay()
    v.responseData = dict(params)
    if not v.validate_response(khoa):
        return {"rsp": "97", "msg": "Invalid Checksum", "paid": False, "ma_hd": None}
    if params.get("vnp_TmnCode") != tmn:
        return {"rsp": "01", "msg": "Order not found", "paid": False, "ma_hd": None}
    ma_hd = str(params.get("vnp_TxnRef", "")).split("-")[0]
    # Thứ tự khóa thống nhất toàn hệ thống: DatLichKham rồi HoaDon (hủy lịch, thu tiền mặt cũng vậy) để không bế tắc.
    ma_dl = db.query(HoaDon.MaDatLich).filter(HoaDon.MaHoaDon == ma_hd).scalar()
    dl = db.query(DatLichKham).filter(DatLichKham.MaDatLich == ma_dl).with_for_update().first() if ma_dl else None
    hd = db.query(HoaDon).filter(HoaDon.MaHoaDon == ma_hd).with_for_update().first()
    if not hd or dl is None:
        db.rollback()
        if params.get("vnp_ResponseCode") == "00":  # chữ ký đúng + VNPay báo thu tiền nhưng không còn hóa đơn (vd. đã xóa khi hủy lịch)
            logging.getLogger(__name__).warning("CẦN ĐỐI SOÁT: VNPay báo đã thu tiền cho đơn không còn tồn tại, mã đơn %s, số tiền %s",
                                                ma_hd[:20], str(params.get("vnp_Amount", ""))[:15])
        return {"rsp": "01", "msg": "Order not found", "paid": False, "ma_hd": None}
    try:
        so_tien = int(str(params.get("vnp_Amount", "")))
    except ValueError:
        return {"rsp": "04", "msg": "Invalid amount", "paid": False, "ma_hd": ma_hd}
    if so_tien != int((Decimal(hd.TongTien) * 100).to_integral_value()):
        db.rollback()
        return {"rsp": "04", "msg": "Invalid amount", "paid": False, "ma_hd": ma_hd}
    if hd.TrangThai == DA_TT:
        if params.get("vnp_ResponseCode") == "00" and params.get("vnp_TransactionStatus", "00") == "00" and hd.PhuongThucThanhToan != "VNPay":
            # VNPay đã thu tiền cho hóa đơn mà quầy đã thu bằng phương thức khác: khách bị thu hai lần, cần hoàn. (VNPay trùng VNPay: bỏ qua,
            # vì không phân biệt được lần gọi lặp của cùng một giao dịch với một giao dịch thứ hai.) Mỗi hóa đơn chỉ ghi một dòng.
            nd = "%s (%s)" % (NOI_DUNG_THU_TRUNG, hd.MaHoaDon)
            if not db.query(LichSuDatLich.MaLichSu).filter(LichSuDatLich.MaDatLich == dl.MaDatLich, LichSuDatLich.NoiDung == nd).first():
                _ghi_lich_su(db, dl.MaDatLich, nd, dl.TrangThai)
                db.commit()
                logging.getLogger(__name__).warning("CẦN HOÀN TIỀN: VNPay thu trùng cho hóa đơn %s đã thanh toán bằng %s", hd.MaHoaDon, hd.PhuongThucThanhToan)
                return {"rsp": "02", "msg": "Order already confirmed", "paid": True, "ma_hd": ma_hd}
        db.rollback()
        return {"rsp": "02", "msg": "Order already confirmed", "paid": True, "ma_hd": ma_hd}
    thanh_cong = params.get("vnp_ResponseCode") == "00" and params.get("vnp_TransactionStatus", "00") == "00"
    if not thanh_cong:
        db.rollback()
        return {"rsp": "00", "msg": "Confirm Success", "paid": False, "ma_hd": ma_hd}
    hd.TrangThai = DA_TT
    hd.PhuongThucThanhToan = "VNPay"
    hd.NgayThanhToan = max(bay_gio_vn(), hd.NgayLap)
    can_hoan_tien = dl.TrangThai == DA_HUY
    if can_hoan_tien:
        # Tiền đã thật sự chuyển nên vẫn ghi nhận đã thanh toán; ghi dấu để nhân viên hoàn tiền (GET /staff/refunds-needed).
        _ghi_lich_su(db, dl.MaDatLich, "CẦN HOÀN TIỀN: thanh toán đến sau khi hủy lịch", DA_HUY)
    db.commit()
    if not can_hoan_tien and hd.LoaiHoaDon == "Khám":
        gui_phieu(db, dl.MaDatLich, "da_thanh_toan")
    return {"rsp": "00", "msg": "Confirm Success", "paid": True, "ma_hd": ma_hd, "can_hoan_tien": can_hoan_tien}


@router.get("/payment/vnpay_return", name="vnpay_return")
def vnpay_return(request: Request, db: Session = Depends(get_db)):
    ket_qua = xu_ly_ket_qua_vnpay(db, dict(request.query_params))
    frontend = os.environ.get("FRONTEND_URL", "http://localhost:3000").rstrip("/")
    if request.query_params.get("guest") == "1":
        if ket_qua["rsp"] == "97":
            trang_thai = "invalid_signature"
        else:
            trang_thai = "success" if ket_qua["paid"] else "failed"
        return RedirectResponse(url="%s/home?guest_vnpay_return=true&status=%s" % (frontend, trang_thai))
    # chữ ký sai cũng tính là thất bại: không bao giờ báo thành công khi chưa xác thực
    return RedirectResponse(url="%s/benh-nhan/hoa-don.html?thanh-toan=%s" % (frontend, "thanh-cong" if ket_qua["paid"] and ket_qua["rsp"] != "97" else "that-bai"))


@router.get("/payment/vnpay_ipn")
def vnpay_ipn(request: Request, db: Session = Depends(get_db)):
    try:
        kq = xu_ly_ket_qua_vnpay(db, dict(request.query_params))
    except HTTPException:
        return JSONResponse({"RspCode": "99", "Message": "Unknown error"})
    return JSONResponse({"RspCode": kq["rsp"], "Message": kq["msg"]})
