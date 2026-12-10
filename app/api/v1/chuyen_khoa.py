"""Đề nghị chuyển chuyên khoa (bác sĩ gợi ý bệnh nhân đi khám khoa khác sau một phiếu khám).

  bac_si   (/doctor)  : danh sách khoa có thể chuyển tới, tạo / xem / hủy đề nghị trên lượt khám của CHÍNH MÌNH
  benh_nhan(/patient) : xem các đề nghị của mình

KHÔNG tự đặt lịch và KHÔNG tạo hóa đơn: bệnh nhân tự đặt lịch mới theo quy trình thường. Trạng thái tính khi đọc:
  Đã hủy (bác sĩ hủy) > Đã đặt (bệnh nhân đã đặt lịch còn hiệu lực ở khoa đó sau khi có đề nghị) > Hết hạn (quá HanDen) > Chờ đặt."""
import datetime
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.v1.doctor_portal import _truy_van_luot_da_kham, get_current_doctor
from app.api.v1.patient_portal import DA_HUY, get_current_patient
from app.core.database import get_db
from app.core.tien_ich import bay_gio_vn, tao_ma
from app.models.chuyen_khoa import DeNghiChuyenKhoa
from app.models.models import BacSi, BenhNhan, ChuyenKhoa, DatLichKham, LichLamViec, PhieuKham

bac_si = APIRouter()
benh_nhan = APIRouter()

SO_NGAY_HIEU_LUC = 30
SO_NGAY_HIEN_CHO_BENH_NHAN = 90


def _trang_thai(db: Session, dn: DeNghiChuyenKhoa, hom_nay: datetime.date) -> str:
    if dn.DaHuy:
        return "Đã hủy"
    da_dat = (db.query(DatLichKham.MaDatLich).join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
              .join(BacSi, BacSi.MaBacSi == LichLamViec.MaBacSi)
              .filter(DatLichKham.MaBenhNhan == dn.MaBenhNhan, BacSi.MaChuyenKhoa == dn.MaChuyenKhoaDen,
                      DatLichKham.TrangThai != DA_HUY, DatLichKham.NgayDat >= dn.NgayTao).first())
    if da_dat:
        return "Đã đặt"
    return "Hết hạn" if hom_nay > dn.HanDen else "Chờ đặt"


def _dong(db: Session, dn: DeNghiChuyenKhoa, ten_khoa: str, ten_bs: str, hom_nay: datetime.date) -> dict:
    return {"MaDeNghi": dn.MaDeNghi, "MaPhieuKham": dn.MaPhieuKham, "MaChuyenKhoa": dn.MaChuyenKhoaDen, "TenChuyenKhoa": ten_khoa, "LyDo": dn.LyDo,
            "TenBacSi": ten_bs, "NgayTao": dn.NgayTao, "HanDen": dn.HanDen, "TrangThai": _trang_thai(db, dn, hom_nay)}


