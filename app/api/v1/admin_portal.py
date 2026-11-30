"""Cổng quản trị. Toàn bộ router này được gắn yêu cầu vai trò ADMIN ở app/api/v1/__init__.py."""
import datetime
from datetime import date
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import extract, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.dat_lich import doi_trang_thai
from app.core.database import get_db
from app.core.ho_so import chi_tiet_benh_nhan
from app.core.security import get_password_hash, mat_khau_hop_le
from app.core.tien_ich import bay_gio_vn, ra_dict, tao_ma
from app.core.xac_thuc import yeu_cau_vai_tro
from app.models.models import (BacSi, BangGiaKham, BenhNhan, CaKham, ChuyenKhoa, DatLichKham, HoaDon, LichLamViec, LichPhongKham,
                               NhanVien, PhongKham, TaiKhoan, Thuoc)
from app.schemas.schemas import GIOI_TINH, SDT as KieuSDT, VAI_TRO

router = APIRouter()
admin_hien_tai = Depends(yeu_cau_vai_tro("ADMIN"))


def _lay(db: Session, model, ma, ten="Không tìm thấy"):
    doi_tuong = db.get(model, ma)
    if not doi_tuong:
        raise HTTPException(status_code=404, detail=ten)
    return doi_tuong


def _xoa(db: Session, doi_tuong, thong_bao_loi: str, thong_bao_ok: dict):
    try:
        db.delete(doi_tuong)
        db.commit()
        return thong_bao_ok
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=400, detail=thong_bao_loi)


@router.get("/stats")
def get_stats(db: Session = Depends(get_db)):
    nam = bay_gio_vn().year
    thang_hien_tai = bay_gio_vn().month
    luot = dict(db.query(extract('month', DatLichKham.NgayDat), func.count(DatLichKham.MaDatLich))
                .filter(extract('year', DatLichKham.NgayDat) == nam).group_by(extract('month', DatLichKham.NgayDat)).all())
    # doanh thu tính theo ngày thanh toán thực tế của hóa đơn đã thanh toán (khám + thuốc)
    thu = dict(db.query(extract('month', HoaDon.NgayThanhToan), func.sum(HoaDon.TongTien))
               .filter(extract('year', HoaDon.NgayThanhToan) == nam, HoaDon.TrangThai == 'Đã thanh toán')
               .group_by(extract('month', HoaDon.NgayThanhToan)).all())
    monthly_data = []
    for m in range(1, 13):
        v, r = luot.get(m, 0), float(thu.get(m, 0) or 0)
        if v > 0 or r > 0 or m <= thang_hien_tai:
            monthly_data.append({"name": "T%d" % m, "LượtKhám": v, "DoanhThu": r})
    pie = (db.query(ChuyenKhoa.TenChuyenKhoa, func.count(DatLichKham.MaDatLich))
           .join(BangGiaKham, BangGiaKham.MaChuyenKhoa == ChuyenKhoa.MaChuyenKhoa)
           .join(DatLichKham, DatLichKham.MaBangGia == BangGiaKham.MaBangGia).group_by(ChuyenKhoa.TenChuyenKhoa).all())
    return {"total_patients": db.query(BenhNhan).count(), "total_doctors": db.query(BacSi).count(), "total_staffs": db.query(NhanVien).count(),
            "total_bookings": db.query(DatLichKham).count(),
            "pending_bookings": db.query(DatLichKham).filter(DatLichKham.TrangThai == 'Chờ xác nhận').count(),
            "monthly_data": monthly_data, "pie_data": [{"name": t, "value": c} for t, c in pie]}


# --- TÀI KHOẢN ---
@router.get("/accounts")
def get_accounts(db: Session = Depends(get_db)):
    return [{"MaTaiKhoan": a.MaTaiKhoan, "TenDangNhap": a.TenDangNhap, "Email": a.Email, "VaiTro": a.VaiTro, "TrangThai": a.TrangThai}
            for a in db.query(TaiKhoan).order_by(TaiKhoan.MaTaiKhoan).all()]


