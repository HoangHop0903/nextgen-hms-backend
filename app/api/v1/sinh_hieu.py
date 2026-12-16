"""Sinh hiệu MÔ PHỎNG trực tiếp trong hồ sơ bệnh nhân (bác sĩ và admin). KHÔNG phải số đo thật và KHÔNG ghi vào CSDL; xem app/core/sinh_hieu_mo_phong.py.
  GET /doctor/patient/{ma}/vitals  bác sĩ có lượt duyệt với bệnh nhân (như hồ sơ), ngoài ra 404
  GET /admin/patient/{ma}/vitals   admin
Chỉ ĐỌC. Mức cảnh báo chung dùng đúng thang điểm của trang thống kê bệnh lý (admin_benh_ly.tinh_diem)."""
import time

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.v1.admin_benh_ly import tinh_diem
from app.api.v1.doctor_portal import _co_quyen_benh_nhan, get_current_doctor
from app.core import giam_sat, sinh_hieu_mo_phong as mp
from app.core.database import get_db
from app.core.gioi_han import GioiHan
from app.core.tien_ich import bay_gio_vn
from app.models.models import BacSi, BenhNhan, DatLichKham, KhamLamSang, PhieuTiepNhan, TaiKhoan
from app.core.xac_thuc import yeu_cau_vai_tro

bac_si = APIRouter()
quan_tri = APIRouter()
GIOI_HAN = GioiHan(toi_da=90, cua_so_giay=60)      # giao diện hỏi 3 giây một lần (~20 lần/phút), 1 giây một lần khi có ca theo dõi khẩn (60 lần/phút)


def _tra_ve(db: Session, ma: str) -> dict:
    dong = (db.query(KhamLamSang).join(PhieuTiepNhan, PhieuTiepNhan.MaPhieuTiepNhan == KhamLamSang.MaPhieuTiepNhan)
            .join(DatLichKham, DatLichKham.MaDatLich == PhieuTiepNhan.MaDatLich).filter(DatLichKham.MaBenhNhan == ma)
            .order_by(KhamLamSang.NgayCapNhat.desc()).limit(5).all())
    d = next((x for x in dong if sum(v is not None for v in (x.Mach, x.HuyetApTamThu, x.NhietDo, x.NhipTho, x.SpO2)) >= 3), dong[0] if dong else None)
    nen = mp.co_so(d.Mach, d.HuyetApTamThu, d.HuyetApTamTruong, d.NhipTho, d.SpO2, d.NhietDo) if d else mp.co_so()
    diem_nen = tinh_diem(nen["mach"], nen["tamThu"], nen["nhietDo"], nen["nhipTho"], nen["spo2"])["tong"]
    nen["batOn"] = mp.do_bat_on(diem_nen)          # người có chỉ số nền xấu => số dao động bất ổn (diễn biến nặng); người ổn định => chỉ nhích vài nhịp
    t = time.time()
    ca = giam_sat.ca_dang_chay(db, ma)               # ca theo dõi khẩn đang chạy: sinh hiệu xấu dần (core/giam_sat.py)
    v = mp.do_nguy_kich(ma, nen, t, (bay_gio_vn() - ca.BatDau).total_seconds()) if ca is not None else mp.do(ma, nen, t)
    chung = tinh_diem(v["mach"], v["tamThu"], v["nhietDo"], v["nhipTho"], v["spo2"])
    kich_ban = giam_sat.xu_ly(db, ma, chung, v) if ca is not None else None
    if kich_ban is not None:
        db.commit()
    return {"kichBan": kich_ban, "moPhong": True, "thoiDiem": bay_gio_vn().isoformat(), "mocUnix": t, "giaTri": v,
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
