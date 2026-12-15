"""Cổng quản trị. Toàn bộ router này được gắn yêu cầu vai trò ADMIN ở app/api/v1/__init__.py."""
import datetime
from datetime import date
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import extract, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.v1.staff_portal import _co, _mau_tim, _phan_trang, danh_sach_ho_tro
from app.core.dat_lich import doi_trang_thai, khoa_lich_phong
from app.core.database import get_db
from app.core.ho_so import chi_tiet_benh_nhan
from app.core.security import get_password_hash, mat_khau_hop_le
from app.core.tien_ich import bay_gio_vn, ra_dict, tao_ma
from app.core.xac_thuc import yeu_cau_vai_tro
from app.models.models import (BacSi, BangGiaKham, BenhNhan, CaKham, ChuyenKhoa, DatLichKham, HoaDon, LichLamViec, LichPhongKham,
                               NhanVien, PhongKham, TaiKhoan, Thuoc)
from app.schemas.schemas import GIOI_TINH, SDT as KieuSDT, VAI_TRO

def thu_hoi_dong_y_quang_cao(db, ma_tk):
    """Email của tài khoản bị đổi: sự đồng ý nhận thư quảng cáo gắn với ĐỊA CHỈ cũ nên bị thu hồi (chủ địa chỉ mới chưa từng đồng ý). Không commit."""
    db.query(BenhNhan).filter(BenhNhan.MaTaiKhoan == ma_tk).update({"NhanQuangCao": False, "NgayDongYQuangCao": None})
    db.query(TaiKhoan).filter(TaiKhoan.MaTaiKhoan == ma_tk).update({"EmailDaXacMinh": False, "NgayXacMinhEmail": None})   # email mới phải xác minh lại


router = APIRouter()


def _cat_trang(query, response: Response, trang: int, so_dong: Optional[int]):
    """Phân trang tùy chọn: KHÔNG gửi soDong thì trả toàn bộ (giữ hành vi cũ, không cắt âm thầm). Luôn có X-Tong-So."""
    if so_dong is None:
        response.headers["X-Tong-So"] = str(query.order_by(None).count())
        return query
    return _phan_trang(query, trang, so_dong, response)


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
               .filter(extract('year', HoaDon.NgayThanhToan) == nam, HoaDon.TrangThai == 'Đã thanh toán', HoaDon.PhuongThucThanhToan != 'MoPhong')   # mô phỏng: không có tiền thật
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
def get_accounts(response: Response, q: Optional[str] = Query(default=None, max_length=100), vaiTro: Optional[str] = Query(default=None, max_length=20),
                 trangThai: Optional[bool] = None, trang: int = Query(default=1, ge=1), soDong: Optional[int] = Query(default=None, ge=1, le=500),
                 db: Session = Depends(get_db)):
    """Lọc theo q (tên đăng nhập, email, mã), vaiTro, trangThai. Tổng số dòng ở tiêu đề X-Tong-So; thân phản hồi vẫn là một mảng."""
    query = db.query(TaiKhoan)
    if q and q.strip():
        mau = _mau_tim(q)
        query = query.filter(or_(_co(TaiKhoan.TenDangNhap, mau), _co(TaiKhoan.Email, mau), _co(TaiKhoan.MaTaiKhoan, mau)))
    if vaiTro:
        query = query.filter(TaiKhoan.VaiTro == vaiTro.strip().upper())
    if trangThai is not None:
        query = query.filter(TaiKhoan.TrangThai == trangThai)
    rows = _cat_trang(query.order_by(TaiKhoan.MaTaiKhoan), response, trang, soDong).all()
    return [{"MaTaiKhoan": a.MaTaiKhoan, "TenDangNhap": a.TenDangNhap, "Email": a.Email, "VaiTro": a.VaiTro, "TrangThai": a.TrangThai} for a in rows]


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


def _them_tai_khoan(db: Session, ten_dang_nhap: str, mat_khau: str, email: Optional[str], vai_tro: str) -> str:
    """Kiểm tra rồi thêm tài khoản (chưa commit). Dùng cho tạo tài khoản riêng và tạo bác sĩ/nhân viên kèm tài khoản."""
    vai_tro = vai_tro.strip().upper()
    if vai_tro not in VAI_TRO:
        raise HTTPException(status_code=422, detail="Vai trò phải là một trong: " + ", ".join(VAI_TRO))
    ten = ten_dang_nhap.strip()
    if len(ten) < 3 or len(ten) > 50:
        raise HTTPException(status_code=422, detail="Tên đăng nhập từ 3 đến 50 ký tự")
    if ten.isascii() and ten.isdigit() and 10 <= len(ten) <= 11:
        raise HTTPException(status_code=422, detail="Tên đăng nhập không được chỉ gồm 10-11 chữ số")
    if db.query(TaiKhoan).filter(TaiKhoan.TenDangNhap == ten).first():
        raise HTTPException(status_code=400, detail="Tên đăng nhập đã tồn tại")
    email = _email_hop_le(db, email)
    ma = tao_ma("TK")
    db.add(TaiKhoan(MaTaiKhoan=ma, TenDangNhap=ten, MatKhau=_mat_khau_bam(mat_khau), Email=email, VaiTro=vai_tro, TrangThai=True))
    db.flush()
    return ma