class CreateAccountReq(BaseModel):
    TenDangNhap: str = Field(min_length=3, max_length=50)
    MatKhau: str
    Email: Optional[str] = Field(default=None, max_length=100)
    VaiTro: str


def _email_hop_le(db: Session, email: Optional[str], tru: Optional[str] = None) -> Optional[str]:
    if not email or not email.strip():
        return None
    email = email.strip().lower()
    if "@" not in email or " " in email:
        raise HTTPException(status_code=422, detail="Email không hợp lệ")
    q = db.query(TaiKhoan.MaTaiKhoan).filter(func.lower(TaiKhoan.Email) == email)
    if tru:
        q = q.filter(TaiKhoan.MaTaiKhoan != tru)
    if q.first():
        raise HTTPException(status_code=400, detail="Email đã được sử dụng")
    return email


def _mat_khau_bam(mat_khau: str) -> str:
    if not mat_khau_hop_le(mat_khau):
        raise HTTPException(status_code=422, detail="Mật khẩu phải từ 8 ký tự và không quá 72 byte")
    return get_password_hash(mat_khau)


@router.post("/accounts")
def create_account(req: CreateAccountReq, db: Session = Depends(get_db)):
    vai_tro = req.VaiTro.strip().upper()
    if vai_tro not in VAI_TRO:
        raise HTTPException(status_code=422, detail="Vai trò phải là một trong: " + ", ".join(VAI_TRO))
    ten = req.TenDangNhap.strip()
    if ten.isascii() and ten.isdigit() and 10 <= len(ten) <= 11:
        raise HTTPException(status_code=422, detail="Tên đăng nhập không được chỉ gồm 10-11 chữ số")
    if db.query(TaiKhoan).filter(TaiKhoan.TenDangNhap == ten).first():
        raise HTTPException(status_code=400, detail="Tên đăng nhập đã tồn tại")
    email = _email_hop_le(db, req.Email)
    ma = tao_ma("TK")
    db.add(TaiKhoan(MaTaiKhoan=ma, TenDangNhap=ten, MatKhau=_mat_khau_bam(req.MatKhau), Email=email, VaiTro=vai_tro, TrangThai=True))
    db.commit()
    return {"message": "Account created", "MaTaiKhoan": ma}


class UpdateStatusReq(BaseModel):
    status: bool


class UpdateAccountReq(BaseModel):
    mat_khau: Optional[str] = None
    email: Optional[str] = None
    vai_tro: Optional[str] = None


@router.put("/accounts/{ma_tk}")
def update_account_info(ma_tk: str, req: UpdateAccountReq, db: Session = Depends(get_db), tk_admin: TaiKhoan = admin_hien_tai):
    acc = _lay(db, TaiKhoan, ma_tk, "Not found")
    if req.mat_khau:
        acc.MatKhau = _mat_khau_bam(req.mat_khau)
    if req.email:
        acc.Email = _email_hop_le(db, req.email, ma_tk)
    if req.vai_tro:
        vai_tro = req.vai_tro.strip().upper()
        if vai_tro not in VAI_TRO:
            raise HTTPException(status_code=422, detail="Vai trò phải là một trong: " + ", ".join(VAI_TRO))
        if ma_tk == tk_admin.MaTaiKhoan and vai_tro != "ADMIN":
            raise HTTPException(status_code=400, detail="Không tự bỏ quyền quản trị của chính mình")
        acc.VaiTro = vai_tro  # trigger RB-36 chặn nếu tài khoản đang gắn hồ sơ khác vai trò
    db.commit()
    return {"message": "Updated info"}


