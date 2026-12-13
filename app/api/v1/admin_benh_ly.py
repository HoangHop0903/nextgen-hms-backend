"""Thống kê bệnh nhân theo NHÓM BỆNH và ước lượng ca NẶNG cho quản trị. CHỈ ĐỌC, gắn dưới /admin/clinical (bắt buộc vai trò ADMIN).

Mức độ nặng KHÔNG do bác sĩ nhập mà được ƯỚC LƯỢNG tự động từ chỉ số sinh tồn của lượt khám gần nhất (bảng KhamLamSang) theo thang điểm cảnh báo sớm
rút gọn (theo tinh thần NEWS2, bỏ ý thức và thở oxy): mỗi chỉ số cho 0 đến 3 điểm theo mức lệch khỏi bình thường; kết quả cận lâm sàng bất thường +2.
  Nặng: tổng >= 7, hoặc có chỉ số 3 điểm và tổng >= 5.   Trung bình: tổng >= 5, hoặc có chỉ số 3 điểm.   Nhẹ: còn lại.
Cần ít nhất 3 trong 5 chỉ số, thiếu thì xếp 'Chưa đủ chỉ số' (không đoán). Đây là công cụ theo dõi, KHÔNG thay thế đánh giá của bác sĩ."""
import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, func
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.tien_ich import bay_gio_vn
from app.models.models import (BenhNhan, ChiTietChiDinhCLS, DatLichKham, ICD10, KhamLamSang, PhieuChiDinhCLS, PhieuKham, PhieuTiepNhan)

router = APIRouter()
CHUA_PHAN_NHOM = "Chưa phân nhóm"
TOI_THIEU_CHI_SO = 3
TOI_DA_DS = 100


def _diem(v, khoang):
    """khoang: danh sách (cận trên, điểm) theo thứ tự tăng dần; giá trị đầu tiên có v <= cận trên thì lấy điểm đó."""
    for tran, d in khoang:
        if v <= tran:
            return d
    return khoang[-1][1]


def tinh_diem(mach, ha_tt, nhiet, nhip_tho, spo2, cls_bat_thuong=False) -> dict:
    """Trả {co, tong, muc, batThuong[]}. muc: Nang | TrungBinh | Nhe | ChuaDu."""
    gia_tri = {"Mạch": mach, "Huyết áp tâm thu": ha_tt, "Nhiệt độ": nhiet, "Nhịp thở": nhip_tho, "SpO2": spo2}
    co = sum(1 for v in gia_tri.values() if v is not None)
    if co < TOI_THIEU_CHI_SO:
        return {"co": co, "tong": None, "muc": "ChuaDu", "batThuong": []}
    d = {}
    if nhip_tho is not None:
        d["Nhịp thở"] = _diem(nhip_tho, [(8, 3), (11, 1), (20, 0), (24, 2), (999, 3)])
    if spo2 is not None:
        d["SpO2"] = _diem(spo2, [(91, 3), (93, 2), (95, 1), (999, 0)])
    if ha_tt is not None:
        d["Huyết áp tâm thu"] = _diem(ha_tt, [(90, 3), (100, 2), (110, 1), (219, 0), (999, 3)])
    if mach is not None:
        d["Mạch"] = _diem(mach, [(40, 3), (50, 1), (90, 0), (110, 1), (130, 2), (999, 3)])
    if nhiet is not None:
        n = float(nhiet)
        d["Nhiệt độ"] = _diem(n, [(35.0, 3), (36.0, 1), (38.0, 0), (39.0, 1), (99, 2)])
    tong = sum(d.values()); cao = max(d.values()) if d else 0
    bat_thuong = ["%s %s" % (k, _hien(gia_tri[k])) for k, v in d.items() if v > 0]
    if cls_bat_thuong:
        tong += 2; bat_thuong.append("Kết quả cận lâm sàng bất thường")
    if tong >= 7 or (cao == 3 and tong >= 5):
        muc = "Nang"
    elif tong >= 5 or cao == 3:
        muc = "TrungBinh"
    else:
        muc = "Nhe"
    return {"co": co, "tong": tong, "muc": muc, "batThuong": bat_thuong}


def _hien(v) -> str:
    return str(float(v)).rstrip("0").rstrip(".") if not isinstance(v, int) else str(v)


def _so_chi_so():
    """Số chỉ số sinh tồn đã nhập (0-5). Lượt mới chỉ có bệnh sử, chưa đo gì, KHÔNG được che lượt cũ đã có chỉ số."""
    return sum(case((c.isnot(None), 1), else_=0) for c in (KhamLamSang.Mach, KhamLamSang.HuyetApTamThu, KhamLamSang.NhietDo, KhamLamSang.NhipTho, KhamLamSang.SpO2))