@router.post("/accounts")
def create_account(req: CreateAccountReq, db: Session = Depends(get_db)):
    ma = _them_tai_khoan(db, req.TenDangNhap, req.MatKhau, req.Email, req.VaiTro)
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
    if "email" in req.model_fields_set:  # gửi chuỗi rỗng hoặc null để xóa email
        email_moi = _email_hop_le(db, req.email, ma_tk)
        if (email_moi or "").lower() != (acc.Email or "").lower():
            thu_hoi_dong_y_quang_cao(db, ma_tk)   # đổi địa chỉ thì sự đồng ý nhận thư quảng cáo của địa chỉ cũ không còn hiệu lực
        acc.Email = email_moi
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
    so_phong = dict(db.query(PhongKham.MaChuyenKhoa, func.count(PhongKham.MaPhong)).group_by(PhongKham.MaChuyenKhoa).all())
    return [dict(ra_dict(c), SoPhong=so_phong.get(c.MaChuyenKhoa, 0)) for c in db.query(ChuyenKhoa).order_by(ChuyenKhoa.MaChuyenKhoa).all()]


MAU_KHAM = r"^PK-[A-Z]{2,4}$"   # mẫu khám áp dụng cho chuyên khoa (PK-NTQ, PK-NHI, PK-NGO, PK-TMH, PK-DL, PK-CXK...)


class ChuyenKhoaReq(BaseModel):
    TenChuyenKhoa: str = Field(min_length=1, max_length=100)
    MoTa: Optional[str] = Field(default=None, max_length=255)
    MauKham: Optional[str] = Field(default=None, pattern=MAU_KHAM)


@router.post("/specialties")
def create_specialty(req: ChuyenKhoaReq, db: Session = Depends(get_db)):
    ma = tao_ma("CK")
    db.add(ChuyenKhoa(MaChuyenKhoa=ma, TenChuyenKhoa=req.TenChuyenKhoa.strip(), MoTa=req.MoTa, MauKham=req.MauKham, TrangThai=True))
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
    MauKham: Optional[str] = Field(default=None, pattern=MAU_KHAM)


@router.put('/specialties/{ma_ck}')
def update_specialty(ma_ck: str, req: ChuyenKhoaUpdateReq, db: Session = Depends(get_db)):
    ck = _lay(db, ChuyenKhoa, ma_ck, 'Not found')
    if req.TenChuyenKhoa:
        ck.TenChuyenKhoa = req.TenChuyenKhoa.strip()
    if "MoTa" in req.model_fields_set:
        ck.MoTa = (req.MoTa or "").strip() or None
    if "MauKham" in req.model_fields_set:
        ck.MauKham = req.MauKham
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
def get_medicines_admin(response: Response, q: Optional[str] = Query(default=None, max_length=100), trangThai: Optional[bool] = None,
                        trang: int = Query(default=1, ge=1), soDong: Optional[int] = Query(default=None, ge=1, le=500), db: Session = Depends(get_db)):
    query = db.query(Thuoc)
    if q and q.strip():
        mau = _mau_tim(q)
        query = query.filter(or_(_co(Thuoc.TenThuoc, mau), _co(Thuoc.MaThuoc, mau)))
    if trangThai is not None:
        query = query.filter(Thuoc.TrangThai == trangThai)
    return [ra_dict(t) for t in _cat_trang(query.order_by(Thuoc.MaThuoc), response, trang, soDong).all()]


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
    if "CachDung" in req.model_fields_set:
        t.CachDung = (req.CachDung or "").strip() or None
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