@router.put("/accounts/{ma_tk}/status")
def update_account_status(ma_tk: str, req: UpdateStatusReq, db: Session = Depends(get_db), tk_admin: TaiKhoan = admin_hien_tai):
    acc = _lay(db, TaiKhoan, ma_tk, "Not found")
    if ma_tk == tk_admin.MaTaiKhoan and not req.status:
        raise HTTPException(status_code=400, detail="Không tự khóa tài khoản của chính mình")
    acc.TrangThai = req.status
    db.commit()
    return {"message": "Updated"}


# --- CHUYÊN KHOA ---
@router.get("/specialties")
def get_specialties(db: Session = Depends(get_db)):
    return [ra_dict(c) for c in db.query(ChuyenKhoa).order_by(ChuyenKhoa.MaChuyenKhoa).all()]


class ChuyenKhoaReq(BaseModel):
    TenChuyenKhoa: str = Field(min_length=1, max_length=100)
    MoTa: Optional[str] = Field(default=None, max_length=255)


@router.post("/specialties")
def create_specialty(req: ChuyenKhoaReq, db: Session = Depends(get_db)):
    ma = tao_ma("CK")
    db.add(ChuyenKhoa(MaChuyenKhoa=ma, TenChuyenKhoa=req.TenChuyenKhoa.strip(), MoTa=req.MoTa, TrangThai=True))
    db.commit()
    return {"message": "Created", "MaChuyenKhoa": ma}


@router.put("/specialties/{ma_ck}/status")
def update_specialty_status(ma_ck: str, req: UpdateStatusReq, db: Session = Depends(get_db)):
    _lay(db, ChuyenKhoa, ma_ck).TrangThai = req.status
    db.commit()
    return {"message": "Updated"}


class ChuyenKhoaUpdateReq(BaseModel):
    TenChuyenKhoa: Optional[str] = Field(default=None, max_length=100)
    MoTa: Optional[str] = Field(default=None, max_length=255)


@router.put('/specialties/{ma_ck}')
def update_specialty(ma_ck: str, req: ChuyenKhoaUpdateReq, db: Session = Depends(get_db)):
    ck = _lay(db, ChuyenKhoa, ma_ck, 'Not found')
    if req.TenChuyenKhoa:
        ck.TenChuyenKhoa = req.TenChuyenKhoa.strip()
    if req.MoTa:
        ck.MoTa = req.MoTa
    db.commit()
    return {'message': 'Updated'}


@router.delete('/specialties/{ma_ck}')
def delete_specialty(ma_ck: str, db: Session = Depends(get_db)):
    return _xoa(db, _lay(db, ChuyenKhoa, ma_ck, 'Not found'),
                'Không thể xoá chuyên khoa vì đang có bác sĩ, phòng khám hoặc bảng giá thuộc chuyên khoa này. Hãy đổi trạng thái sang Tạm ngưng.', {'message': 'Deleted'})


# --- PHÒNG KHÁM ---
@router.get("/rooms")
def get_rooms(db: Session = Depends(get_db)):
    return [ra_dict(p) for p in db.query(PhongKham).order_by(PhongKham.MaPhong).all()]


class PhongKhamReq(BaseModel):
    MaChuyenKhoa: str
    TenPhong: str = Field(min_length=1, max_length=100)
    Tang: int
    Khu: str = Field(max_length=50)


@router.post("/rooms")
def create_room(req: PhongKhamReq, db: Session = Depends(get_db)):
    _lay(db, ChuyenKhoa, req.MaChuyenKhoa, "Chuyên khoa không tồn tại")
    ma = tao_ma("PH")
    db.add(PhongKham(MaPhong=ma, MaChuyenKhoa=req.MaChuyenKhoa, TenPhong=req.TenPhong.strip(), Tang=req.Tang, Khu=req.Khu, TrangThai=True))
    db.commit()
    return {"message": "Created", "MaPhong": ma}


@router.put("/rooms/{ma_p}/status")
def update_room_status(ma_p: str, req: UpdateStatusReq, db: Session = Depends(get_db)):
    _lay(db, PhongKham, ma_p).TrangThai = req.status
    db.commit()
    return {"message": "Updated"}


