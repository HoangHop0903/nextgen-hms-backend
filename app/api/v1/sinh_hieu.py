"""Sinh hiệu MÔ PHỎNG trực tiếp trong hồ sơ bệnh nhân (bác sĩ và admin). KHÔNG phải số đo thật và KHÔNG ghi vào CSDL; xem app/core/sinh_hieu_mo_phong.py.
  GET /doctor/patient/{ma}/vitals  bác sĩ có lượt duyệt với bệnh nhân (như hồ sơ), ngoài ra 404
  GET /admin/patient/{ma}/vitals   admin
Chỉ ĐỌC. Mức cảnh báo chung dùng đúng thang điểm của trang thống kê bệnh lý (admin_benh_ly.tinh_diem)."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.v1.doctor_portal import _co_quyen_benh_nhan, get_current_doctor
from app.core import giam_sat, sinh_hieu_hien_tai, sinh_hieu_mo_phong as mp
from app.core.database import get_db
from app.core.gioi_han import GioiHan
from app.core.tien_ich import bay_gio_vn
from app.models.models import BacSi, BenhNhan, TaiKhoan
from app.core.xac_thuc import yeu_cau_vai_tro

bac_si = APIRouter()
quan_tri = APIRouter()
GIOI_HAN = GioiHan(toi_da=90, cua_so_giay=60)      # giao diện hỏi 3 giây một lần (~20 lần/phút), 1 giây một lần khi có ca theo dõi khẩn (60 lần/phút)


def _tra_ve(db: Session, ma: str) -> dict:
    t, nen, v, chung, ca = sinh_hieu_hien_tai.hien_tai(db, ma)
    kich_ban = giam_sat.xu_ly(db, ma, chung, v) if ca is not None else None
    if kich_ban is not None:
        db.commit()
    return {"kichBan": kich_ban, "moPhong": True, "thoiDiem": bay_gio_vn().isoformat(), "mocUnix": t, "conLai": sinh_hieu_hien_tai.con_lai(), "giaTri": v,
            "muc": {"mach": mp.muc("mach", v["mach"]), "spo2": mp.muc("spo2", v["spo2"]), "tamThu": mp.muc("tamThu", v["tamThu"]), "nhipTho": mp.muc("nhipTho", v["nhipTho"]), "nhietDo": mp.muc("nhietDo", v["nhietDo"])},
            "mucChung": chung["muc"], "batOn": round(nen["batOn"], 2), "diemChung": chung["tong"], "batThuong": chung["batThuong"]}


@bac_si.get("/patient/{ma}/vitals")
def sinh_hieu_bac_si(ma: str, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    GIOI_HAN.chan_neu_vuot(bs.MaBacSi); GIOI_HAN.ghi(bs.MaBacSi)
    if not db.query(BenhNhan.MaBenhNhan).filter(BenhNhan.MaBenhNhan == ma).first() or not _co_quyen_benh_nhan(db, bs, ma):
        raise HTTPException(status_code=404, detail="Không tìm thấy bệnh nhân")
    return _tra_ve(db, ma)


@quan_tri.get("/patient/{ma}/vitals")
def sinh_hieu_admin(ma: str, tk: TaiKhoan = Depends(yeu_cau_vai_tro("ADMIN")), db: Session = Depends(get_db)):
    GIOI_HAN.chan_neu_vuot(tk.MaTaiKhoan); GIOI_HAN.ghi(tk.MaTaiKhoan)
    if not db.query(BenhNhan.MaBenhNhan).filter(BenhNhan.MaBenhNhan == ma).first():
        raise HTTPException(status_code=404, detail="Không tìm thấy bệnh nhân")
    return _tra_ve(db, ma)
