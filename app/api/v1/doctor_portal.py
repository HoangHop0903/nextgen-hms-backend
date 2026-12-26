"""Cổng bác sĩ: tổng quan, lịch làm việc, hàng đợi, khám bệnh (phiếu khám + đơn thuốc + hóa đơn thuốc trong một giao dịch),
tra cứu bệnh nhân của mình, thống kê.

NGUYÊN TẮC QUYỀN: bác sĩ chỉ thao tác trên bệnh nhân/lượt khám thuộc LỊCH LÀM VIỆC CỦA CHÍNH MÌNH
(LichLamViec.MaBacSi -> DatLichKham). Không thuộc về mình thì trả 404 (che luôn việc đối tượng có tồn tại hay không)."""
import calendar
import datetime
import json
import math
from decimal import Decimal
from typing import Dict, List, Optional, Union

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.security import OAuth2PasswordBearer
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session

from app.api.v1.staff_portal import _co, _mau_tim, _phan_trang
from app.core.dat_lich import khoa_lich_phong
from app.core.database import get_db
from app.core.ho_so import chi_tiet_benh_nhan, dien_bien_sinh_hieu, lich_su_kham
from app.core.cls import cls_cua_ca
from app.core.kham_lam_sang import KhamLamSangReq, dong_kham_lam_sang, luu_kham_lam_sang
from app.core.tien_ich import bay_gio_vn, tao_ma
from app.core.xac_thuc import tai_khoan_tu_token
from app.models.models import (BacSi, BenhNhan, CaKham, ChiTietChiDinhCLS, ChiTietDonThuoc, ChiTietHoaDon, ChuyenKhoa, DatLichKham, DonThuoc, HoaDon,
                               HoSoBenhAn, ICD10, KhamLamSang, PhieuChiDinhCLS, LichLamViec, LichPhongKham, PhieuKham, PhieuKhamMoRong, PhieuTiepNhan, PhongKham, Thuoc)

router = APIRouter()
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login")

DA_TIEP_NHAN = "Đã tiếp nhận"
# Lượt đặt đã được duyệt: chỉ những lượt này mới cho bác sĩ thấy bệnh nhân (lượt "Chờ xác nhận" hoặc "Đã hủy" thì không)
TT_LUOT_HOP_LE = ("Đã xác nhận", DA_TIEP_NHAN, "Hoàn thành")
TT_DANG_CHO_KHAM = ("Chờ khám", "Đang khám")
TT_CLS_QUA_NGAY = ("Chờ kết quả", "Có kết quả")             # ca chờ kết quả cận lâm sàng có thể kéo qua buổi/ngày, vẫn hợp lệ
TT_HANG_DOI = TT_DANG_CHO_KHAM + ("Có kết quả",)            # hiện ở hàng đợi chính (Có kết quả: bệnh nhân quay lại, bác sĩ đọc kết quả)


def get_current_doctor(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)) -> BacSi:
    tk = tai_khoan_tu_token(token, db)
    if (tk.VaiTro or '').upper() != 'BACSI':
        raise HTTPException(status_code=403, detail='Chỉ tài khoản bác sĩ mới dùng được chức năng này')
    bs = db.query(BacSi).filter(BacSi.MaTaiKhoan == tk.MaTaiKhoan).first()
    if not bs:
        raise HTTPException(status_code=404, detail="Không tìm thấy hồ sơ bác sĩ")
    if not bs.TrangThai:
        raise HTTPException(status_code=403, detail="Hồ sơ bác sĩ đã bị khóa")
    return bs


# ------------------------------------------------------------------ Tiện ích
def _tuoi(ngay_sinh: Optional[datetime.date], hom_nay: datetime.date) -> Optional[int]:
    if not ngay_sinh:
        return None
    return hom_nay.year - ngay_sinh.year - ((hom_nay.month, hom_nay.day) < (ngay_sinh.month, ngay_sinh.day))


def _gio(t) -> Optional[str]:
    return t.strftime("%H:%M") if t else None


def _so_da_dat(db: Session, ds_lich_phong: list) -> dict:
    """Số lượt đã đặt (chưa hủy) theo lịch phòng, một truy vấn (cùng cách tính với view v_lich_con_cho)."""
    if not ds_lich_phong:
        return {}
    rows = (db.query(LichLamViec.MaLichPhong, func.count(DatLichKham.MaDatLich))
            .join(DatLichKham, DatLichKham.MaLichLamViec == LichLamViec.MaLichLamViec)
            .filter(LichLamViec.MaLichPhong.in_(set(ds_lich_phong)), DatLichKham.TrangThai != "Đã hủy")
            .group_by(LichLamViec.MaLichPhong).all())
    return {ma: n for ma, n in rows}


def _ca_dict(llv: LichLamViec, lp: LichPhongKham, ca: CaKham, ph: PhongKham, ck: ChuyenKhoa, so_da_dat: dict) -> dict:
    return {"MaLichLamViec": llv.MaLichLamViec, "MaLichPhong": lp.MaLichPhong, "NgayKham": lp.NgayKham, "CaKham": ca.TenCa,
            "GioBatDau": _gio(ca.GioBatDau), "GioKetThuc": _gio(ca.GioKetThuc), "MaPhong": ph.MaPhong, "TenPhong": ph.TenPhong,
            "Tang": ph.Tang, "Khu": ph.Khu, "ChuyenKhoa": ck.TenChuyenKhoa, "SoLuongToiDa": lp.SoLuongToiDa,
            "SoDaDat": so_da_dat.get(lp.MaLichPhong, 0)}


def _truy_van_ca(db: Session, doctor: BacSi):
    """Các ca làm việc của bác sĩ kèm ca, phòng, chuyên khoa (đã join sẵn)."""
    return (db.query(LichLamViec, LichPhongKham, CaKham, PhongKham, ChuyenKhoa)
            .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
            .join(CaKham, CaKham.MaCaKham == LichPhongKham.MaCaKham)
            .join(PhongKham, PhongKham.MaPhong == LichPhongKham.MaPhong)
            .join(ChuyenKhoa, ChuyenKhoa.MaChuyenKhoa == PhongKham.MaChuyenKhoa)
            .filter(LichLamViec.MaBacSi == doctor.MaBacSi))


def _luot_cua_toi(db: Session, doctor: BacSi, *cot):
    """Truy vấn gốc: các lượt đặt thuộc lịch làm việc của bác sĩ (đã join LichLamViec, LichPhongKham)."""
    return (db.query(*cot).select_from(DatLichKham)
            .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
            .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
            .filter(LichLamViec.MaBacSi == doctor.MaBacSi))