class PhongKhamUpdateReq(BaseModel):
    TenPhong: Optional[str] = Field(default=None, max_length=100)
    Tang: Optional[int] = None
    Khu: Optional[str] = Field(default=None, max_length=50)


@router.put('/rooms/{ma_p}')
def update_room(ma_p: str, req: PhongKhamUpdateReq, db: Session = Depends(get_db)):
    p = _lay(db, PhongKham, ma_p, 'Not found')
    if req.TenPhong:
        p.TenPhong = req.TenPhong.strip()
    if req.Tang is not None:
        p.Tang = req.Tang
    if req.Khu:
        p.Khu = req.Khu
    db.commit()
    return {'message': 'Updated'}


@router.delete('/rooms/{ma_p}')
def delete_room(ma_p: str, db: Session = Depends(get_db)):
    return _xoa(db, _lay(db, PhongKham, ma_p, 'Not found'), 'Không thể xoá phòng khám vì đã có lịch phân công hoặc lịch sử. Hãy đổi trạng thái.', {'message': 'Deleted'})


# --- THUỐC ---
@router.get("/medicines")
def get_medicines_admin(db: Session = Depends(get_db)):
    return [ra_dict(t) for t in db.query(Thuoc).order_by(Thuoc.MaThuoc).all()]


class ThuocReq(BaseModel):
    TenThuoc: str = Field(min_length=1, max_length=100)
    DonViTinh: str = Field(min_length=1, max_length=30)
    GiaThuoc: Decimal = Field(ge=0)
    CachDung: Optional[str] = Field(default=None, max_length=255)


@router.post("/medicines")
def create_medicine(req: ThuocReq, db: Session = Depends(get_db)):
    ma = tao_ma("TH")
    db.add(Thuoc(MaThuoc=ma, TenThuoc=req.TenThuoc.strip(), DonViTinh=req.DonViTinh.strip(), GiaThuoc=req.GiaThuoc, CachDung=req.CachDung, TrangThai=True))
    db.commit()
    return {"message": "Created", "MaThuoc": ma}


@router.put("/medicines/{ma_t}/status")
def update_medicine_status(ma_t: str, req: UpdateStatusReq, db: Session = Depends(get_db)):
    _lay(db, Thuoc, ma_t).TrangThai = req.status
    db.commit()
    return {"message": "Updated"}


class ThuocUpdateReq(BaseModel):
    TenThuoc: Optional[str] = Field(default=None, max_length=100)
    DonViTinh: Optional[str] = Field(default=None, max_length=30)
    GiaThuoc: Optional[Decimal] = Field(default=None, ge=0)
    CachDung: Optional[str] = Field(default=None, max_length=255)


@router.put('/medicines/{ma_t}')
def update_medicine(ma_t: str, req: ThuocUpdateReq, db: Session = Depends(get_db)):
    t = _lay(db, Thuoc, ma_t, 'Not found')
    if req.TenThuoc:
        t.TenThuoc = req.TenThuoc.strip()
    if req.DonViTinh:
        t.DonViTinh = req.DonViTinh.strip()
    if req.GiaThuoc is not None:
        t.GiaThuoc = req.GiaThuoc  # hóa đơn đã lập giữ đơn giá đã chụp, không đổi theo
    if req.CachDung:
        t.CachDung = req.CachDung
    db.commit()
    return {'message': 'Updated'}


@router.delete('/medicines/{ma_t}')
def delete_medicine(ma_t: str, db: Session = Depends(get_db)):
    return _xoa(db, _lay(db, Thuoc, ma_t, 'Not found'), 'Không thể xoá thuốc vì đã được kê trong đơn thuốc. Hãy đổi trạng thái.', {'message': 'Deleted'})


# --- CA KHÁM ---
@router.get("/shifts")
def get_shifts(db: Session = Depends(get_db)):
    return [ra_dict(c) for c in db.query(CaKham).order_by(CaKham.GioBatDau).all()]


