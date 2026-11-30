"""Cổng bệnh nhân: dịch vụ, bác sĩ, đặt lịch, hóa đơn, thanh toán VNPay, hồ sơ, người nhà, hỗ trợ."""
import datetime
import os
import secrets
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.security import OAuth2PasswordBearer
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import desc, func, text
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.gioi_han import GioiHan, lay_ip
from app.core.ho_so import chi_tiet_benh_nhan, lich_su_kham
from app.core.security import get_password_hash
from app.core.tien_ich import bay_gio_vn, tao_ma
from app.core.xac_thuc import tai_khoan_tu_token
from app.models.models import (BacSi, BangGiaKham, BenhNhan, BenhNhanNguoiNha, CaKham, ChiTietHoaDon, ChuyenKhoa, DatLichKham,
                               HoaDon, HoSoBenhAn, LichLamViec, LichPhongKham, LichSuDatLich, NguoiNha, PhanHoiHoTro, TaiKhoan,
                               YeuCauHoTro)
from app.schemas.schemas import CCCD as KieuCCCD, GIOI_TINH, SDT as KieuSDT
from app.utils.vnpay import vnpay

router = APIRouter()
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login")
GIOI_HAN_DAT_LICH_KHACH = GioiHan(toi_da=10, cua_so_giay=15 * 60)

CHO_XAC_NHAN, DA_XAC_NHAN, DA_HUY = "Chờ xác nhận", "Đã xác nhận", "Đã hủy"
CHUA_TT, DA_TT = "Chưa thanh toán", "Đã thanh toán"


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