@router.get("/schedule")
def get_schedule(tuNgay: Optional[date] = None, denNgay: Optional[date] = None, maBacSi: Optional[str] = Query(default=None, max_length=10),
                 maPhong: Optional[str] = Query(default=None, max_length=10), maChuyenKhoa: Optional[str] = Query(default=None, max_length=10),
                 db: Session = Depends(get_db)):
    """Danh sách phân công (lịch làm việc) trong khoảng ngày, mặc định cả tháng hiện tại, tối đa 93 ngày. Kèm số lượt đã đặt (chưa hủy)."""
    hom_nay = bay_gio_vn().date()
    tu = tuNgay or hom_nay.replace(day=1)
    den = denNgay or ((tu.replace(day=28) + datetime.timedelta(days=4)).replace(day=1) - datetime.timedelta(days=1))
    if den < tu or (den - tu).days > 92:
        raise HTTPException(status_code=422, detail="Khoảng ngày không hợp lệ (tối đa 93 ngày)")
    query = (db.query(LichLamViec, LichPhongKham, CaKham, PhongKham, BacSi)
             .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
             .join(CaKham, CaKham.MaCaKham == LichPhongKham.MaCaKham)
             .join(PhongKham, PhongKham.MaPhong == LichPhongKham.MaPhong)
             .join(BacSi, BacSi.MaBacSi == LichLamViec.MaBacSi)
             .filter(LichPhongKham.NgayKham.between(tu, den)))
    if maBacSi:
        query = query.filter(LichLamViec.MaBacSi == maBacSi)
    if maPhong:
        query = query.filter(LichPhongKham.MaPhong == maPhong)
    if maChuyenKhoa:
        query = query.filter(PhongKham.MaChuyenKhoa == maChuyenKhoa)
    rows = query.order_by(LichPhongKham.NgayKham, CaKham.GioBatDau, PhongKham.MaPhong, LichLamViec.MaLichLamViec).all()
    da_dat = {}
    if rows:
        da_dat = dict(db.query(DatLichKham.MaLichLamViec, func.count(DatLichKham.MaDatLich))
                      .filter(DatLichKham.MaLichLamViec.in_([r[0].MaLichLamViec for r in rows]), DatLichKham.TrangThai != "Đã hủy")
                      .group_by(DatLichKham.MaLichLamViec).all())
    return [{"MaLichLamViec": llv.MaLichLamViec, "MaLichPhong": lp.MaLichPhong, "NgayKham": lp.NgayKham, "MaCaKham": ca.MaCaKham, "TenCa": ca.TenCa,
             "GioBatDau": ca.GioBatDau.strftime("%H:%M"), "GioKetThuc": ca.GioKetThuc.strftime("%H:%M"), "MaPhong": ph.MaPhong, "TenPhong": ph.TenPhong,
             "MaChuyenKhoa": ph.MaChuyenKhoa, "MaBacSi": bs.MaBacSi, "TenBacSi": bs.HoTen, "SoLuongToiDa": lp.SoLuongToiDa,
             "SoDaDat": da_dat.get(llv.MaLichLamViec, 0), "TrangThai": llv.TrangThai, "TrangThaiLichPhong": lp.TrangThai}
            for llv, lp, ca, ph, bs in rows]


TT_LUOT_DANG_CHO = ("Chờ xác nhận", "Đã xác nhận", "Đã tiếp nhận")


def _lich_lam_viec_khoa(db: Session, ma_llv: str):
    """Khóa lịch phòng (thứ tự khóa thống nhất: lịch phòng trước) rồi trả (LichLamViec, LichPhongKham); 404 nếu không có."""
    ma_lp = db.query(LichLamViec.MaLichPhong).filter(LichLamViec.MaLichLamViec == ma_llv).scalar()
    if ma_lp is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy lịch làm việc")
    khoa_lich_phong(db, ma_lp)
    llv = db.query(LichLamViec).filter(LichLamViec.MaLichLamViec == ma_llv).with_for_update().first()
    return llv, db.get(LichPhongKham, ma_lp)


@router.delete("/schedule/{ma_llv}")
def cancel_schedule(ma_llv: str, db: Session = Depends(get_db)):
    """Hủy phân công (đặt trạng thái Ngưng, không xóa dòng). Từ chối nếu còn lượt đặt chưa khám hoặc ngày đã qua: hủy các lượt đó trước
    (PUT /bookings/{ma}) để hệ thống ghi nhận hoàn tiền đúng."""
    llv, lp = _lich_lam_viec_khoa(db, ma_llv)
    if llv.TrangThai != "HoatDong":
        raise HTTPException(status_code=409, detail="Phân công này đã ngưng trước đó")
    if lp.NgayKham < bay_gio_vn().date():
        raise HTTPException(status_code=400, detail="Không hủy phân công của ngày đã qua")
    con = db.query(DatLichKham).filter(DatLichKham.MaLichLamViec == ma_llv, DatLichKham.TrangThai.in_(TT_LUOT_DANG_CHO)).count()
    if con:
        raise HTTPException(status_code=409, detail="Còn %d lượt đặt chưa khám trong ca này. Hãy hủy hoặc hoàn tất các lượt đó trước (Lịch khám)." % con)
    llv.TrangThai = "Ngung"
    db.commit()
    return {"message": "Đã hủy phân công", "MaLichLamViec": ma_llv}