class CaKhamReq(BaseModel):
    TenCa: str = Field(min_length=1, max_length=50)
    GioBatDau: datetime.time
    GioKetThuc: datetime.time


@router.post('/shifts')
def create_shift(req: CaKhamReq, db: Session = Depends(get_db)):
    if req.GioBatDau >= req.GioKetThuc:
        raise HTTPException(status_code=422, detail="Giờ bắt đầu phải trước giờ kết thúc")
    ma = tao_ma("CA")
    db.add(CaKham(MaCaKham=ma, TenCa=req.TenCa.strip(), GioBatDau=req.GioBatDau, GioKetThuc=req.GioKetThuc, TrangThai=True))
    db.commit()
    return {'message': 'Created', "MaCaKham": ma}


@router.put('/shifts/{ma_ck}')
def update_shift(ma_ck: str, req: CaKhamReq, db: Session = Depends(get_db)):
    if req.GioBatDau >= req.GioKetThuc:
        raise HTTPException(status_code=422, detail="Giờ bắt đầu phải trước giờ kết thúc")
    ck = _lay(db, CaKham, ma_ck, 'Not found')
    ck.TenCa, ck.GioBatDau, ck.GioKetThuc = req.TenCa.strip(), req.GioBatDau, req.GioKetThuc
    db.commit()
    return {'message': 'Updated'}


@router.delete('/shifts/{ma_ck}')
def delete_shift(ma_ck: str, db: Session = Depends(get_db)):
    return _xoa(db, _lay(db, CaKham, ma_ck, 'Not found'), 'Không thể xoá ca khám vì đã có lịch phòng khám sử dụng. Hãy đổi trạng thái.', {'message': 'Deleted'})


# --- PHÂN CÔNG LỊCH LÀM VIỆC ---
class ScheduleReq(BaseModel):
    MaBacSi: str
    MaPhong: str
    MaCaKham: str
    NgayKham: date
    SoLuongToiDa: int = Field(gt=0)


@router.post("/schedule")
def create_doctor_schedule(req: ScheduleReq, db: Session = Depends(get_db)):
    bs = _lay(db, BacSi, req.MaBacSi, "Bác sĩ không tồn tại")
    phong = _lay(db, PhongKham, req.MaPhong, "Phòng khám không tồn tại")
    ca = _lay(db, CaKham, req.MaCaKham, "Ca khám không tồn tại")
    if not (bs.TrangThai and phong.TrangThai and ca.TrangThai):
        raise HTTPException(status_code=400, detail="Bác sĩ, phòng hoặc ca khám đang ngừng hoạt động")
    if req.NgayKham < bay_gio_vn().date():
        raise HTTPException(status_code=400, detail="Không phân công lịch trong quá khứ")
    # (phòng, ca, ngày) là duy nhất (RB-19): dùng lại lịch phòng nếu đã có; mỗi lịch phòng chỉ một bác sĩ đang hoạt động (RB-21)
    lp = db.query(LichPhongKham).filter(LichPhongKham.MaPhong == req.MaPhong, LichPhongKham.MaCaKham == req.MaCaKham, LichPhongKham.NgayKham == req.NgayKham).first()
    if lp is None:
        lp = LichPhongKham(MaLichPhong=tao_ma("LP"), MaPhong=req.MaPhong, MaCaKham=req.MaCaKham, NgayKham=req.NgayKham, SoLuongToiDa=req.SoLuongToiDa, TrangThai="HoatDong")
        db.add(lp)
        db.flush()
    elif lp.TrangThai != "HoatDong":
        raise HTTPException(status_code=409, detail="Lịch phòng này đã ngừng hoạt động")
    db.add(LichLamViec(MaLichLamViec=tao_ma("LV"), MaBacSi=req.MaBacSi, MaLichPhong=lp.MaLichPhong, TrangThai="HoatDong"))
    db.commit()
    return {"message": "Đã phân công lịch làm việc thành công", "MaLichPhong": lp.MaLichPhong}