# ====================================================================== Bác sĩ
@bac_si.get("/referral-targets")
def khoa_co_the_chuyen(doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Các chuyên khoa đang hoạt động, có ít nhất một bác sĩ đang hoạt động, trừ khoa của chính bác sĩ."""
    ds = (db.query(ChuyenKhoa).join(BacSi, BacSi.MaChuyenKhoa == ChuyenKhoa.MaChuyenKhoa)
          .filter(ChuyenKhoa.TrangThai.is_(True), BacSi.TrangThai.is_(True), ChuyenKhoa.MaChuyenKhoa != doctor.MaChuyenKhoa)
          .group_by(ChuyenKhoa.MaChuyenKhoa).order_by(ChuyenKhoa.TenChuyenKhoa).all())
    return [{"MaChuyenKhoa": k.MaChuyenKhoa, "TenChuyenKhoa": k.TenChuyenKhoa} for k in ds]


def _luot_cua_toi_theo_phieu(db: Session, doctor: BacSi, ma_phieu: str):
    row = _truy_van_luot_da_kham(db, doctor, PhieuKham, BenhNhan).filter(PhieuKham.MaPhieuKham == ma_phieu).first()
    if not row:
        raise HTTPException(status_code=404, detail="Không tìm thấy lượt khám")   # lượt của người khác cũng trả 404
    return row


@bac_si.get("/referrals")
def ds_de_nghi_cua_luot_kham(MaPhieuKham: str = Query(min_length=1, max_length=10), doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    _luot_cua_toi_theo_phieu(db, doctor, MaPhieuKham)
    hom_nay = bay_gio_vn().date()
    rows = (db.query(DeNghiChuyenKhoa, ChuyenKhoa.TenChuyenKhoa, BacSi.HoTen).join(ChuyenKhoa, ChuyenKhoa.MaChuyenKhoa == DeNghiChuyenKhoa.MaChuyenKhoaDen)
            .join(BacSi, BacSi.MaBacSi == DeNghiChuyenKhoa.MaBacSi).filter(DeNghiChuyenKhoa.MaPhieuKham == MaPhieuKham)
            .order_by(DeNghiChuyenKhoa.NgayTao.desc()).all())
    return [_dong(db, dn, tk, tb, hom_nay) for dn, tk, tb in rows]


class DeNghiReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    MaPhieuKham: str = Field(min_length=1, max_length=10)
    MaChuyenKhoa: str = Field(min_length=1, max_length=10)
    LyDo: str = Field(min_length=1, max_length=255)


@bac_si.post("/referrals")
def tao_de_nghi(req: DeNghiReq, doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    ly_do = req.LyDo.strip()
    if not ly_do:
        raise HTTPException(status_code=422, detail="Vui lòng ghi lý do đề nghị chuyển khoa")
    pk, bn = _luot_cua_toi_theo_phieu(db, doctor, req.MaPhieuKham)
    if req.MaChuyenKhoa == doctor.MaChuyenKhoa:
        raise HTTPException(status_code=422, detail="Không thể đề nghị chuyển về chính chuyên khoa của bác sĩ")
    khoa = db.get(ChuyenKhoa, req.MaChuyenKhoa)
    if not khoa or not khoa.TrangThai:
        raise HTTPException(status_code=422, detail="Chuyên khoa không tồn tại hoặc đã ngừng hoạt động")
    co_bs = db.query(func.count(BacSi.MaBacSi)).filter(BacSi.MaChuyenKhoa == khoa.MaChuyenKhoa, BacSi.TrangThai.is_(True)).scalar()
    if not co_bs:
        raise HTTPException(status_code=422, detail="Chuyên khoa này hiện chưa có bác sĩ nhận khám")
    bay_gio = bay_gio_vn()
    dn = DeNghiChuyenKhoa(MaDeNghi=tao_ma("DN"), MaPhieuKham=pk.MaPhieuKham, MaBenhNhan=bn.MaBenhNhan, MaBacSi=doctor.MaBacSi, MaChuyenKhoaDen=khoa.MaChuyenKhoa,
                          LyDo=ly_do, NgayTao=bay_gio, HanDen=bay_gio.date() + datetime.timedelta(days=SO_NGAY_HIEU_LUC))
    db.add(dn)
    try:
        db.commit()
    except IntegrityError as e:
        db.rollback()
        if "ux_dnck_phieu_khoa" in str(getattr(e, "orig", e)):
            raise HTTPException(status_code=409, detail="Lượt khám này đã có đề nghị chuyển sang khoa đó")
        raise HTTPException(status_code=409, detail="Không lưu được đề nghị, vui lòng thử lại")
    return {"message": "Đã gửi đề nghị chuyển khoa cho bệnh nhân", **_dong(db, dn, khoa.TenChuyenKhoa, doctor.HoTen, bay_gio.date())}


@bac_si.put("/referrals/{ma_de_nghi}/cancel")
def huy_de_nghi(ma_de_nghi: str, doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    dn = db.get(DeNghiChuyenKhoa, ma_de_nghi)
    if not dn or dn.MaBacSi != doctor.MaBacSi:
        raise HTTPException(status_code=404, detail="Không tìm thấy đề nghị")
    hom_nay = bay_gio_vn().date()
    tt = _trang_thai(db, dn, hom_nay)
    if tt == "Đã đặt":
        raise HTTPException(status_code=409, detail="Bệnh nhân đã đặt lịch theo đề nghị này nên không thể hủy")
    if tt == "Đã hủy":
        raise HTTPException(status_code=409, detail="Đề nghị đã được hủy trước đó")
    dn.DaHuy = True
    db.commit()
    return {"message": "Đã hủy đề nghị", "MaDeNghi": dn.MaDeNghi, "TrangThai": "Đã hủy"}


# ====================================================================== Bệnh nhân
@benh_nhan.get("/referrals")
def de_nghi_cua_toi(patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    """Các đề nghị chưa bị hủy trong 90 ngày gần đây của chính bệnh nhân (mới nhất trước)."""
    bay_gio = bay_gio_vn()
    tu = bay_gio - datetime.timedelta(days=SO_NGAY_HIEN_CHO_BENH_NHAN)
    rows = (db.query(DeNghiChuyenKhoa, ChuyenKhoa.TenChuyenKhoa, BacSi.HoTen).join(ChuyenKhoa, ChuyenKhoa.MaChuyenKhoa == DeNghiChuyenKhoa.MaChuyenKhoaDen)
            .join(BacSi, BacSi.MaBacSi == DeNghiChuyenKhoa.MaBacSi)
            .filter(DeNghiChuyenKhoa.MaBenhNhan == patient.MaBenhNhan, DeNghiChuyenKhoa.DaHuy.is_(False), DeNghiChuyenKhoa.NgayTao >= tu)
            .order_by(DeNghiChuyenKhoa.NgayTao.desc()).all())
    return [_dong(db, dn, tk, tb, bay_gio.date()) for dn, tk, tb in rows]