class SucChuaReq(BaseModel):
    SoLuongToiDa: int = Field(gt=0, le=500)


@router.put("/schedule/{ma_llv}/capacity")
def update_schedule_capacity(ma_llv: str, req: SucChuaReq, db: Session = Depends(get_db)):
    """Đổi số lượt tối đa của lịch phòng; không được thấp hơn số lượt đã đặt (chưa hủy) của cả lịch phòng."""
    llv, lp = _lich_lam_viec_khoa(db, ma_llv)
    if lp.NgayKham < bay_gio_vn().date():
        raise HTTPException(status_code=400, detail="Không sửa lịch của ngày đã qua")
    da_dat = (db.query(DatLichKham).join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
              .filter(LichLamViec.MaLichPhong == lp.MaLichPhong, DatLichKham.TrangThai != "Đã hủy").count())
    if req.SoLuongToiDa < da_dat:
        raise HTTPException(status_code=409, detail="Đã có %d lượt đặt, số lượt tối đa không được thấp hơn" % da_dat)
    lp.SoLuongToiDa = req.SoLuongToiDa
    db.commit()
    return {"message": "Đã cập nhật", "SoLuongToiDa": lp.SoLuongToiDa}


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
def get_doctors_admin(response: Response, q: Optional[str] = Query(default=None, max_length=100), maChuyenKhoa: Optional[str] = Query(default=None, max_length=10),
                      trangThai: Optional[bool] = None, trang: int = Query(default=1, ge=1), soDong: Optional[int] = Query(default=None, ge=1, le=500),
                      db: Session = Depends(get_db)):
    query = db.query(BacSi)
    if q and q.strip():
        mau = _mau_tim(q)   # tìm theo họ tên (không cần gõ dấu), mã, SĐT, email và TÊN ĐĂNG NHẬP của bác sĩ
        query = query.join(TaiKhoan, TaiKhoan.MaTaiKhoan == BacSi.MaTaiKhoan).filter(
            or_(_co(BacSi.HoTen, mau), _co(BacSi.SDT, mau), _co(BacSi.MaBacSi, mau), _co(BacSi.Email, mau), _co(TaiKhoan.TenDangNhap, mau), _co(TaiKhoan.Email, mau)))
    if maChuyenKhoa:
        query = query.filter(BacSi.MaChuyenKhoa == maChuyenKhoa)
    if trangThai is not None:
        query = query.filter(BacSi.TrangThai == trangThai)
    return [ra_dict(b) for b in _cat_trang(query.order_by(BacSi.MaBacSi), response, trang, soDong).all()]


class BacSiReq(BaseModel):
    MaTaiKhoan: str
    MaChuyenKhoa: str
    HoTen: str = Field(min_length=1, max_length=100)
    HocVi: Optional[str] = Field(default=None, max_length=50)
    SDT: Optional[KieuSDT] = None
    TapTaiNha: Optional[bool] = None   # cho phép lập liệu trình tập tại nhà; không gửi = giữ nguyên
    # hồ sơ giới thiệu (popup trang chủ): không gửi = giữ nguyên; gửi null/chuỗi rỗng = xóa
    KinhNghiemNam: Optional[int] = Field(default=None, ge=0, le=60)
    GioiThieu: Optional[str] = Field(default=None, max_length=600)
    ChuyenMon: Optional[str] = Field(default=None, max_length=300)
    ThanhTich: Optional[str] = Field(default=None, max_length=1500)


class BacSiTaoReq(BaseModel):
    """Tạo bác sĩ: dùng tài khoản BACSI có sẵn (MaTaiKhoan) HOẶC tạo tài khoản mới cùng lúc (TenDangNhap + MatKhau, Email tùy chọn)."""
    MaTaiKhoan: Optional[str] = Field(default=None, max_length=10)
    TenDangNhap: Optional[str] = Field(default=None, max_length=50)
    MatKhau: Optional[str] = Field(default=None, max_length=200)
    Email: Optional[str] = Field(default=None, max_length=100)
    MaChuyenKhoa: str
    HoTen: str = Field(min_length=1, max_length=100)
    HocVi: Optional[str] = Field(default=None, max_length=50)
    SDT: Optional[KieuSDT] = None
    TapTaiNha: bool = False


def _ma_tai_khoan_nhan_su(db: Session, req, vai_tro: str) -> str:
    """Trả mã tài khoản dùng cho hồ sơ mới: tài khoản có sẵn (kiểm vai trò, chưa gán hồ sơ) hoặc tạo mới trong cùng giao dịch."""
    if req.MaTaiKhoan:
        if req.TenDangNhap or req.MatKhau:
            raise HTTPException(status_code=422, detail="Chỉ chọn một: tài khoản có sẵn hoặc tạo tài khoản mới")
        _tai_khoan_nhan_su(db, req.MaTaiKhoan, vai_tro)
        return req.MaTaiKhoan
    if not req.TenDangNhap or not req.MatKhau:
        raise HTTPException(status_code=422, detail="Cần MaTaiKhoan, hoặc TenDangNhap và MatKhau để tạo tài khoản mới")
    return _them_tai_khoan(db, req.TenDangNhap, req.MatKhau, req.Email, vai_tro)