# --- BẢNG GIÁ KHÁM ---
@router.get("/prices")
def get_prices(db: Session = Depends(get_db)):
    return [ra_dict(b) for b in db.query(BangGiaKham).order_by(BangGiaKham.MaBangGia).all()]


class BangGiaReq(BaseModel):
    MaChuyenKhoa: str
    TenDichVu: str = Field(min_length=1, max_length=100)
    GiaKham: Decimal = Field(ge=0)


@router.post("/prices")
def create_price(req: BangGiaReq, db: Session = Depends(get_db)):
    _lay(db, ChuyenKhoa, req.MaChuyenKhoa, "Chuyên khoa không tồn tại")
    ma = tao_ma("BG")
    db.add(BangGiaKham(MaBangGia=ma, MaChuyenKhoa=req.MaChuyenKhoa, TenDichVu=req.TenDichVu.strip(), GiaKham=req.GiaKham, TrangThai=True))
    db.commit()
    return {"message": "Created", "MaBangGia": ma}


@router.put("/prices/{ma_bg}/status")
def update_price_status(ma_bg: str, req: UpdateStatusReq, db: Session = Depends(get_db)):
    _lay(db, BangGiaKham, ma_bg).TrangThai = req.status
    db.commit()
    return {"message": "Updated"}


class BangGiaUpdateReq(BaseModel):
    TenDichVu: Optional[str] = Field(default=None, max_length=100)
    GiaKham: Optional[Decimal] = Field(default=None, ge=0)


@router.put('/prices/{ma_bg}')
def update_price(ma_bg: str, req: BangGiaUpdateReq, db: Session = Depends(get_db)):
    bg = _lay(db, BangGiaKham, ma_bg, 'Not found')
    if req.TenDichVu:
        bg.TenDichVu = req.TenDichVu.strip()
    if req.GiaKham is not None:
        bg.GiaKham = req.GiaKham  # hóa đơn đã lập giữ đơn giá đã chụp; chỉ lượt đặt mới dùng giá mới
    db.commit()
    return {'message': 'Updated'}


@router.delete('/prices/{ma_bg}')
def delete_price(ma_bg: str, db: Session = Depends(get_db)):
    return _xoa(db, _lay(db, BangGiaKham, ma_bg, 'Not found'), 'Không thể xoá dịch vụ/bảng giá vì đã có dữ liệu đặt khám. Hãy đổi trạng thái.', {'message': 'Deleted'})


# --- NHÂN SỰ ---
def _tai_khoan_nhan_su(db: Session, ma_tk: str, vai_tro: str, tru_ma_tk: Optional[str] = None):
    tk = db.get(TaiKhoan, ma_tk)
    if not tk:
        raise HTTPException(status_code=404, detail="Tài khoản không tồn tại")
    if tk.VaiTro != vai_tro:
        raise HTTPException(status_code=400, detail="Tài khoản phải có vai trò %s" % vai_tro)
    if ma_tk != tru_ma_tk and (db.query(BacSi).filter(BacSi.MaTaiKhoan == ma_tk).first() or db.query(NhanVien).filter(NhanVien.MaTaiKhoan == ma_tk).first()
                               or db.query(BenhNhan).filter(BenhNhan.MaTaiKhoan == ma_tk).first()):
        raise HTTPException(status_code=400, detail="Tài khoản này đã được gán cho một hồ sơ khác!")


@router.get('/doctors')
def get_doctors_admin(db: Session = Depends(get_db)):
    return [ra_dict(b) for b in db.query(BacSi).order_by(BacSi.MaBacSi).all()]


class BacSiReq(BaseModel):
    MaTaiKhoan: str
    MaChuyenKhoa: str
    HoTen: str = Field(min_length=1, max_length=100)
    HocVi: Optional[str] = Field(default=None, max_length=50)
    SDT: Optional[KieuSDT] = None