def _co_quyen_benh_nhan(db: Session, doctor: BacSi, ma_benh_nhan: str) -> bool:
    return _luot_cua_toi(db, doctor, DatLichKham.MaDatLich).filter(
        DatLichKham.MaBenhNhan == ma_benh_nhan, DatLichKham.TrangThai.in_(TT_LUOT_HOP_LE)).first() is not None


# ------------------------------------------------------------------ Hồ sơ cá nhân
@router.get("/me")
def get_my_info(doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    hom_nay = bay_gio_vn().date()
    dau_thang = hom_nay.replace(day=1)
    cuoi_thang = hom_nay.replace(day=calendar.monthrange(hom_nay.year, hom_nay.month)[1])
    tong, so_bn, thang = (_luot_cua_toi(
        db, doctor, func.count(DatLichKham.MaDatLich), func.count(func.distinct(DatLichKham.MaBenhNhan)),
        func.count(DatLichKham.MaDatLich).filter(LichPhongKham.NgayKham >= dau_thang, LichPhongKham.NgayKham <= cuoi_thang))
        .filter(DatLichKham.TrangThai == "Hoàn thành").one())
    return {"MaBacSi": doctor.MaBacSi, "HoTen": doctor.HoTen, "HocVi": doctor.HocVi, "SDT": doctor.SDT, "AnhDaiDien": doctor.AnhDaiDien,
            "Email": doctor.Email, "MaChuyenKhoa": doctor.MaChuyenKhoa, "ChuyenKhoa": doctor.chuyenkhoa.TenChuyenKhoa if doctor.chuyenkhoa else None,
            "MauKham": doctor.chuyenkhoa.MauKham if doctor.chuyenkhoa else None, "TapTaiNha": bool(doctor.TapTaiNha),
            "ThongKe": {"TongLuotDaKham": tong, "SoBenhNhan": so_bn, "LuotThangNay": thang}}


@router.get("/stats/monthly")
def thong_ke_theo_thang(thang: Optional[int] = Query(default=None, ge=1, le=12), nam: Optional[int] = Query(default=None, ge=2000, le=2100),
                        doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Số lượt khám hoàn thành mỗi ngày trong tháng (đủ mọi ngày, ngày không có lượt là 0) cho biểu đồ. Mặc định tháng hiện tại."""
    hom_nay = bay_gio_vn().date()
    thang, nam = thang or hom_nay.month, nam or hom_nay.year
    so_ngay = calendar.monthrange(nam, thang)[1]
    dau, cuoi = datetime.date(nam, thang, 1), datetime.date(nam, thang, so_ngay)
    rows = (_luot_cua_toi(db, doctor, LichPhongKham.NgayKham, func.count(DatLichKham.MaDatLich))
            .filter(DatLichKham.TrangThai == "Hoàn thành", LichPhongKham.NgayKham >= dau, LichPhongKham.NgayKham <= cuoi)
            .group_by(LichPhongKham.NgayKham).all())
    theo_ngay = {ngay: n for ngay, n in rows}
    ngay = [{"Ngay": dau + datetime.timedelta(days=i), "SoLuot": theo_ngay.get(dau + datetime.timedelta(days=i), 0)} for i in range(so_ngay)]
    return {"Thang": thang, "Nam": nam, "TongLuot": sum(x["SoLuot"] for x in ngay), "Ngay": ngay}


# ------------------------------------------------------------------ Tổng quan
@router.get("/overview")
def overview(doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    hom_nay = bay_gio_vn().date()
    dau_tuan = hom_nay - datetime.timedelta(days=hom_nay.weekday())  # thứ Hai
    cuoi_tuan = dau_tuan + datetime.timedelta(days=6)
    theo_tt = {tt: n for tt, n in (_luot_cua_toi(db, doctor, PhieuTiepNhan.TrangThai, func.count(PhieuTiepNhan.MaPhieuTiepNhan))
                                   .join(PhieuTiepNhan, PhieuTiepNhan.MaDatLich == DatLichKham.MaDatLich)
                                   .filter(LichPhongKham.NgayKham == hom_nay).group_by(PhieuTiepNhan.TrangThai).all())}
    chua_tiep_nhan = (_luot_cua_toi(db, doctor, func.count(DatLichKham.MaDatLich))
                      .filter(LichPhongKham.NgayKham == hom_nay, DatLichKham.TrangThai == "Đã xác nhận").scalar())
    tuan = (_luot_cua_toi(db, doctor, func.count(DatLichKham.MaDatLich))
            .filter(LichPhongKham.NgayKham >= dau_tuan, LichPhongKham.NgayKham <= cuoi_tuan, DatLichKham.TrangThai != "Đã hủy").scalar())
    ca = (_truy_van_ca(db, doctor).filter(LichPhongKham.NgayKham == hom_nay, LichLamViec.TrangThai == "HoatDong")
          .order_by(CaKham.GioBatDau).all())
    da_dat = _so_da_dat(db, [lp.MaLichPhong for _, lp, _, _, _ in ca])
    cho, dang, xong = theo_tt.get("Chờ khám", 0), theo_tt.get("Đang khám", 0), theo_tt.get("Hoàn thành", 0)
    cho_kq, co_kq = theo_tt.get("Chờ kết quả", 0), theo_tt.get("Có kết quả", 0)     # ca chờ/đã có kết quả cận lâm sàng
    return {"Ngay": hom_nay,
            "HomNay": {"ChoKham": cho, "DangKham": dang, "HoanThanh": xong, "ChuaTiepNhan": chua_tiep_nhan, "ChoKetQua": cho_kq, "CoKetQua": co_kq,
                       "Tong": cho + dang + xong + chua_tiep_nhan + cho_kq + co_kq},
            "TongLuotTuanNay": tuan, "TuanTu": dau_tuan, "TuanDen": cuoi_tuan,
            "CaTrucHomNay": [_ca_dict(*r, da_dat) for r in ca]}


# ------------------------------------------------------------------ Lịch làm việc
@router.get("/schedule")
def get_schedule(tuNgay: Optional[datetime.date] = None, denNgay: Optional[datetime.date] = None,
                 doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Các lượt đặt của bác sĩ (như cũ), lọc theo ngày khám tuNgay/denNgay (mặc định 7 ngày trước đến 30 ngày sau, tối đa 366 ngày); mỗi lượt kèm thông tin ca, phòng, sức chứa."""
    hom_nay = bay_gio_vn().date()
    if not tuNgay and not denNgay:
        tuNgay, denNgay = hom_nay - datetime.timedelta(days=7), hom_nay + datetime.timedelta(days=30)
    elif not tuNgay:
        tuNgay = denNgay - datetime.timedelta(days=30)
    elif not denNgay:
        denNgay = tuNgay + datetime.timedelta(days=30)
    if tuNgay > denNgay:
        raise HTTPException(status_code=422, detail="Ngày bắt đầu không được sau ngày kết thúc")
    if (denNgay - tuNgay).days > 366:
        raise HTTPException(status_code=422, detail="Chỉ xem tối đa 366 ngày mỗi lần")
    q = (db.query(DatLichKham, BenhNhan, LichLamViec, LichPhongKham, CaKham, PhongKham, ChuyenKhoa, PhieuKham.MaPhieuKham)
         .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
         .join(BenhNhan, BenhNhan.MaBenhNhan == DatLichKham.MaBenhNhan)
         .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
         .join(CaKham, CaKham.MaCaKham == LichPhongKham.MaCaKham)
         .join(PhongKham, PhongKham.MaPhong == LichPhongKham.MaPhong)
         .join(ChuyenKhoa, ChuyenKhoa.MaChuyenKhoa == PhongKham.MaChuyenKhoa)
         .outerjoin(PhieuTiepNhan, PhieuTiepNhan.MaDatLich == DatLichKham.MaDatLich)
         .outerjoin(PhieuKham, PhieuKham.MaPhieuTiepNhan == PhieuTiepNhan.MaPhieuTiepNhan)
         .filter(LichLamViec.MaBacSi == doctor.MaBacSi, DatLichKham.TrangThai.in_(TT_LUOT_HOP_LE)))
    q = q.filter(LichPhongKham.NgayKham >= tuNgay, LichPhongKham.NgayKham <= denNgay)
    rows = q.order_by(LichPhongKham.NgayKham, DatLichKham.KhungGio, DatLichKham.MaDatLich).all()
    da_dat = _so_da_dat(db, [lp.MaLichPhong for _, _, _, lp, _, _, _, _ in rows])
    return [{"MaDatLich": b.MaDatLich, "MaBenhNhan": b.MaBenhNhan, "TenBenhNhan": bn.HoTen, "GioiTinh": bn.GioiTinh, "NgayKham": lp.NgayKham,
             "CaKham": ca.TenCa, "KhungGio": b.KhungGio.strftime("%H:%M"), "LyDoKham": b.LyDoKham, "TrangThai": b.TrangThai,
             "MaPhieuKham": ma_pk, **{k: v for k, v in _ca_dict(llv, lp, ca, ph, ck, da_dat).items() if k not in ("NgayKham", "CaKham")}}
            for b, bn, llv, lp, ca, ph, ck, ma_pk in rows]


@router.get("/shifts")
def get_shifts(tuNgay: Optional[datetime.date] = None, denNgay: Optional[datetime.date] = None,
               doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Các ca làm việc (kể cả ca chưa có người đặt). Mặc định từ hôm nay đến 30 ngày sau; khoảng lọc tối đa 366 ngày."""
    tu = tuNgay or bay_gio_vn().date()
    den = denNgay or tu + datetime.timedelta(days=30)
    if tu > den:
        raise HTTPException(status_code=422, detail="Ngày bắt đầu không được sau ngày kết thúc")
    if (den - tu).days > 366:
        raise HTTPException(status_code=422, detail="Chỉ xem tối đa 366 ngày mỗi lần")
    rows = (_truy_van_ca(db, doctor).filter(LichPhongKham.NgayKham >= tu, LichPhongKham.NgayKham <= den, LichLamViec.TrangThai == "HoatDong")
            .order_by(LichPhongKham.NgayKham, CaKham.GioBatDau).all())
    da_dat = _so_da_dat(db, [lp.MaLichPhong for _, lp, _, _, _ in rows])
    return [_ca_dict(*r, da_dat) for r in rows]


@router.get("/schedule/{ma_lich_lam_viec}/patients")
def get_shift_patients(ma_lich_lam_viec: str, doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Bệnh nhân đã đặt của một ca của chính bác sĩ (ca của bác sĩ khác -> 404)."""
    ca = _truy_van_ca(db, doctor).filter(LichLamViec.MaLichLamViec == ma_lich_lam_viec).first()
    if not ca:
        raise HTTPException(status_code=404, detail="Không tìm thấy ca làm việc")
    hom_nay = bay_gio_vn().date()
    rows = (db.query(DatLichKham, BenhNhan, PhieuTiepNhan)
            .join(BenhNhan, BenhNhan.MaBenhNhan == DatLichKham.MaBenhNhan)
            .outerjoin(PhieuTiepNhan, PhieuTiepNhan.MaDatLich == DatLichKham.MaDatLich)
            .filter(DatLichKham.MaLichLamViec == ma_lich_lam_viec, DatLichKham.TrangThai.in_(TT_LUOT_HOP_LE))
            .order_by(DatLichKham.KhungGio, DatLichKham.MaDatLich).all())
    return {"Ca": _ca_dict(*ca, _so_da_dat(db, [ca[1].MaLichPhong])),
            "BenhNhan": [{"MaDatLich": b.MaDatLich, "MaBenhNhan": bn.MaBenhNhan, "HoTen": bn.HoTen, "Tuoi": _tuoi(bn.NgaySinh, hom_nay),
                          "GioiTinh": bn.GioiTinh, "KhungGio": _gio(b.KhungGio), "LyDoKham": b.LyDoKham, "TrangThai": b.TrangThai,
                          "CoCanhBaoDiUng": bool((bn.TienSuDiUng or "").strip()),
                          "MaPhieuTiepNhan": tn.MaPhieuTiepNhan if tn else None, "SoThuTu": tn.SoThuTu if tn else None,
                          "TrangThaiTiepNhan": tn.TrangThai if tn else None} for b, bn, tn in rows]}


# ------------------------------------------------------------------ Hàng đợi hôm nay
@router.get("/queue")
def get_queue(doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Bệnh nhân đã tiếp nhận hôm nay của riêng bác sĩ (Chờ khám / Đang khám) theo ca rồi số thứ tự; kèm cảnh báo dị ứng và tiền sử."""
    hom_nay = bay_gio_vn().date()
    rows = (db.query(PhieuTiepNhan, DatLichKham, BenhNhan, HoSoBenhAn.TienSuBenh, LichLamViec, LichPhongKham, CaKham, PhongKham, ChuyenKhoa)
            .join(DatLichKham, DatLichKham.MaDatLich == PhieuTiepNhan.MaDatLich)
            .join(BenhNhan, BenhNhan.MaBenhNhan == DatLichKham.MaBenhNhan)
            .outerjoin(HoSoBenhAn, HoSoBenhAn.MaBenhNhan == BenhNhan.MaBenhNhan)
            .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
            .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
            .join(CaKham, CaKham.MaCaKham == LichPhongKham.MaCaKham)
            .join(PhongKham, PhongKham.MaPhong == LichPhongKham.MaPhong)
            .join(ChuyenKhoa, ChuyenKhoa.MaChuyenKhoa == PhongKham.MaChuyenKhoa)
            .filter(LichLamViec.MaBacSi == doctor.MaBacSi, LichPhongKham.NgayKham == hom_nay,
                    PhieuTiepNhan.TrangThai.in_(TT_HANG_DOI))
            .order_by(case((PhieuTiepNhan.TrangThai == "Có kết quả", 0), else_=1), CaKham.GioBatDau, PhieuTiepNhan.SoThuTu).all())
    return [{"MaPhieuTiepNhan": tn.MaPhieuTiepNhan, "SoThuTu": tn.SoThuTu, "TrangThai": tn.TrangThai, "MaDatLich": b.MaDatLich,
             "KhungGio": _gio(b.KhungGio), "LyDoKham": b.LyDoKham, "NgayTiepNhan": tn.NgayTiepNhan,
             "MaBenhNhan": bn.MaBenhNhan, "HoTen": bn.HoTen, "Tuoi": _tuoi(bn.NgaySinh, hom_nay), "GioiTinh": bn.GioiTinh, "AnhDaiDien": bn.AnhDaiDien,
             "CanhBaoDiUng": bool((bn.TienSuDiUng or "").strip()), "TienSuDiUng": bn.TienSuDiUng, "TienSuBenh": tien_su,
             "CaKham": ca.TenCa, "GioBatDau": _gio(ca.GioBatDau), "GioKetThuc": _gio(ca.GioKetThuc), "TenPhong": ph.TenPhong, "Tang": ph.Tang,
             "Khu": ph.Khu, "ChuyenKhoa": ck.TenChuyenKhoa, "MaLichLamViec": llv.MaLichLamViec}
            for tn, b, bn, tien_su, llv, lp, ca, ph, ck in rows]


@router.put("/queue/{ma_phieu_tiep_nhan}/start")
def bat_dau_kham(ma_phieu_tiep_nhan: str, doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Chuyển phiếu tiếp nhận của chính bác sĩ từ 'Chờ khám' (hoặc 'Có kết quả': đọc kết quả cận lâm sàng) sang 'Đang khám'."""
    _lay_phieu_tiep_nhan(db, doctor, ma_phieu_tiep_nhan=ma_phieu_tiep_nhan)  # 404 nếu không thuộc về mình
    # cập nhật có điều kiện trong một câu lệnh: hai lần bấm đồng thời chỉ một lần thành công
    da_doi = (db.query(PhieuTiepNhan).filter(PhieuTiepNhan.MaPhieuTiepNhan == ma_phieu_tiep_nhan, PhieuTiepNhan.TrangThai.in_(("Chờ khám", "Có kết quả")))
              .update({"TrangThai": "Đang khám"}, synchronize_session=False))
    if not da_doi:
        db.rollback()
        raise HTTPException(status_code=409, detail="Chỉ bắt đầu khám được khi bệnh nhân đang 'Chờ khám' hoặc đã 'Có kết quả' cận lâm sàng")
    db.commit()
    return {"message": "Bắt đầu khám", "MaPhieuTiepNhan": ma_phieu_tiep_nhan, "TrangThai": "Đang khám"}


# ------------------------------------------------------------------ Bệnh nhân của bác sĩ
@router.get("/patients")
def ds_benh_nhan(response: Response, q: Optional[str] = Query(default=None, max_length=100), trang: int = Query(default=1, ge=1),
                 soDong: int = Query(default=20, ge=1, le=100), doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Chỉ bệnh nhân có lượt đã duyệt trong lịch của bác sĩ. Tìm theo tên / SĐT / mã. Tổng số dòng ở tiêu đề X-Tong-So."""
    gop = (_luot_cua_toi(db, doctor, DatLichKham.MaBenhNhan.label("ma"), func.count(DatLichKham.MaDatLich).label("so_luot"),
                         func.max(LichPhongKham.NgayKham).filter(DatLichKham.TrangThai == "Hoàn thành").label("kham_cuoi"))
           .filter(DatLichKham.TrangThai.in_(TT_LUOT_HOP_LE)).group_by(DatLichKham.MaBenhNhan).subquery())
    query = db.query(BenhNhan, gop.c.so_luot, gop.c.kham_cuoi).join(gop, gop.c.ma == BenhNhan.MaBenhNhan)
    if q and q.strip():
        mau = _mau_tim(q)
        query = query.filter(or_(_co(BenhNhan.HoTen, mau), _co(BenhNhan.SDT, mau), _co(BenhNhan.MaBenhNhan, mau)))
    rows = _phan_trang(query.order_by(BenhNhan.HoTen, BenhNhan.MaBenhNhan), trang, soDong, response).all()
    hom_nay = bay_gio_vn().date()
    return [{"MaBenhNhan": bn.MaBenhNhan, "HoTen": bn.HoTen, "NgaySinh": bn.NgaySinh, "Tuoi": _tuoi(bn.NgaySinh, hom_nay), "GioiTinh": bn.GioiTinh,
             "SDT": bn.SDT, "AnhDaiDien": bn.AnhDaiDien, "CanhBaoDiUng": bool((bn.TienSuDiUng or "").strip()), "SoLuotDat": so, "KhamGanNhat": cuoi}
            for bn, so, cuoi in rows]


@router.get("/patient/{ma_benh_nhan}")
def get_patient_details(ma_benh_nhan: str, doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Hồ sơ bệnh nhân đã có lượt duyệt với bác sĩ này (nếu không -> 404). Phiếu khám của bác sĩ khác trong bệnh viện chỉ hiện
    ngày, bác sĩ, chẩn đoán, kết luận và đơn thuốc; triệu chứng và ghi chú riêng được ẩn."""
    bn = db.query(BenhNhan).filter(BenhNhan.MaBenhNhan == ma_benh_nhan).first()
    if bn is None or not _co_quyen_benh_nhan(db, doctor, ma_benh_nhan):
        raise HTTPException(status_code=404, detail="Không tìm thấy bệnh nhân")
    lich_su = lich_su_kham(db, bn.MaBenhNhan, day_du=True)
    ket_qua = chi_tiet_benh_nhan(db, bn, lich_su=lich_su)
    don_thuoc = []
    for hien, goc in zip(ket_qua["LichSuKham"], lich_su):  # cùng thứ tự
        cua_toi = goc["_ma_bac_si"] == doctor.MaBacSi
        hien["LaCuaToi"] = cua_toi
        if not cua_toi:
            hien["TrieuChung"] = None
            hien["LamSang"], hien["CanLamSang"] = None, None     # khám lâm sàng và kết quả cận lâm sàng của bác sĩ khác: ẩn (cùng nguyên tắc với triệu chứng)
        d = goc["_don"]
        if d:
            don_thuoc.append({"MaDonThuoc": d["MaDonThuoc"], "MaPhieuKham": d["MaPhieuKham"], "NgayKe": d["NgayKe"], "BacSiKham": goc["BacSiKham"],
                              "LaCuaToi": cua_toi, "GhiChu": d["GhiChu"] if cua_toi else None, "ChiTiet": d["ChiTiet"]})
    ket_qua["BenhNhan"]["Tuoi"] = _tuoi(bn.NgaySinh, bay_gio_vn().date())
    ket_qua["CanhBaoDiUng"] = {"CoCanhBao": bool((bn.TienSuDiUng or "").strip()), "NoiDung": bn.TienSuDiUng}
    ket_qua["DonThuoc"] = don_thuoc
    return ket_qua


@router.get("/patient/{ma_benh_nhan}/vitals-history")
def get_patient_vitals_history(ma_benh_nhan: str, doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Cùng quyền với hồ sơ bệnh nhân (không có lượt đã duyệt -> 404). Gồm số đo của mọi bác sĩ, CHỈ con số (chủ dự án chốt 26/12/2026)."""
    bn = db.query(BenhNhan).filter(BenhNhan.MaBenhNhan == ma_benh_nhan).first()
    if bn is None or not _co_quyen_benh_nhan(db, doctor, ma_benh_nhan):
        raise HTTPException(status_code=404, detail="Không tìm thấy bệnh nhân")
    return dien_bien_sinh_hieu(db, bn, bay_gio_vn().date())


# ------------------------------------------------------------------ Thuốc
# Bác sĩ chỉ chọn thuốc có sẵn đang hoạt động; thêm thuốc và đặt giá là việc của quản trị (admin_portal).
@router.get("/medicines")
def get_medicines(q: Optional[str] = Query(default=None, max_length=100), soDong: int = Query(default=500, ge=1, le=1000),
                  doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    query = db.query(Thuoc).filter(Thuoc.TrangThai.is_(True))
    if q and q.strip():
        mau = _mau_tim(q)
        query = query.filter(or_(_co(Thuoc.TenThuoc, mau), _co(Thuoc.MaThuoc, mau)))
    return [{"MaThuoc": t.MaThuoc, "TenThuoc": t.TenThuoc, "DonViTinh": t.DonViTinh, "CachDung": t.CachDung}
            for t in query.order_by(Thuoc.TenThuoc, Thuoc.MaThuoc).limit(soDong).all()]


# ------------------------------------------------------------------ Khám bệnh
def _lay_phieu_tiep_nhan(db: Session, doctor: BacSi, ma_phieu_tiep_nhan: str = None, ma_dat_lich: str = None) -> Optional[PhieuTiepNhan]:
    """Phiếu tiếp nhận (hoặc None nếu lượt của mình chưa tiếp nhận) của lượt thuộc lịch của chính bác sĩ; lượt không thuộc về mình -> 404.
    Chỉ khám lượt của hôm nay (giờ Việt Nam). Thứ tự khóa chung với cổng bệnh nhân/nhân viên (tránh bế tắc):
    lịch phòng (advisory) -> PhieuTiepNhan -> DatLichKham -> HoaDon."""
    if ma_phieu_tiep_nhan:
        dk = PhieuTiepNhan.MaPhieuTiepNhan == ma_phieu_tiep_nhan
    else:
        dk = DatLichKham.MaDatLich == ma_dat_lich
    ma = (db.query(PhieuTiepNhan.MaPhieuTiepNhan, LichLamViec.MaLichPhong, LichPhongKham.NgayKham, PhieuTiepNhan.TrangThai).select_from(DatLichKham)
          .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
          .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
          .outerjoin(PhieuTiepNhan, PhieuTiepNhan.MaDatLich == DatLichKham.MaDatLich)
          .filter(LichLamViec.MaBacSi == doctor.MaBacSi, dk).first())
    if not ma:
        raise HTTPException(status_code=404, detail="Lượt khám không tồn tại hoặc không thuộc bác sĩ này")
    ma_ptn, ma_lp, ngay_kham, tt_ptn = ma
    if ma_ptn is None:
        return None
    qua_ngay_hop_le = tt_ptn in TT_CLS_QUA_NGAY or (tt_ptn == "Đang khám" and db.query(PhieuChiDinhCLS.MaChiDinh).filter(PhieuChiDinhCLS.MaPhieuTiepNhan == ma_ptn).first() is not None)
    if ngay_kham != bay_gio_vn().date() and not qua_ngay_hop_le:   # ca có cận lâm sàng (chờ kết quả, có kết quả, hoặc đã đọc kết quả) được kéo qua ngày để hoàn tất
        raise HTTPException(status_code=409, detail="Chỉ khám được lượt của hôm nay; liên hệ nhân viên quầy để xử lý lượt các ngày khác")
    khoa_lich_phong(db, ma_lp)
    ptn = db.query(PhieuTiepNhan).filter(PhieuTiepNhan.MaPhieuTiepNhan == ma_ptn).with_for_update().one()
    db.query(DatLichKham.MaDatLich).filter(DatLichKham.MaDatLich == ptn.MaDatLich).with_for_update().one()
    return ptn


def _kiem_tra_co_the_kham(db: Session, ptn: Optional[PhieuTiepNhan]) -> DatLichKham:
    """Chỉ khám khi lượt đã tiếp nhận, đang chờ/đang khám và chưa có phiếu khám (chưa khám xong thì không khám lại)."""
    if ptn is None:
        raise HTTPException(status_code=409, detail="Lượt khám chưa được tiếp nhận")
    if db.query(PhieuKham.MaPhieuKham).filter(PhieuKham.MaPhieuTiepNhan == ptn.MaPhieuTiepNhan).first() or ptn.TrangThai == "Hoàn thành":
        raise HTTPException(status_code=409, detail="Lượt khám này đã có phiếu khám")
    if ptn.TrangThai == "Chờ kết quả":
        raise HTTPException(status_code=409, detail="Ca đang chờ kết quả cận lâm sàng; hãy đợi có kết quả (hoặc hủy các chỉ định chưa làm) rồi hoàn tất khám")
    if ptn.TrangThai not in TT_HANG_DOI:
        raise HTTPException(status_code=409, detail="Lượt khám đã bị hủy hoặc không còn ở trạng thái chờ khám")
    con_cho = (db.query(func.count(ChiTietChiDinhCLS.MaCTCD)).join(PhieuChiDinhCLS, PhieuChiDinhCLS.MaChiDinh == ChiTietChiDinhCLS.MaChiDinh)
               .filter(PhieuChiDinhCLS.MaPhieuTiepNhan == ptn.MaPhieuTiepNhan, ChiTietChiDinhCLS.TrangThai == "ChoThucHien").scalar() or 0)
    if con_cho:
        raise HTTPException(status_code=409, detail="Còn %d chỉ định cận lâm sàng chưa có kết quả; hãy chờ kết quả hoặc hủy chỉ định chưa làm trước khi hoàn tất khám" % con_cho)
    booking = db.query(DatLichKham).filter(DatLichKham.MaDatLich == ptn.MaDatLich).one()
    if booking.TrangThai != DA_TIEP_NHAN:
        raise HTTPException(status_code=409, detail="Lượt khám chưa được tiếp nhận hoặc đã hoàn thành")
    return booking


def _cat(s: Optional[str]) -> Optional[str]:
    return (s or "").strip() or None


class ConsultationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    MaDatLich: str = Field(max_length=10)
    TrieuChung: Optional[str] = Field(default=None, max_length=255)
    ChanDoan: Optional[str] = Field(default=None, max_length=255)
    KetLuan: Optional[str] = Field(default=None, max_length=255)

    @model_validator(mode="after")
    def co_chan_doan_hoac_ket_luan(self):
        self.ChanDoan, self.KetLuan = _cat(self.ChanDoan), _cat(self.KetLuan)
        if not self.ChanDoan and not self.KetLuan:
            raise ValueError("Phiếu khám phải có chẩn đoán hoặc kết luận")
        return self


def _tao_phieu_kham(db: Session, ptn: PhieuTiepNhan, bay_gio: datetime.datetime, trieu_chung, chan_doan, ket_luan, ghi_chu, them: Optional[dict] = None) -> PhieuKham:
    them = them or {}
    pk = PhieuKham(MaPhieuKham=tao_ma("PK"), MaPhieuTiepNhan=ptn.MaPhieuTiepNhan, NgayKham=max(bay_gio, ptn.NgayTiepNhan),
                   TrieuChung=_cat(trieu_chung), ChanDoan=chan_doan, KetLuan=ket_luan, GhiChu=ghi_chu,
                   MaICD=them.get("MaICD"), HuongXuTri=_cat(them.get("HuongXuTri")), LoiDan=_cat(them.get("LoiDan")), NgayTaiKham=them.get("NgayTaiKham"))
    db.add(pk)
    db.flush()  # trigger CSDL chuyển phiếu tiếp nhận và lượt đặt sang 'Hoàn thành' (RB-42)
    return pk


@router.post("/consultation")
def create_consultation(req: ConsultationRequest, doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Lập phiếu khám cho lượt đã được tiếp nhận (chưa có đơn thuốc; muốn khám + kê đơn một lần dùng /consultation/complete)."""
    ptn = _lay_phieu_tiep_nhan(db, doctor, ma_dat_lich=req.MaDatLich)
    _kiem_tra_co_the_kham(db, ptn)
    pk = _tao_phieu_kham(db, ptn, bay_gio_vn(), req.TrieuChung, req.ChanDoan, req.KetLuan, "Được tạo từ cổng bác sĩ")
    db.commit()
    return {"message": "Lưu phiếu khám thành công", "MaPhieuKham": pk.MaPhieuKham}


class PrescriptionDetailReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    MaThuoc: str = Field(max_length=10)
    SoLuong: int = Field(gt=0, le=9999)
    LieuDung: str = Field(default="", max_length=255)
    SoNgayDung: int = Field(gt=0, le=365)


def _tao_don_thuoc(db: Session, pk: PhieuKham, ma_dat_lich: str, ghi_chu: Optional[str], chi_tiet: List[PrescriptionDetailReq],
                   bay_gio: datetime.datetime) -> tuple:
    """Đơn thuốc + hóa đơn 'Thuốc' (một dòng mỗi thuốc, đơn giá chụp từ giá thuốc hiện hành; số tiền do client gửi không có chỗ nhận).
    Chỉ flush, người gọi commit. Trả (đơn, hóa đơn)."""
    ma_thuoc = [c.MaThuoc for c in chi_tiet]
    if len(set(ma_thuoc)) != len(ma_thuoc):
        raise HTTPException(status_code=422, detail="Mỗi thuốc chỉ xuất hiện một lần trong đơn")
    thuoc = {t.MaThuoc: t for t in db.query(Thuoc).filter(Thuoc.MaThuoc.in_(ma_thuoc)).all()}
    for m in ma_thuoc:
        if m not in thuoc or not thuoc[m].TrangThai:
            raise HTTPException(status_code=400, detail="Thuốc %s không tồn tại hoặc đã ngừng sử dụng" % m)
    dt = DonThuoc(MaDonThuoc=tao_ma("DT"), MaPhieuKham=pk.MaPhieuKham, NgayKe=max(bay_gio, pk.NgayKham), GhiChu=_cat(ghi_chu))
    db.add(dt)
    db.flush()  # thứ tự chèn tường minh: trigger CSDL kiểm tra đơn thuốc đã có trước khi lập hóa đơn thuốc
    dong = []
    for c in chi_tiet:
        ct = ChiTietDonThuoc(MaCTDT=tao_ma("CD"), MaDonThuoc=dt.MaDonThuoc, MaThuoc=c.MaThuoc, SoLuong=c.SoLuong, LieuDung=_cat(c.LieuDung), SoNgayDung=c.SoNgayDung)
        db.add(ct)
        dong.append(ct)
    db.flush()
    hd = HoaDon(MaHoaDon=tao_ma("HD"), MaDatLich=ma_dat_lich, LoaiHoaDon="Thuốc", TongTien=Decimal(0), NgayLap=max(bay_gio, dt.NgayKe), TrangThai="Chưa thanh toán")
    db.add(hd)
    db.flush()
    for ct in dong:
        db.add(ChiTietHoaDon(MaCTHD=tao_ma("CT"), MaHoaDon=hd.MaHoaDon, MaCTDT=ct.MaCTDT, SoLuong=ct.SoLuong, DonGia=thuoc[ct.MaThuoc].GiaThuoc))
    return dt, hd


class PrescriptionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    MaPhieuKham: str = Field(max_length=10)
    GhiChu: Optional[str] = Field(default=None, max_length=255)
    ChiTiet: List[PrescriptionDetailReq] = Field(min_length=1, max_length=50)


@router.post("/prescription")
def create_prescription(req: PrescriptionRequest, doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Kê đơn cho phiếu khám của chính bác sĩ (mỗi phiếu một đơn) và lập hóa đơn 'Thuốc'. Tiền khám đã có hóa đơn 'Khám' riêng từ lúc đặt lịch."""
    truy_van = (db.query(PhieuKham, PhieuTiepNhan.MaDatLich, LichLamViec.MaLichPhong)
                .join(PhieuTiepNhan, PhieuTiepNhan.MaPhieuTiepNhan == PhieuKham.MaPhieuTiepNhan)
                .join(DatLichKham, DatLichKham.MaDatLich == PhieuTiepNhan.MaDatLich)
                .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
                .filter(PhieuKham.MaPhieuKham == req.MaPhieuKham, LichLamViec.MaBacSi == doctor.MaBacSi))
    row = truy_van.first()
    if not row:
        raise HTTPException(status_code=403, detail="Phiếu khám không hợp lệ hoặc không thuộc về bác sĩ này")
    khoa_lich_phong(db, row[2])  # thứ tự khóa chung: lịch phòng -> phiếu -> lượt đặt -> hóa đơn
    pk, ma_dat_lich, _ = truy_van.with_for_update(of=PhieuKham).one()
    if db.query(DonThuoc.MaDonThuoc).filter(DonThuoc.MaPhieuKham == pk.MaPhieuKham).first():
        raise HTTPException(status_code=409, detail="Phiếu khám này đã có đơn thuốc")
    dt, hd = _tao_don_thuoc(db, pk, ma_dat_lich, req.GhiChu, req.ChiTiet, bay_gio_vn())
    db.commit()
    db.refresh(hd)
    return {"message": "Kê đơn thuốc thành công", "MaDonThuoc": dt.MaDonThuoc, "MaHoaDon": hd.MaHoaDon, "TongTien": float(hd.TongTien)}


class PrescriptionInlineReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    GhiChu: Optional[str] = Field(default=None, max_length=255)
    Dong: List[PrescriptionDetailReq] = Field(min_length=1, max_length=50)


class MoRongReq(BaseModel):
    """Phần hỏi bệnh, sinh hiệu, khám chuyên khoa theo mẫu khám của chuyên khoa (khóa-giá trị chữ hoặc số)."""
    model_config = ConfigDict(extra="forbid")
    MauKham: str = Field(pattern=r"^PK-[A-Z]{2,4}$")
    DuLieu: Dict[str, Union[str, int, float]] = Field(max_length=60)

    @model_validator(mode="after")
    def gon(self):
        gon = {}
        for k, v in self.DuLieu.items():
            if not (1 <= len(k) <= 40) or not k.replace("_", "").isalnum():
                raise ValueError("Tên trường không hợp lệ: %s" % k[:40])
            if isinstance(v, float) and not math.isfinite(v):
                raise ValueError("Trường %s không phải số hợp lệ" % k)
            if isinstance(v, str):
                v = v.strip()
                if len(v) > 1000:
                    raise ValueError("Trường %s quá dài (tối đa 1000 ký tự)" % k)
                if not v:
                    continue
            gon[k] = v
        if len(json.dumps(gon, ensure_ascii=False)) > 7500:   # đo đúng độ dài chuỗi JSON sẽ lưu (CSDL giới hạn 8000)
            raise ValueError("Nội dung khám quá dài")
        self.DuLieu = gon
        return self


class CompleteConsultationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    MaPhieuTiepNhan: str = Field(max_length=10)
    TrieuChung: Optional[str] = Field(default=None, max_length=255)
    ChanDoan: Optional[str] = Field(default=None, max_length=255)
    KetLuan: Optional[str] = Field(default=None, max_length=255)
    GhiChu: Optional[str] = Field(default=None, max_length=255)
    DonThuoc: Optional[PrescriptionInlineReq] = None
    MoRong: Optional[MoRongReq] = None
    # phiếu khám chi tiết (tùy chọn): chẩn đoán xác định theo ICD-10, hướng xử trí, lời dặn, hẹn tái khám, và khám lâm sàng nếu chưa lưu trước
    MaICD: Optional[str] = Field(default=None, max_length=10, pattern=r"^[A-Z][0-9]{2}(\.[0-9A-Z]{1,4})?$")
    HuongXuTri: Optional[str] = Field(default=None, max_length=500)
    LoiDan: Optional[str] = Field(default=None, max_length=1000)
    NgayTaiKham: Optional[datetime.date] = None
    KhamLamSang: Optional[KhamLamSangReq] = None

    @model_validator(mode="after")
    def co_chan_doan_hoac_ket_luan(self):
        self.ChanDoan, self.KetLuan = _cat(self.ChanDoan), _cat(self.KetLuan)
        if not self.ChanDoan and not self.KetLuan:
            raise ValueError("Phiếu khám phải có chẩn đoán hoặc kết luận")
        return self


@router.post("/consultation/complete")
def hoan_thanh_kham(req: CompleteConsultationRequest, doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Hoàn thành khám trong MỘT giao dịch: phiếu khám + (tùy chọn) đơn thuốc + hóa đơn 'Thuốc' + chuyển trạng thái tiếp nhận/lượt đặt.
    Lỗi ở bất kỳ bước nào thì không lưu gì cả."""
    ptn = _lay_phieu_tiep_nhan(db, doctor, ma_phieu_tiep_nhan=req.MaPhieuTiepNhan)
    booking = _kiem_tra_co_the_kham(db, ptn)
    bay_gio = bay_gio_vn()
    if req.MoRong:
        mau = doctor.chuyenkhoa.MauKham if doctor.chuyenkhoa else None
        if mau and req.MoRong.MauKham != mau:
            raise HTTPException(status_code=422, detail="Mẫu khám %s không đúng với chuyên khoa của bác sĩ (%s)" % (req.MoRong.MauKham, mau))
    if req.MaICD and db.get(ICD10, req.MaICD) is None:
        raise HTTPException(status_code=422, detail="Mã ICD-10 %s không có trong danh mục" % req.MaICD)
    if req.NgayTaiKham and req.NgayTaiKham < bay_gio.date():
        raise HTTPException(status_code=422, detail="Ngày tái khám không được trước hôm nay")
    if req.KhamLamSang is not None:
        try:
            luu_kham_lam_sang(db, ptn.MaPhieuTiepNhan, req.KhamLamSang, doctor.MaTaiKhoan)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))
    pk = _tao_phieu_kham(db, ptn, bay_gio, req.TrieuChung, req.ChanDoan, req.KetLuan, _cat(req.GhiChu),
                         {"MaICD": req.MaICD, "HuongXuTri": req.HuongXuTri, "LoiDan": req.LoiDan, "NgayTaiKham": req.NgayTaiKham})
    if req.MoRong and req.MoRong.DuLieu:
        db.add(PhieuKhamMoRong(MaPhieuKham=pk.MaPhieuKham, MauKham=req.MoRong.MauKham, DuLieu=req.MoRong.DuLieu))
        db.flush()
    dt = hd = None
    if req.DonThuoc:
        dt, hd = _tao_don_thuoc(db, pk, booking.MaDatLich, req.DonThuoc.GhiChu, req.DonThuoc.Dong, bay_gio)
    db.commit()  # các trigger kiểm cuối giao dịch (RB-37, RB-43) chạy ở đây
    if hd is not None:
        db.refresh(hd)
    return {"message": "Hoàn thành khám", "MaPhieuKham": pk.MaPhieuKham, "MaDatLich": booking.MaDatLich, "TrangThai": "Hoàn thành",
            "MaDonThuoc": dt.MaDonThuoc if dt else None, "MaHoaDon": hd.MaHoaDon if hd else None, "TongTien": float(hd.TongTien) if hd else None}


# ------------------------------------------------------------------ Lịch sử khám của tôi
def _truy_van_luot_da_kham(db: Session, doctor: BacSi, *cot):
    return (_luot_cua_toi(db, doctor, *cot).join(PhieuTiepNhan, PhieuTiepNhan.MaDatLich == DatLichKham.MaDatLich)
            .join(PhieuKham, PhieuKham.MaPhieuTiepNhan == PhieuTiepNhan.MaPhieuTiepNhan).join(BenhNhan, BenhNhan.MaBenhNhan == DatLichKham.MaBenhNhan))


@router.get("/visits")
def lich_su_kham_cua_toi(response: Response, tuNgay: Optional[datetime.date] = None, denNgay: Optional[datetime.date] = None, q: Optional[str] = Query(default=None, max_length=100),
                         trang: int = Query(default=1, ge=1), soDong: int = Query(default=20, ge=1, le=100), doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Các lượt đã khám xong của chính bác sĩ, mới nhất trước. Lọc theo khoảng ngày khám, tìm theo tên / mã bệnh nhân. Tổng ở X-Tong-So."""
    query = _truy_van_luot_da_kham(db, doctor, PhieuKham, BenhNhan, LichPhongKham.NgayKham, DatLichKham.MaDatLich)
    if tuNgay:
        query = query.filter(LichPhongKham.NgayKham >= tuNgay)
    if denNgay:
        query = query.filter(LichPhongKham.NgayKham <= denNgay)
    if q and q.strip():
        mau = _mau_tim(q)
        query = query.filter(or_(_co(BenhNhan.HoTen, mau), _co(BenhNhan.MaBenhNhan, mau), _co(PhieuKham.MaPhieuKham, mau)))
    rows = _phan_trang(query.order_by(LichPhongKham.NgayKham.desc(), PhieuKham.NgayKham.desc(), PhieuKham.MaPhieuKham), trang, soDong, response).all()
    return [{"MaPhieuKham": pk.MaPhieuKham, "MaDatLich": ma_dl, "NgayKham": ngay, "MaBenhNhan": bn.MaBenhNhan, "HoTen": bn.HoTen, "ChuyenKhoa": doctor.chuyenkhoa.TenChuyenKhoa if doctor.chuyenkhoa else None,
             "ChanDoan": pk.ChanDoan, "TrangThai": "Đã hoàn tất"} for pk, bn, ngay, ma_dl in rows]


@router.get("/visits/{ma_phieu_kham}")
def chi_tiet_luot_kham(ma_phieu_kham: str, doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Chi tiết một lượt đã khám của chính bác sĩ: phiếu khám, phần mở rộng theo mẫu khám, đơn thuốc. Lượt của người khác -> 404."""
    row = _truy_van_luot_da_kham(db, doctor, PhieuKham, BenhNhan, LichPhongKham.NgayKham).filter(PhieuKham.MaPhieuKham == ma_phieu_kham).first()
    if not row:
        raise HTTPException(status_code=404, detail="Không tìm thấy lượt khám")
    pk, bn, ngay = row
    mr = db.get(PhieuKhamMoRong, pk.MaPhieuKham)
    dt = db.query(DonThuoc).filter(DonThuoc.MaPhieuKham == pk.MaPhieuKham).first()
    dong = []
    if dt:
        dong = [{"TenThuoc": ten, "DonViTinh": dvt, "SoLuong": ct.SoLuong, "LieuDung": ct.LieuDung, "SoNgayDung": ct.SoNgayDung}
                for ct, ten, dvt in db.query(ChiTietDonThuoc, Thuoc.TenThuoc, Thuoc.DonViTinh).join(Thuoc, Thuoc.MaThuoc == ChiTietDonThuoc.MaThuoc)
                .filter(ChiTietDonThuoc.MaDonThuoc == dt.MaDonThuoc).order_by(ChiTietDonThuoc.MaCTDT)]
    icd = db.get(ICD10, pk.MaICD) if pk.MaICD else None
    return {"MaPhieuKham": pk.MaPhieuKham, "NgayKham": ngay, "BenhNhan": {"MaBenhNhan": bn.MaBenhNhan, "HoTen": bn.HoTen, "NgaySinh": bn.NgaySinh, "GioiTinh": bn.GioiTinh, "SDT": bn.SDT},
            "TrieuChung": pk.TrieuChung, "ChanDoan": pk.ChanDoan, "KetLuan": pk.KetLuan, "GhiChu": pk.GhiChu,
            "MaICD": pk.MaICD, "TenICD": icd.TenBenh if icd else None, "HuongXuTri": pk.HuongXuTri, "LoiDan": pk.LoiDan, "NgayTaiKham": pk.NgayTaiKham,
            "KhamLamSang": dong_kham_lam_sang(db.get(KhamLamSang, pk.MaPhieuTiepNhan)),
            "CanLamSang": cls_cua_ca(db, pk.MaPhieuTiepNhan),
            "MoRong": {"MauKham": mr.MauKham, "DuLieu": mr.DuLieu} if mr else None,
            "DonThuoc": {"MaDonThuoc": dt.MaDonThuoc, "NgayKe": dt.NgayKe, "GhiChu": dt.GhiChu, "ChiTiet": dong} if dt else None}