@router.post('/doctors')
def create_doctor(req: BacSiTaoReq, db: Session = Depends(get_db)):
    _lay(db, ChuyenKhoa, req.MaChuyenKhoa, "Chuyên khoa không tồn tại")
    ma_tk = _ma_tai_khoan_nhan_su(db, req, "BACSI")
    ma = tao_ma("BS")
    db.add(BacSi(MaBacSi=ma, MaTaiKhoan=ma_tk, MaChuyenKhoa=req.MaChuyenKhoa, HoTen=req.HoTen.strip(), HocVi=req.HocVi, SDT=req.SDT, TapTaiNha=req.TapTaiNha, TrangThai=True))
    db.commit()
    return {'message': 'Created', "MaBacSi": ma, "MaTaiKhoan": ma_tk}


def _luot_chua_hoan_tat(db: Session, ma_bs: str):
    """Các ca từ hôm nay trở đi của bác sĩ còn lượt đặt chưa khám xong: [(ngày, ca, phòng, số lượt)]."""
    return (db.query(LichPhongKham.NgayKham, CaKham.TenCa, PhongKham.TenPhong, func.count(DatLichKham.MaDatLich))
            .select_from(DatLichKham).join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
            .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong).join(CaKham, CaKham.MaCaKham == LichPhongKham.MaCaKham)
            .join(PhongKham, PhongKham.MaPhong == LichPhongKham.MaPhong)
            .filter(LichLamViec.MaBacSi == ma_bs, LichLamViec.TrangThai == "HoatDong", LichPhongKham.NgayKham >= bay_gio_vn().date(), DatLichKham.TrangThai.in_(TT_LUOT_DANG_CHO))
            .group_by(LichPhongKham.NgayKham, CaKham.TenCa, PhongKham.TenPhong).order_by(LichPhongKham.NgayKham, CaKham.TenCa).all())


LY_DO_LICH = "Bác sĩ đã có lịch làm việc nên hệ thống (quy tắc RB-40) không cho đổi chuyên khoa. Muốn chuyển khoa, hãy ngưng bác sĩ này và tạo bác sĩ mới ở khoa mới."


def _ly_do_chan_doi_khoa(db: Session, ma_bs: str) -> Optional[str]:
    """Lý do không đổi được chuyên khoa (None nếu đổi được). Trigger RB-40 chặn khi bác sĩ có BẤT KỲ dòng lịch làm việc nào; kiểm trước để báo rõ."""
    ds = _luot_chua_hoan_tat(db, ma_bs)
    if ds:
        return "Còn %d lượt khám chưa hoàn tất từ hôm nay trở đi. Hãy hoàn tất hoặc hủy các lượt đó trước." % sum(d[3] for d in ds)
    if db.query(LichLamViec.MaLichLamViec).filter(LichLamViec.MaBacSi == ma_bs).first():
        return LY_DO_LICH
    return None


def _chan_doi_khoa(db: Session, ma_bs: str):
    ly_do = _ly_do_chan_doi_khoa(db, ma_bs)
    if ly_do:
        raise HTTPException(status_code=409, detail="Chưa thể đổi khoa: " + ly_do)


@router.get("/doctors/{ma_bs}/doi-khoa")
def kiem_tra_doi_khoa(ma_bs: str, maChuyenKhoa: str = Query(max_length=10), db: Session = Depends(get_db)):
    """Xem trước khi đổi chuyên khoa: khoa/mẫu hiện tại và đề nghị, các ca còn lượt chưa hoàn tất, và có đổi được không (kèm lý do)."""
    bs = _lay(db, BacSi, ma_bs, 'Not found')
    moi = _lay(db, ChuyenKhoa, maChuyenKhoa, "Chuyên khoa không tồn tại")
    cu = bs.chuyenkhoa
    ds = _luot_chua_hoan_tat(db, ma_bs)
    ly_do = _ly_do_chan_doi_khoa(db, ma_bs)
    return {"MaBacSi": bs.MaBacSi, "HoTen": bs.HoTen, "KhoaHienTai": cu.TenChuyenKhoa if cu else None, "MauHienTai": cu.MauKham if cu else None,
            "KhoaDeNghi": moi.TenChuyenKhoa, "MauDuKien": moi.MauKham, "ChoPhepDoi": ly_do is None, "LyDo": ly_do,
            "CacCa": [{"Ngay": d[0], "Ca": d[1], "Phong": d[2], "SoLuotChuaHoanTat": d[3]} for d in ds]}