@router.post('/doctors')
def create_doctor(req: BacSiReq, db: Session = Depends(get_db)):
    _tai_khoan_nhan_su(db, req.MaTaiKhoan, "BACSI")
    _lay(db, ChuyenKhoa, req.MaChuyenKhoa, "Chuyên khoa không tồn tại")
    ma = tao_ma("BS")
    db.add(BacSi(MaBacSi=ma, MaTaiKhoan=req.MaTaiKhoan, MaChuyenKhoa=req.MaChuyenKhoa, HoTen=req.HoTen.strip(), HocVi=req.HocVi, SDT=req.SDT, TrangThai=True))
    db.commit()
    return {'message': 'Created', "MaBacSi": ma}


@router.put('/doctors/{ma_bs}')
def update_doctor(ma_bs: str, req: BacSiReq, db: Session = Depends(get_db)):
    bs = _lay(db, BacSi, ma_bs, 'Not found')
    _tai_khoan_nhan_su(db, req.MaTaiKhoan, "BACSI", tru_ma_tk=bs.MaTaiKhoan)
    bs.MaTaiKhoan, bs.MaChuyenKhoa, bs.HoTen, bs.HocVi, bs.SDT = req.MaTaiKhoan, req.MaChuyenKhoa, req.HoTen.strip(), req.HocVi, req.SDT
    db.commit()
    return {'message': 'Updated'}


@router.delete('/doctors/{ma_bs}')
def delete_doctor(ma_bs: str, db: Session = Depends(get_db)):
    return _xoa(db, _lay(db, BacSi, ma_bs, 'Not found'), 'Không thể xoá bác sĩ này vì đã có lịch khám/hồ sơ bệnh án. Vui lòng tắt trạng thái hoạt động.', {'message': 'Deleted'})


@router.get('/staffs')
def get_staffs_admin(db: Session = Depends(get_db)):
    return [ra_dict(n) for n in db.query(NhanVien).order_by(NhanVien.MaNhanVien).all()]


class NhanVienReq(BaseModel):
    MaTaiKhoan: str
    HoTen: str = Field(min_length=1, max_length=100)
    ChucVu: Optional[str] = Field(default=None, max_length=50)
    SDT: Optional[KieuSDT] = None


@router.post('/staffs')
def create_staff(req: NhanVienReq, db: Session = Depends(get_db)):
    _tai_khoan_nhan_su(db, req.MaTaiKhoan, "NHANVIEN")
    ma = tao_ma("NV")
    db.add(NhanVien(MaNhanVien=ma, MaTaiKhoan=req.MaTaiKhoan, HoTen=req.HoTen.strip(), ChucVu=req.ChucVu, SDT=req.SDT, TrangThai=True))
    db.commit()
    return {'message': 'Created', "MaNhanVien": ma}


@router.put('/staffs/{ma_nv}')
def update_staff(ma_nv: str, req: NhanVienReq, db: Session = Depends(get_db)):
    nv = _lay(db, NhanVien, ma_nv, 'Not found')
    _tai_khoan_nhan_su(db, req.MaTaiKhoan, "NHANVIEN", tru_ma_tk=nv.MaTaiKhoan)
    nv.MaTaiKhoan, nv.HoTen, nv.ChucVu, nv.SDT = req.MaTaiKhoan, req.HoTen.strip(), req.ChucVu, req.SDT
    db.commit()
    return {'message': 'Updated'}


@router.delete('/staffs/{ma_nv}')
def delete_staff(ma_nv: str, db: Session = Depends(get_db)):
    return _xoa(db, _lay(db, NhanVien, ma_nv, 'Not found'), 'Không thể xoá nhân viên này vì liên kết khoá ngoại.', {'message': 'Deleted'})