@router.get("/me")
def get_my_info(patient: BenhNhan = Depends(get_current_patient)):
    return {"MaBenhNhan": patient.MaBenhNhan, "HoTen": patient.HoTen, "NgaySinh": patient.NgaySinh,
            "GioiTinh": patient.GioiTinh, "SDT": patient.SDT, "AnhDaiDien": patient.AnhDaiDien}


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
                         ma_bang_gia: Optional[str] = None) -> tuple:
    """Tạo DatLichKham (Online, Chờ xác nhận) + HoaDon 'Khám' + ChiTietHoaDon cùng một giao dịch. Số tiền lấy từ BangGiaKham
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
                           NgayDat=bay_gio, KhungGio=gio, LyDoKham=(ly_do or "").strip()[:255] or None, TrangThai=CHO_XAC_NHAN, LoaiDat="Online")
    db.add(dat_lich)
    db.flush()
    _ghi_lich_su(db, dat_lich.MaDatLich, "Bệnh nhân đặt lịch trực tuyến", CHO_XAC_NHAN)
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
    if vnpay_chon:
        _cau_hinh_vnpay()  # báo thiếu cấu hình trước khi tạo bất cứ dữ liệu nào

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
    db.commit()
    db.refresh(hd)
    payment_url = _url_thanh_toan(request, hd, guest=True) if vnpay_chon else ""
    return {"message": "Tạo đơn đặt lịch thành công", "payment_url": payment_url, "username": req.SDT,
            "password": mat_khau_moi,
            "MaDatLich": dat_lich.MaDatLich, "MaHoaDon": hd.MaHoaDon, "TongTien": float(hd.TongTien)}


def _hoa_don_cua_benh_nhan(db: Session, ma_hoa_don: str, ma_benh_nhan: str) -> HoaDon:
    return (db.query(HoaDon).join(DatLichKham, DatLichKham.MaDatLich == HoaDon.MaDatLich)
            .filter(HoaDon.MaHoaDon == ma_hoa_don, DatLichKham.MaBenhNhan == ma_benh_nhan).first())


@router.get("/bookings")
def get_my_bookings(patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    rows = (db.query(DatLichKham, BacSi.HoTen, LichPhongKham.NgayKham, CaKham.TenCa)
            .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
            .join(BacSi, BacSi.MaBacSi == LichLamViec.MaBacSi)
            .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
            .join(CaKham, CaKham.MaCaKham == LichPhongKham.MaCaKham)
            .filter(DatLichKham.MaBenhNhan == patient.MaBenhNhan).order_by(desc(DatLichKham.NgayDat)).all())
    hd = {}
    ma_dl = [b.MaDatLich for b, *_ in rows]
    if ma_dl:
        for h in db.query(HoaDon).filter(HoaDon.MaDatLich.in_(ma_dl), HoaDon.LoaiHoaDon == "Khám"):
            hd[h.MaDatLich] = h
    return [{"MaDatLich": b.MaDatLich, "NgayDat": b.NgayDat.isoformat() if b.NgayDat else None, "LyDoKham": b.LyDoKham,
             "TrangThai": b.TrangThai, "TenBacSi": ten_bs, "NgayKham": ngay, "CaKham": ca, "KhungGio": _hhmm(b.KhungGio),
             "MaHoaDonKham": hd[b.MaDatLich].MaHoaDon if b.MaDatLich in hd else None,
             "TrangThaiThanhToan": hd[b.MaDatLich].TrangThai if b.MaDatLich in hd else None}
            for b, ten_bs, ngay, ca in rows]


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
    b.TrangThai = DA_HUY
    _ghi_lich_su(db, b.MaDatLich, "Bệnh nhân hủy lịch", DA_HUY)
    db.commit()
    return {"message": "Đã hủy lịch hẹn"}


# ------------------------------------------------------------------ Hồ sơ bệnh án, đơn thuốc
@router.get("/medical-records")
def get_medical_records(patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    ct = chi_tiet_benh_nhan(db, patient)
    return {"HoSo": ct["HoSoBenhAn"],
            "PhieuKham": [{k: p[k] for k in ("MaPhieuKham", "NgayKham", "TrieuChung", "ChanDoan", "KetLuan")} | {"TenBacSi": p["BacSiKham"]} for p in ct["LichSuKham"]]}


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


def _nguoi_nha_dau_tien(db: Session, ma_bn: str):
    return (db.query(NguoiNha, BenhNhanNguoiNha).join(BenhNhanNguoiNha, BenhNhanNguoiNha.MaNguoiNha == NguoiNha.MaNguoiNha)
            .filter(BenhNhanNguoiNha.MaBenhNhan == ma_bn).order_by(NguoiNha.MaNguoiNha).first())


@router.post("/family")
def update_family(req: NguoiNhaReq, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    cu = _nguoi_nha_dau_tien(db, patient.MaBenhNhan)
    if cu:
        nn, lien_ket = cu
        trung = req.CCCD and db.query(NguoiNha.MaNguoiNha).filter(NguoiNha.CCCD == req.CCCD, NguoiNha.MaNguoiNha != nn.MaNguoiNha).first()
        if trung:
            raise HTTPException(status_code=409, detail="CCCD này đã thuộc một người nhà khác")
        # người nhà có thể đang liên quan nhiều bệnh nhân: chỉ sửa khi chỉ liên kết với bệnh nhân này
        con_lai = db.query(BenhNhanNguoiNha).filter(BenhNhanNguoiNha.MaNguoiNha == nn.MaNguoiNha, BenhNhanNguoiNha.MaBenhNhan != patient.MaBenhNhan).count()
        if con_lai:
            db.delete(lien_ket)
            db.flush()
            cu = None
        else:
            nn.HoTen, nn.SDT, nn.CCCD, nn.DiaChi = req.HoTen.strip(), req.SDT, req.CCCD, req.DiaChi
            lien_ket.QuanHe = req.QuanHe.strip()
    if not cu:
        nn = db.query(NguoiNha).filter(NguoiNha.CCCD == req.CCCD).first() if req.CCCD else None
        if nn is None:
            nn = NguoiNha(MaNguoiNha=tao_ma("NN"), HoTen=req.HoTen.strip(), SDT=req.SDT, CCCD=req.CCCD, DiaChi=req.DiaChi)
            db.add(nn)
            db.flush()
        db.add(BenhNhanNguoiNha(MaBenhNhan=patient.MaBenhNhan, MaNguoiNha=nn.MaNguoiNha, QuanHe=req.QuanHe.strip()))
    db.commit()
    return {"message": "Cập nhật thông tin người nhà thành công"}


@router.get("/family")
def get_family(patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    cu = _nguoi_nha_dau_tien(db, patient.MaBenhNhan)
    if not cu:
        return None
    nn, lk = cu
    return {"HoTen": nn.HoTen, "SDT": nn.SDT, "CCCD": nn.CCCD, "QuanHe": lk.QuanHe, "DiaChi": nn.DiaChi}


# ------------------------------------------------------------------ Hỗ trợ
class SupportReq(BaseModel):
    NoiDung: str = Field(min_length=1, max_length=500)


@router.post("/support")
def create_support_request(req: SupportReq, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    ma = tao_ma("YC")
    db.add(YeuCauHoTro(MaYeuCau=ma, MaBenhNhan=patient.MaBenhNhan, NoiDung=req.NoiDung.strip(), NgayGui=bay_gio_vn(), TrangThai="ChoXuLy"))
    db.commit()
    return {"message": "Đã gửi yêu cầu hỗ trợ", "MaYeuCau": ma}


@router.get("/support")
def get_support_requests(patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    result = []
    for r in db.query(YeuCauHoTro).filter(YeuCauHoTro.MaBenhNhan == patient.MaBenhNhan).order_by(desc(YeuCauHoTro.NgayGui)).all():
        ph = db.query(PhanHoiHoTro).filter(PhanHoiHoTro.MaYeuCau == r.MaYeuCau).order_by(desc(PhanHoiHoTro.NgayPhanHoi)).first()
        result.append({"MaYeuCau": r.MaYeuCau, "NoiDung": r.NoiDung, "NgayGui": r.NgayGui, "TrangThai": r.TrangThai,
                       "PhanHoi": ph.NoiDung if ph else None, "NgayPhanHoi": ph.NgayPhanHoi if ph else None})
    return result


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


@router.get("/invoices")
def get_invoices(patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    rows = (db.query(HoaDon, BacSi.HoTen).join(DatLichKham, DatLichKham.MaDatLich == HoaDon.MaDatLich)
            .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec).join(BacSi, BacSi.MaBacSi == LichLamViec.MaBacSi)
            .filter(DatLichKham.MaBenhNhan == patient.MaBenhNhan).order_by(desc(HoaDon.NgayLap)).all())
    return [{"MaHoaDon": hd.MaHoaDon, "MaDatLich": hd.MaDatLich, "LoaiHoaDon": hd.LoaiHoaDon, "NgayLap": hd.NgayLap,
             "NgayThanhToan": hd.NgayThanhToan, "TongTien": float(hd.TongTien or 0), "TrangThai": hd.TrangThai,
             "PhuongThucThanhToan": hd.PhuongThucThanhToan, "TenBacSi": ten} for hd, ten in rows]


class PaymentReq(BaseModel):
    MaHoaDon: str


@router.post("/payment/create_url")
def create_payment_url(req: PaymentReq, request: Request, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    hd = _hoa_don_cua_benh_nhan(db, req.MaHoaDon.strip(), patient.MaBenhNhan)
    if not hd:
        raise HTTPException(status_code=404, detail="Không tìm thấy hoá đơn")
    if hd.TrangThai == DA_TT:
        raise HTTPException(status_code=400, detail="Hoá đơn đã được thanh toán")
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
        return {"rsp": "01", "msg": "Order not found", "paid": False, "ma_hd": None}
    try:
        so_tien = int(str(params.get("vnp_Amount", "")))
    except ValueError:
        return {"rsp": "04", "msg": "Invalid amount", "paid": False, "ma_hd": ma_hd}
    if so_tien != int((Decimal(hd.TongTien) * 100).to_integral_value()):
        db.rollback()
        return {"rsp": "04", "msg": "Invalid amount", "paid": False, "ma_hd": ma_hd}
    if hd.TrangThai == DA_TT:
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
    return {"rsp": "00", "msg": "Confirm Success", "paid": True, "ma_hd": ma_hd, "can_hoan_tien": can_hoan_tien}


@router.get("/payment/vnpay_return", name="vnpay_return")
def vnpay_return(request: Request, db: Session = Depends(get_db)):
    ket_qua = xu_ly_ket_qua_vnpay(db, dict(request.query_params))
    frontend = os.environ.get("FRONTEND_URL", "http://localhost:3000").rstrip("/")
    if ket_qua["rsp"] == "97":
        trang_thai = "invalid_signature"
    else:
        trang_thai = "success" if ket_qua["paid"] else "failed"
    if request.query_params.get("guest") == "1":
        return RedirectResponse(url="%s/home?guest_vnpay_return=true&status=%s" % (frontend, trang_thai))
    return RedirectResponse(url="%s/patient?tab=billing&status=%s" % (frontend, trang_thai))


@router.get("/payment/vnpay_ipn")
def vnpay_ipn(request: Request, db: Session = Depends(get_db)):
    try:
        kq = xu_ly_ket_qua_vnpay(db, dict(request.query_params))
    except HTTPException:
        return JSONResponse({"RspCode": "99", "Message": "Unknown error"})
    return JSONResponse({"RspCode": kq["rsp"], "Message": kq["msg"]})