@router.put('/doctors/{ma_bs}')
def update_doctor(ma_bs: str, req: BacSiReq, db: Session = Depends(get_db)):
    bs = _lay(db, BacSi, ma_bs, 'Not found')
    _tai_khoan_nhan_su(db, req.MaTaiKhoan, "BACSI", tru_ma_tk=bs.MaTaiKhoan)
    _lay(db, ChuyenKhoa, req.MaChuyenKhoa, "Chuyên khoa không tồn tại")
    if req.MaChuyenKhoa != bs.MaChuyenKhoa:
        _chan_doi_khoa(db, bs.MaBacSi)
    bs.MaTaiKhoan, bs.MaChuyenKhoa, bs.HoTen, bs.HocVi, bs.SDT = req.MaTaiKhoan, req.MaChuyenKhoa, req.HoTen.strip(), req.HocVi, req.SDT
    if req.TapTaiNha is not None:
        bs.TapTaiNha = req.TapTaiNha
    for cot in ("KinhNghiemNam", "GioiThieu", "ChuyenMon", "ThanhTich"):
        if cot in req.model_fields_set:
            v = getattr(req, cot)
            setattr(bs, cot, (v.strip() or None) if isinstance(v, str) else v)
    db.commit()
    return {'message': 'Updated'}


@router.put('/doctors/{ma_bs}/status')
def update_doctor_status(ma_bs: str, req: UpdateStatusReq, db: Session = Depends(get_db)):
    """Ngưng/mở lại bác sĩ (bác sĩ ngưng không đăng nhập vào cổng bác sĩ được). Ngưng bị từ chối khi còn lượt đặt chưa khám từ hôm nay trở đi."""
    bs = _lay(db, BacSi, ma_bs, 'Not found')
    if not req.status:
        # chặn đua với đặt lịch đang chạy: khóa các lịch phòng tương lai của bác sĩ (cùng khóa advisory với luồng đặt lịch, theo thứ tự mã) rồi mới đếm
        ma_lp = [m for (m,) in db.query(LichLamViec.MaLichPhong).join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
                 .filter(LichLamViec.MaBacSi == ma_bs, LichLamViec.TrangThai == "HoatDong", LichPhongKham.NgayKham >= bay_gio_vn().date()).order_by(LichLamViec.MaLichPhong)]
        for m in ma_lp:
            khoa_lich_phong(db, m)
        con = (db.query(DatLichKham).join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
               .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
               .filter(LichLamViec.MaBacSi == ma_bs, LichLamViec.TrangThai == "HoatDong", LichPhongKham.NgayKham >= bay_gio_vn().date(),
                       DatLichKham.TrangThai.in_(TT_LUOT_DANG_CHO)).count())
        if con:
            raise HTTPException(status_code=409, detail="Bác sĩ còn %d lượt đặt chưa khám từ hôm nay trở đi. Hãy hủy hoặc hoàn tất các lượt đó trước (Lịch khám)." % con)
    bs.TrangThai = req.status
    db.commit()
    return {"message": "Updated"}


@router.delete('/doctors/{ma_bs}')
def delete_doctor(ma_bs: str, db: Session = Depends(get_db)):
    return _xoa(db, _lay(db, BacSi, ma_bs, 'Not found'), 'Không thể xoá bác sĩ này vì đã có lịch khám/hồ sơ bệnh án. Vui lòng tắt trạng thái hoạt động.', {'message': 'Deleted'})


@router.get('/staffs')
def get_staffs_admin(response: Response, q: Optional[str] = Query(default=None, max_length=100), trangThai: Optional[bool] = None,
                     trang: int = Query(default=1, ge=1), soDong: Optional[int] = Query(default=None, ge=1, le=500), db: Session = Depends(get_db)):
    query = db.query(NhanVien)
    if q and q.strip():
        mau = _mau_tim(q)
        query = query.filter(or_(_co(NhanVien.HoTen, mau), _co(NhanVien.SDT, mau), _co(NhanVien.MaNhanVien, mau)))
    if trangThai is not None:
        query = query.filter(NhanVien.TrangThai == trangThai)
    ds = _cat_trang(query.order_by(NhanVien.MaNhanVien), response, trang, soDong).all()
    email = dict(db.query(TaiKhoan.MaTaiKhoan, TaiKhoan.Email).filter(TaiKhoan.MaTaiKhoan.in_([n.MaTaiKhoan for n in ds])).all()) if ds else {}
    return [dict(ra_dict(n), Email=email.get(n.MaTaiKhoan)) for n in ds]