# --- BỆNH NHÂN VÀ LỊCH ĐẶT ---
@router.get('/patients')
def get_patients_admin(db: Session = Depends(get_db)):
    return [ra_dict(b) for b in db.query(BenhNhan).order_by(BenhNhan.MaBenhNhan).all()]


@router.get("/patient/{ma_benh_nhan}")
def get_patient_details_admin(ma_benh_nhan: str, db: Session = Depends(get_db)):
    return chi_tiet_benh_nhan(db, _lay(db, BenhNhan, ma_benh_nhan, "Không tìm thấy bệnh nhân"))


@router.delete('/patients/{ma_bn}')
def delete_patient(ma_bn: str, db: Session = Depends(get_db)):
    return _xoa(db, _lay(db, BenhNhan, ma_bn, "Không tìm thấy bệnh nhân"),
                "Không thể xóa bệnh nhân vì đang có dữ liệu liên kết (Lịch khám/Hồ sơ).", {"msg": "Đã xóa bệnh nhân"})


class PatientUpdate(BaseModel):
    HoTen: str = Field(min_length=1, max_length=100)
    NgaySinh: date
    GioiTinh: str
    DienThoai: KieuSDT


@router.put('/patients/{ma_bn}')
def update_patient(ma_bn: str, pat: PatientUpdate, db: Session = Depends(get_db)):
    if pat.GioiTinh not in GIOI_TINH:
        raise HTTPException(status_code=422, detail="Giới tính phải là Nam, Nữ hoặc Khác")
    b = _lay(db, BenhNhan, ma_bn, "Không tìm thấy bệnh nhân")
    b.HoTen, b.NgaySinh, b.GioiTinh, b.SDT = pat.HoTen.strip(), pat.NgaySinh, pat.GioiTinh, pat.DienThoai
    db.commit()
    return {"msg": "Sửa bệnh nhân thành công"}


@router.get('/bookings')
def get_bookings_admin(db: Session = Depends(get_db)):
    rows = (db.query(DatLichKham, BenhNhan.HoTen, BacSi.HoTen, LichPhongKham.NgayKham, CaKham.TenCa)
            .join(BenhNhan, BenhNhan.MaBenhNhan == DatLichKham.MaBenhNhan)
            .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
            .join(BacSi, BacSi.MaBacSi == LichLamViec.MaBacSi)
            .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
            .join(CaKham, CaKham.MaCaKham == LichPhongKham.MaCaKham).order_by(DatLichKham.NgayDat.desc()).all())
    return [{"MaDatLich": b.MaDatLich, "MaBenhNhan": b.MaBenhNhan, "TenBenhNhan": bn, "BacSi": bs, "NgayKham": ngay, "CaKham": ca,
             "KhungGio": b.KhungGio.strftime("%H:%M"), "LyDoKham": b.LyDoKham, "TrangThai": b.TrangThai, "NgayDat": b.NgayDat}
            for b, bn, bs, ngay, ca in rows]


@router.delete('/bookings/{ma_dl}')
def delete_booking(ma_dl: str, db: Session = Depends(get_db)):
    return _xoa(db, _lay(db, DatLichKham, ma_dl, "Không tìm thấy lịch khám"),
                "Không thể xóa lịch khám này do có dữ liệu liên kết (hóa đơn, lịch sử). Hãy chuyển sang trạng thái Đã hủy.", {"msg": "Đã xóa lịch khám"})


class BookingUpdate(BaseModel):
    TrangThai: str


@router.put('/bookings/{ma_dl}')
def update_booking(ma_dl: str, book: BookingUpdate, db: Session = Depends(get_db), tk_admin: TaiKhoan = admin_hien_tai):
    doi_trang_thai(db, _lay(db, DatLichKham, ma_dl, "Không tìm thấy lịch khám"), book.TrangThai, "Quản trị %s đổi trạng thái" % tk_admin.MaTaiKhoan)
    db.commit()
    return {"msg": "Cập nhật trạng thái thành công"}