def _ca_gan_nhat(db: Session, so_ngay: int) -> list:
    """Lượt có ĐỦ chỉ số sinh tồn (>= 3 chỉ số) GẦN NHẤT của mỗi bệnh nhân trong khoảng ngày; kèm nhóm bệnh (ICD-10) nếu phiếu khám đã có chẩn đoán."""
    tu = bay_gio_vn() - datetime.timedelta(days=so_ngay)
    rows = (db.query(KhamLamSang, BenhNhan, ICD10, PhieuKham.NgayKham)
            .join(PhieuTiepNhan, PhieuTiepNhan.MaPhieuTiepNhan == KhamLamSang.MaPhieuTiepNhan)
            .join(DatLichKham, DatLichKham.MaDatLich == PhieuTiepNhan.MaDatLich)
            .join(BenhNhan, BenhNhan.MaBenhNhan == DatLichKham.MaBenhNhan)
            .outerjoin(PhieuKham, PhieuKham.MaPhieuTiepNhan == KhamLamSang.MaPhieuTiepNhan)
            .outerjoin(ICD10, ICD10.MaICD == PhieuKham.MaICD)
            .filter(KhamLamSang.NgayCapNhat >= tu, _so_chi_so() >= TOI_THIEU_CHI_SO).order_by(KhamLamSang.NgayCapNhat.desc()).all())
    bat_thuong = {m for (m,) in db.query(PhieuChiDinhCLS.MaPhieuTiepNhan).join(ChiTietChiDinhCLS, ChiTietChiDinhCLS.MaChiDinh == PhieuChiDinhCLS.MaChiDinh)
                  .filter(ChiTietChiDinhCLS.BatThuong.is_(True), ChiTietChiDinhCLS.TrangThai != "DaHuy").all()}
    thay, kq = set(), []
    for kls, bn, icd, ngay_kham in rows:
        if bn.MaBenhNhan in thay:
            continue
        thay.add(bn.MaBenhNhan)
        d = tinh_diem(kls.Mach, kls.HuyetApTamThu, kls.NhietDo, kls.NhipTho, kls.SpO2, kls.MaPhieuTiepNhan in bat_thuong)
        tuoi = None
        if bn.NgaySinh:
            h = bay_gio_vn().date(); tuoi = h.year - bn.NgaySinh.year - ((h.month, h.day) < (bn.NgaySinh.month, bn.NgaySinh.day))
        kq.append({"MaBenhNhan": bn.MaBenhNhan, "HoTen": bn.HoTen, "Tuoi": tuoi, "GioiTinh": bn.GioiTinh, "Nhom": (icd.Nhom if icd and icd.Nhom else CHUA_PHAN_NHOM),
                   "MaICD": icd.MaICD if icd else None, "TenBenh": icd.TenBenh if icd else None, "NgayCapNhat": kls.NgayCapNhat,
                   "ChiSo": {"Mach": kls.Mach, "HuyetApTamThu": kls.HuyetApTamThu, "HuyetApTamTruong": kls.HuyetApTamTruong,
                             "NhietDo": float(kls.NhietDo) if kls.NhietDo is not None else None, "NhipTho": kls.NhipTho, "SpO2": kls.SpO2},
                   "Diem": d["tong"], "Muc": d["muc"], "BatThuong": d["batThuong"]})
    return kq


def _dem(ds: list) -> dict:
    return {"nhe": sum(1 for c in ds if c["Muc"] == "Nhe"), "trungBinh": sum(1 for c in ds if c["Muc"] == "TrungBinh"),
            "nang": sum(1 for c in ds if c["Muc"] == "Nang"), "chuaDu": sum(1 for c in ds if c["Muc"] == "ChuaDu")}


@router.get("/overview")
def tong_quan(ngay: int = Query(30, ge=1, le=366), db: Session = Depends(get_db)):
    ds = _ca_gan_nhat(db, ngay)
    nhom = {}
    for c in ds:
        nhom.setdefault(c["Nhom"], []).append(c)
    ket_qua = [{"nhom": n, "tong": len(v), **_dem(v)} for n, v in nhom.items()]
    ket_qua.sort(key=lambda x: (-x["nang"], -x["trungBinh"], -x["tong"], x["nhom"]))
    return {"soNgay": ngay, "tongBenhNhanHeThong": db.query(func.count(BenhNhan.MaBenhNhan)).scalar(), "tongTheoDoi": len(ds), **_dem(ds), "nhom": ket_qua,
            "luuY": "Mức độ nặng được ước lượng tự động từ chỉ số sinh tồn của lượt khám gần nhất, không thay thế đánh giá của bác sĩ."}


@router.get("/group")
def chi_tiet_nhom(nhom: str = Query(max_length=60), ngay: int = Query(30, ge=1, le=366), muc: Optional[str] = Query(None, pattern="^(Nang|TrungBinh|Nhe|ChuaDu)$"),
                  db: Session = Depends(get_db)):
    ds = [c for c in _ca_gan_nhat(db, ngay) if c["Nhom"] == nhom]
    loc = [c for c in ds if c["Muc"] == (muc or "Nang")]
    loc.sort(key=lambda c: (-(c["Diem"] or 0), c["HoTen"]))
    return {"nhom": nhom, "soNgay": ngay, "tong": len(ds), **_dem(ds), "muc": muc or "Nang", "soDong": len(loc), "benhNhan": loc[:TOI_DA_DS]}