class NhanVienReq(BaseModel):
    MaTaiKhoan: str
    HoTen: str = Field(min_length=1, max_length=100)
    ChucVu: Optional[str] = Field(default=None, max_length=50)
    SDT: Optional[KieuSDT] = None


class NhanVienTaoReq(BaseModel):
    """Tạo nhân viên: dùng tài khoản NHANVIEN có sẵn (MaTaiKhoan) HOẶC tạo tài khoản mới cùng lúc (TenDangNhap + MatKhau)."""
    MaTaiKhoan: Optional[str] = Field(default=None, max_length=10)
    TenDangNhap: Optional[str] = Field(default=None, max_length=50)
    MatKhau: Optional[str] = Field(default=None, max_length=200)
    Email: Optional[str] = Field(default=None, max_length=100)
    HoTen: str = Field(min_length=1, max_length=100)
    ChucVu: Optional[str] = Field(default=None, max_length=50)
    SDT: Optional[KieuSDT] = None


@router.post('/staffs')
def create_staff(req: NhanVienTaoReq, db: Session = Depends(get_db)):
    ma_tk = _ma_tai_khoan_nhan_su(db, req, "NHANVIEN")
    ma = tao_ma("NV")
    db.add(NhanVien(MaNhanVien=ma, MaTaiKhoan=ma_tk, HoTen=req.HoTen.strip(), ChucVu=req.ChucVu, SDT=req.SDT, TrangThai=True))
    db.commit()
    return {'message': 'Created', "MaNhanVien": ma, "MaTaiKhoan": ma_tk}


@router.put('/staffs/{ma_nv}')
def update_staff(ma_nv: str, req: NhanVienReq, db: Session = Depends(get_db)):
    nv = _lay(db, NhanVien, ma_nv, 'Not found')
    _tai_khoan_nhan_su(db, req.MaTaiKhoan, "NHANVIEN", tru_ma_tk=nv.MaTaiKhoan)
    nv.MaTaiKhoan, nv.HoTen, nv.ChucVu, nv.SDT = req.MaTaiKhoan, req.HoTen.strip(), req.ChucVu, req.SDT
    db.commit()
    return {'message': 'Updated'}


@router.put('/staffs/{ma_nv}/status')
def update_staff_status(ma_nv: str, req: UpdateStatusReq, db: Session = Depends(get_db)):
    """Ngưng/mở lại nhân viên (nhân viên ngưng không dùng được cổng nhân viên)."""
    _lay(db, NhanVien, ma_nv, 'Not found').TrangThai = req.status
    db.commit()
    return {"message": "Updated"}


@router.delete('/staffs/{ma_nv}')
def delete_staff(ma_nv: str, db: Session = Depends(get_db)):
    return _xoa(db, _lay(db, NhanVien, ma_nv, 'Not found'), 'Không thể xoá nhân viên này vì liên kết khoá ngoại.', {'message': 'Deleted'})


# --- BỆNH NHÂN VÀ LỊCH ĐẶT ---
@router.get('/patients')
def get_patients_admin(response: Response, q: Optional[str] = Query(default=None, max_length=100), gioiTinh: Optional[str] = Query(default=None, max_length=10), trang: int = Query(default=1, ge=1),
                       soDong: Optional[int] = Query(default=None, ge=1, le=500), db: Session = Depends(get_db)):
    query = db.query(BenhNhan)
    if q and q.strip():
        mau = _mau_tim(q)
        query = query.filter(or_(_co(BenhNhan.HoTen, mau), _co(BenhNhan.SDT, mau), _co(BenhNhan.MaBenhNhan, mau)))
    if gioiTinh:
        query = query.filter(BenhNhan.GioiTinh == gioiTinh)
    ds = _cat_trang(query.order_by(BenhNhan.MaBenhNhan), response, trang, soDong).all()
    ma = [b.MaBenhNhan for b in ds]
    email = dict(db.query(TaiKhoan.MaTaiKhoan, TaiKhoan.Email).filter(TaiKhoan.MaTaiKhoan.in_([b.MaTaiKhoan for b in ds if b.MaTaiKhoan])).all()) if ds else {}
    gan_nhat = dict(db.query(DatLichKham.MaBenhNhan, func.max(LichPhongKham.NgayKham)).select_from(DatLichKham)
                    .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
                    .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
                    .filter(DatLichKham.MaBenhNhan.in_(ma), DatLichKham.TrangThai.in_(("Đã tiếp nhận", "Hoàn thành")), LichPhongKham.NgayKham <= bay_gio_vn().date())
                    .group_by(DatLichKham.MaBenhNhan).all()) if ds else {}
    return [dict(ra_dict(b), Email=email.get(b.MaTaiKhoan), LanKhamGanNhat=gan_nhat.get(b.MaBenhNhan)) for b in ds]


@router.get("/patient/{ma_benh_nhan}")
def get_patient_details_admin(ma_benh_nhan: str, db: Session = Depends(get_db)):
    return chi_tiet_benh_nhan(db, _lay(db, BenhNhan, ma_benh_nhan, "Không tìm thấy bệnh nhân"), day_du=True)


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
def get_bookings_admin(response: Response, trangThai: Optional[str] = Query(default=None, max_length=20), tuNgay: Optional[date] = None, denNgay: Optional[date] = None,
                       maBacSi: Optional[str] = Query(default=None, max_length=10), q: Optional[str] = Query(default=None, max_length=100),
                       maBenhNhan: Optional[str] = Query(default=None, max_length=10),
                       trang: int = Query(default=1, ge=1), soDong: Optional[int] = Query(default=None, ge=1, le=500), db: Session = Depends(get_db)):
    """Lọc theo trạng thái, khoảng NGÀY KHÁM, bác sĩ, bệnh nhân, q (tên bệnh nhân hoặc mã lịch). Tổng số dòng ở tiêu đề X-Tong-So."""
    query = (db.query(DatLichKham, BenhNhan.HoTen, BacSi.HoTen, LichPhongKham.NgayKham, CaKham.TenCa, ChuyenKhoa.TenChuyenKhoa, BangGiaKham.GiaKham)
             .join(BenhNhan, BenhNhan.MaBenhNhan == DatLichKham.MaBenhNhan)
             .join(BangGiaKham, BangGiaKham.MaBangGia == DatLichKham.MaBangGia)
             .join(ChuyenKhoa, ChuyenKhoa.MaChuyenKhoa == BangGiaKham.MaChuyenKhoa)
             .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
             .join(BacSi, BacSi.MaBacSi == LichLamViec.MaBacSi)
             .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
             .join(CaKham, CaKham.MaCaKham == LichPhongKham.MaCaKham))
    if trangThai:
        query = query.filter(DatLichKham.TrangThai == trangThai)
    if tuNgay:
        query = query.filter(LichPhongKham.NgayKham >= tuNgay)
    if denNgay:
        query = query.filter(LichPhongKham.NgayKham <= denNgay)
    if maBacSi:
        query = query.filter(LichLamViec.MaBacSi == maBacSi)
    if maBenhNhan:
        query = query.filter(DatLichKham.MaBenhNhan == maBenhNhan)
    if q and q.strip():
        mau = _mau_tim(q)
        query = query.filter(or_(_co(BenhNhan.HoTen, mau), _co(DatLichKham.MaDatLich, mau)))
    rows = _cat_trang(query.order_by(DatLichKham.NgayDat.desc(), DatLichKham.MaDatLich), response, trang, soDong).all()
    # Phí khám: hóa đơn phí khám của lượt (nếu có), không thì giá trong bảng giá. Chỉ để hiển thị, không ghi gì.
    hd = {h.MaDatLich: h for h in db.query(HoaDon).filter(HoaDon.MaDatLich.in_([r[0].MaDatLich for r in rows]), HoaDon.LoaiHoaDon == "Khám").all()} if rows else {}
    return [{"MaDatLich": b.MaDatLich, "MaBenhNhan": b.MaBenhNhan, "TenBenhNhan": bn, "BacSi": bs, "NgayKham": ngay, "CaKham": ca,
             "KhungGio": b.KhungGio.strftime("%H:%M"), "LyDoKham": b.LyDoKham, "TrangThai": b.TrangThai, "NgayDat": b.NgayDat,
             "ChuyenKhoa": ck, "PhiKham": float(hd[b.MaDatLich].TongTien if b.MaDatLich in hd else gia or 0),
             "ThanhToan": hd[b.MaDatLich].TrangThai if b.MaDatLich in hd else "Chưa thanh toán"}
            for b, bn, bs, ngay, ca, ck, gia in rows]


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


# --- YÊU CẦU HỖ TRỢ (chỉ đọc; trả lời và đóng yêu cầu là việc của nhân viên)
@router.get("/support-requests")
def get_support_requests_admin(response: Response, trangThai: Optional[str] = None, trang: int = Query(default=1, ge=1),
                               soDong: int = Query(default=200, ge=1, le=200), db: Session = Depends(get_db)):
    return danh_sach_ho_tro(db, response, trangThai, trang, soDong)


@router.get("/support-requests/{ma_yeu_cau}")
def get_support_request_admin(ma_yeu_cau: str, response: Response, db: Session = Depends(get_db)):
    ds = danh_sach_ho_tro(db, response, None, 1, 1, ma_yeu_cau=ma_yeu_cau)
    if not ds:
        raise HTTPException(status_code=404, detail="Không tìm thấy yêu cầu")
    return ds[0]

