"""Phiếu khám chi tiết và cận lâm sàng.

  bac_si   (/doctor)  : tra ICD-10, danh mục dịch vụ, chi tiết ca khám, lưu khám lâm sàng, chỉ định, hủy chỉ định, ca chờ kết quả
  nhan_vien(/staff)   : danh sách chỉ định, nhập kết quả (chỉ khi đã thu tiền), hoàn tiền dòng đã hủy
  quan_tri (/admin)   : danh mục dịch vụ cận lâm sàng và ICD-10
  benh_nhan(/patient) : xem chỉ định/kết quả của mình (kết quả hiện sau khi bác sĩ hoàn tất phiếu khám)

Tiền: hóa đơn CLS tạo lúc chỉ định (đơn giá chụp từ danh mục, số tiền không nhận từ client), thu như hóa đơn thường; CSDL chặn nhập kết quả khi chưa thu."""
import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.api.v1.doctor_portal import (TT_CLS_QUA_NGAY, TT_HANG_DOI, _gio, _lay_phieu_tiep_nhan, _tuoi, get_current_doctor)
from app.api.v1.patient_portal import get_current_patient
from app.api.v1.staff_portal import _co, _mau_tim, get_current_staff
from app.core.cls import NHOM_TEN, cls_cua_ca, huy_chi_tiet, khoa_dat_lich_va_hoa_don, tao_dot_chi_dinh
from app.core.database import get_db
from app.core.dat_lich import khoa_lich_phong
from app.core.ho_so import lich_su_kham
from app.core.kham_lam_sang import KhamLamSangReq, dong_kham_lam_sang, luu_kham_lam_sang
from app.core.tien_ich import bay_gio_vn, tao_ma
from app.models.models import (BacSi, BenhNhan, CaKham, ChiTietChiDinhCLS, DatLichKham, DichVuCanLamSang, HoaDon, HoSoBenhAn, ICD10, KhamLamSang,
                               LichLamViec, LichPhongKham, LichSuDatLich, NhanVien, PhieuChiDinhCLS, PhieuKham, PhieuTiepNhan, PhongKham)

bac_si = APIRouter()
nhan_vien = APIRouter()
quan_tri = APIRouter()
benh_nhan = APIRouter()

NHOM = "^(XetNghiem|HinhAnh|ThamDo)$"


# ====================================================================== Dùng chung: danh mục
def _dong_dich_vu(d: DichVuCanLamSang) -> dict:
    return {"MaDichVuCLS": d.MaDichVuCLS, "TenDichVu": d.TenDichVu, "Nhom": d.Nhom, "NhomTen": NHOM_TEN.get(d.Nhom, d.Nhom), "DonGia": float(d.DonGia),
            "MoTa": d.MoTa, "TrangThai": bool(d.TrangThai)}


@bac_si.get("/icd")
def tra_icd(q: str = Query(default="", max_length=100), soDong: int = Query(default=20, ge=1, le=50), doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Gợi ý mã ICD-10 theo mã hoặc tên bệnh (không dấu/không phân biệt hoa thường theo cách tìm chung của hệ thống)."""
    query = db.query(ICD10)
    if q.strip():
        mau = _mau_tim(q)
        query = query.filter(or_(_co(ICD10.MaICD, mau), _co(ICD10.TenBenh, mau)))
    return [{"MaICD": i.MaICD, "TenBenh": i.TenBenh, "Nhom": i.Nhom} for i in query.order_by(ICD10.MaICD).limit(soDong).all()]


@bac_si.get("/cls/catalog")
def danh_muc_cls_bac_si(doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    ds = db.query(DichVuCanLamSang).filter(DichVuCanLamSang.TrangThai.is_(True)).order_by(DichVuCanLamSang.Nhom, DichVuCanLamSang.TenDichVu).all()
    return [_dong_dich_vu(d) for d in ds]


# ====================================================================== Bác sĩ: chi tiết ca khám
def _ca_cua_toi(db: Session, doctor: BacSi, ma_ptn: str):
    """Ca (phiếu tiếp nhận) thuộc lịch của chính bác sĩ, chỉ đọc (không khóa). Không phải của mình -> 404."""
    row = (db.query(PhieuTiepNhan, DatLichKham, BenhNhan, LichLamViec, LichPhongKham, CaKham, PhongKham)
           .join(DatLichKham, DatLichKham.MaDatLich == PhieuTiepNhan.MaDatLich)
           .join(BenhNhan, BenhNhan.MaBenhNhan == DatLichKham.MaBenhNhan)
           .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
           .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
           .join(CaKham, CaKham.MaCaKham == LichPhongKham.MaCaKham)
           .join(PhongKham, PhongKham.MaPhong == LichPhongKham.MaPhong)
           .filter(PhieuTiepNhan.MaPhieuTiepNhan == ma_ptn.strip(), LichLamViec.MaBacSi == doctor.MaBacSi).first())
    if not row:
        raise HTTPException(status_code=404, detail="Ca khám không tồn tại hoặc không thuộc bác sĩ này")
    return row


@bac_si.get("/exam/{ma_phieu_tiep_nhan}")
def chi_tiet_ca_kham(ma_phieu_tiep_nhan: str, doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Toàn bộ thông tin một ca để làm phiếu khám: bệnh nhân (tiền sử, dị ứng), khám lâm sàng đã lưu, các đợt cận lâm sàng, lịch sử khám trước."""
    ptn, dl, bn, llv, lp, ca, ph = _ca_cua_toi(db, doctor, ma_phieu_tiep_nhan)
    hs = db.query(HoSoBenhAn).filter(HoSoBenhAn.MaBenhNhan == bn.MaBenhNhan).first()
    hom_nay = bay_gio_vn().date()
    lich_su = [{"MaPhieuKham": p["MaPhieuKham"], "NgayKham": p["NgayKham"], "ChanDoan": p["ChanDoan"], "KetLuan": p["KetLuan"]}
               for p in lich_su_kham(db, bn.MaBenhNhan, doctor.MaBacSi)[:5]]
    pk = db.query(PhieuKham).filter(PhieuKham.MaPhieuTiepNhan == ptn.MaPhieuTiepNhan).first()
    return {
        "Ca": {"MaPhieuTiepNhan": ptn.MaPhieuTiepNhan, "TrangThai": ptn.TrangThai, "SoThuTu": ptn.SoThuTu, "MaDatLich": dl.MaDatLich, "KhungGio": _gio(dl.KhungGio),
               "LyDoKham": dl.LyDoKham, "NgayKham": lp.NgayKham, "CaKham": ca.TenCa, "TenPhong": ph.TenPhong, "NgayTiepNhan": ptn.NgayTiepNhan,
               "QuaNgay": lp.NgayKham < hom_nay and ptn.TrangThai in ("Chờ kết quả", "Có kết quả", "Đang khám")},
        "BenhNhan": {"MaBenhNhan": bn.MaBenhNhan, "HoTen": bn.HoTen, "Tuoi": _tuoi(bn.NgaySinh, hom_nay), "GioiTinh": bn.GioiTinh, "NgaySinh": bn.NgaySinh,
                     "SDT": bn.SDT, "SoBHYT": bn.SoBHYT, "TienSuDiUng": bn.TienSuDiUng, "CanhBaoDiUng": bool((bn.TienSuDiUng or "").strip()),
                     "TienSuBenh": hs.TienSuBenh if hs and hs.TienSuBenh else ""},
        "KhamLamSang": dong_kham_lam_sang(db.get(KhamLamSang, ptn.MaPhieuTiepNhan)),
        "CanLamSang": cls_cua_ca(db, ptn.MaPhieuTiepNhan),
        "LichSuKham": lich_su,
        "DaCoPhieuKham": pk is not None,
    }


@bac_si.put("/exam/{ma_phieu_tiep_nhan}/clinical")
def luu_kham_lam_sang_api(ma_phieu_tiep_nhan: str, req: KhamLamSangReq, doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Lưu dần phần hỏi bệnh, sinh hiệu, khám thực thể (chỉ các trường được gửi). Dùng được suốt lúc ca chưa hoàn tất, kể cả sau khi chờ kết quả."""
    ptn = _lay_phieu_tiep_nhan(db, doctor, ma_phieu_tiep_nhan=ma_phieu_tiep_nhan)
    if ptn is None or ptn.TrangThai not in ("Chờ khám",) + TT_HANG_DOI + ("Chờ kết quả",):
        raise HTTPException(status_code=409, detail="Ca khám đã hoàn tất hoặc đã hủy, không sửa khám lâm sàng nữa")
    try:
        kls = luu_kham_lam_sang(db, ptn.MaPhieuTiepNhan, req, doctor.MaTaiKhoan)
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(e))
    db.commit()
    return {"message": "Đã lưu khám lâm sàng", "KhamLamSang": dong_kham_lam_sang(kls)}


# ====================================================================== Bác sĩ: chỉ định cận lâm sàng
class ChiDinhReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    MaPhieuTiepNhan: str = Field(max_length=10)
    DichVu: List[str] = Field(min_length=1, max_length=15)
    GhiChuLamSang: Optional[str] = Field(default=None, max_length=500)
    TamDung: bool = True      # True: ca chuyển "Chờ kết quả", rời hàng đợi để bác sĩ khám người sau


@bac_si.post("/cls/orders")
def chi_dinh_cls(req: ChiDinhReq, doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Chỉ định một đợt cận lâm sàng: tạo đợt + hóa đơn loại CLS (chưa thu) trong MỘT giao dịch; mặc định tạm dừng ca để chờ kết quả."""
    ptn = _lay_phieu_tiep_nhan(db, doctor, ma_phieu_tiep_nhan=req.MaPhieuTiepNhan)   # khóa theo thứ tự chung; 404 nếu không phải ca của mình
    if ptn is None:
        raise HTTPException(status_code=409, detail="Lượt khám chưa được tiếp nhận")
    kq = tao_dot_chi_dinh(db, ptn, doctor, req.DichVu, req.GhiChuLamSang, req.TamDung)
    db.commit()
    hd = db.get(HoaDon, kq["MaHoaDon"])
    return {"message": "Đã chỉ định cận lâm sàng", **kq, "TongTien": float(hd.TongTien), "CanLamSang": cls_cua_ca(db, ptn.MaPhieuTiepNhan)}


class HuyChiDinhReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    LyDo: str = Field(min_length=1, max_length=200)


@bac_si.put("/cls/items/{ma_ctcd}/cancel")
def huy_chi_dinh(ma_ctcd: str, req: HuyChiDinhReq, doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    row = (db.query(ChiTietChiDinhCLS, PhieuChiDinhCLS.MaPhieuTiepNhan).join(PhieuChiDinhCLS, PhieuChiDinhCLS.MaChiDinh == ChiTietChiDinhCLS.MaChiDinh)
           .filter(ChiTietChiDinhCLS.MaCTCD == ma_ctcd.strip(), PhieuChiDinhCLS.MaBacSi == doctor.MaBacSi).first())
    if not row:
        raise HTTPException(status_code=404, detail="Không tìm thấy chỉ định")
    ma_ptn = row[1]
    ptn = _lay_phieu_tiep_nhan(db, doctor, ma_phieu_tiep_nhan=ma_ptn)      # khóa ca trước
    ma_hd = db.query(PhieuChiDinhCLS.MaHoaDon).join(ChiTietChiDinhCLS, ChiTietChiDinhCLS.MaChiDinh == PhieuChiDinhCLS.MaChiDinh).filter(ChiTietChiDinhCLS.MaCTCD == ma_ctcd.strip()).scalar()
    khoa_dat_lich_va_hoa_don(db, ptn.MaDatLich, ma_hd)
    # populate_existing: dòng đã nạp ở truy vấn đầu (chưa khóa) phải được đọc LẠI sau khi khóa, nếu không hai lần hủy đồng thời cùng thấy trạng thái cũ
    ct = db.query(ChiTietChiDinhCLS).filter(ChiTietChiDinhCLS.MaCTCD == ma_ctcd.strip()).populate_existing().with_for_update().one()
    if ptn.TrangThai in ("Hoàn thành", "Đã hủy"):
        raise HTTPException(status_code=409, detail="Ca khám đã kết thúc, không hủy chỉ định")
    kq = huy_chi_tiet(db, ct, req.LyDo)
    db.commit()
    db.refresh(ptn)
    return {"message": "Đã hủy chỉ định" + (" (đã thu tiền: nhân viên sẽ hoàn lại cho bệnh nhân)" if kq["CanHoanTien"] else ""), **kq, "TrangThaiCa": ptn.TrangThai}


@bac_si.get("/queue/waiting")
def ca_cho_ket_qua(doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Ca đang chờ kết quả cận lâm sàng (mọi ngày), kèm ca dang dở từ ngày trước (còn Đang khám/Chờ kết quả/Có kết quả) để bác sĩ xử lý nốt."""
    hom_nay = bay_gio_vn().date()
    rows = (db.query(PhieuTiepNhan, DatLichKham, BenhNhan, LichPhongKham, CaKham, PhongKham)
            .join(DatLichKham, DatLichKham.MaDatLich == PhieuTiepNhan.MaDatLich)
            .join(BenhNhan, BenhNhan.MaBenhNhan == DatLichKham.MaBenhNhan)
            .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
            .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
            .join(CaKham, CaKham.MaCaKham == LichPhongKham.MaCaKham)
            .join(PhongKham, PhongKham.MaPhong == LichPhongKham.MaPhong)
            .filter(LichLamViec.MaBacSi == doctor.MaBacSi,
                    or_(PhieuTiepNhan.TrangThai == "Chờ kết quả",
                        (LichPhongKham.NgayKham < hom_nay) & PhieuTiepNhan.TrangThai.in_(("Đang khám", "Có kết quả", "Chờ khám"))))
            .order_by(LichPhongKham.NgayKham, CaKham.GioBatDau, PhieuTiepNhan.SoThuTu).all())
    ma_ptn = [r[0].MaPhieuTiepNhan for r in rows]
    dem = {}
    if ma_ptn:
        for m, tt, n in (db.query(PhieuChiDinhCLS.MaPhieuTiepNhan, ChiTietChiDinhCLS.TrangThai, func.count(ChiTietChiDinhCLS.MaCTCD))
                         .join(ChiTietChiDinhCLS, ChiTietChiDinhCLS.MaChiDinh == PhieuChiDinhCLS.MaChiDinh)
                         .filter(PhieuChiDinhCLS.MaPhieuTiepNhan.in_(ma_ptn)).group_by(PhieuChiDinhCLS.MaPhieuTiepNhan, ChiTietChiDinhCLS.TrangThai)):
            dem.setdefault(m, {})[tt] = n
    ket_qua = []
    for ptn, dl, bn, lp, ca, ph in rows:
        d = dem.get(ptn.MaPhieuTiepNhan, {})
        ket_qua.append({"MaPhieuTiepNhan": ptn.MaPhieuTiepNhan, "TrangThai": ptn.TrangThai, "SoThuTu": ptn.SoThuTu, "MaBenhNhan": bn.MaBenhNhan, "HoTen": bn.HoTen,
                        "NgayKham": lp.NgayKham, "CaKham": ca.TenCa, "TenPhong": ph.TenPhong, "NgayTiepNhan": ptn.NgayTiepNhan,
                        "SoChoKetQua": d.get("ChoThucHien", 0), "SoCoKetQua": d.get("CoKetQua", 0), "SoDaHuy": d.get("DaHuy", 0),
                        "QuaNgay": lp.NgayKham < hom_nay})
    return ket_qua


# ====================================================================== Nhân viên
def _truy_van_dong(db: Session):
    return (db.query(ChiTietChiDinhCLS, DichVuCanLamSang, PhieuChiDinhCLS, HoaDon, PhieuTiepNhan, DatLichKham, BenhNhan, BacSi, LichPhongKham, CaKham)
            .join(DichVuCanLamSang, DichVuCanLamSang.MaDichVuCLS == ChiTietChiDinhCLS.MaDichVuCLS)
            .join(PhieuChiDinhCLS, PhieuChiDinhCLS.MaChiDinh == ChiTietChiDinhCLS.MaChiDinh)
            .outerjoin(HoaDon, HoaDon.MaHoaDon == PhieuChiDinhCLS.MaHoaDon)
            .join(PhieuTiepNhan, PhieuTiepNhan.MaPhieuTiepNhan == PhieuChiDinhCLS.MaPhieuTiepNhan)
            .join(DatLichKham, DatLichKham.MaDatLich == PhieuTiepNhan.MaDatLich)
            .join(BenhNhan, BenhNhan.MaBenhNhan == DatLichKham.MaBenhNhan)
            .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
            .join(BacSi, BacSi.MaBacSi == LichLamViec.MaBacSi)
            .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
            .join(CaKham, CaKham.MaCaKham == LichPhongKham.MaCaKham))


def _dong_nv(ct, dv, cd, hd, ptn, dl, bn, bs, lp, ca) -> dict:
    da_thu = bool(hd and hd.TrangThai == "Đã thanh toán")
    return {"MaCTCD": ct.MaCTCD, "MaChiDinh": cd.MaChiDinh, "TenDichVu": dv.TenDichVu, "Nhom": dv.Nhom, "NhomTen": NHOM_TEN.get(dv.Nhom, dv.Nhom), "DonGia": float(ct.DonGia),
            "TrangThai": ct.TrangThai, "KetQua": ct.KetQua, "BatThuong": ct.BatThuong, "NgayCoKetQua": ct.NgayCoKetQua, "LyDoHuy": ct.LyDoHuy,
            "MaHoaDon": cd.MaHoaDon, "TongTienHoaDon": float(hd.TongTien) if hd else None, "TrangThaiHoaDon": hd.TrangThai if hd else None, "PhuongThucThanhToan": hd.PhuongThucThanhToan if hd else None, "DaThu": da_thu,
            "CanHoanTien": ct.TrangThai == "DaHuy" and da_thu and ct.HoanTienLuc is None, "DaHoanTien": ct.HoanTienLuc is not None,
            "MaPhieuTiepNhan": ptn.MaPhieuTiepNhan, "TrangThaiCa": ptn.TrangThai, "MaBenhNhan": bn.MaBenhNhan, "TenBenhNhan": bn.HoTen, "SDT": bn.SDT,
            "TenBacSi": bs.HoTen, "NgayChiDinh": cd.NgayChiDinh, "GhiChuLamSang": cd.GhiChuLamSang, "NgayKham": lp.NgayKham, "CaKham": ca.TenCa}


@nhan_vien.get("/cls")
def ds_cls_nhan_vien(trangThai: Optional[str] = Query(default=None, pattern="^(ChoThucHien|CoKetQua|DaHuy|ChuaThu|CanHoanTien)$"), ngay: Optional[datetime.date] = None,
                     q: Optional[str] = Query(default=None, max_length=100), soDong: int = Query(default=200, ge=1, le=500),
                     staff: NhanVien = Depends(get_current_staff), db: Session = Depends(get_db)):
    """Chỉ định cận lâm sàng cho quầy: lọc theo trạng thái (ChuaThu = chờ thu tiền, ChoThucHien = đã thu chờ làm, CoKetQua, DaHuy, CanHoanTien), theo ngày chỉ định, tên/mã bệnh nhân.
    Không lọc ngày thì lấy mọi dòng còn dang dở (chờ thu, chờ làm, cần hoàn tiền) của mọi ngày."""
    query = _truy_van_dong(db)
    if trangThai == "ChuaThu":
        query = query.filter(ChiTietChiDinhCLS.TrangThai == "ChoThucHien", HoaDon.TrangThai == "Chưa thanh toán")
    elif trangThai == "ChoThucHien":
        query = query.filter(ChiTietChiDinhCLS.TrangThai == "ChoThucHien", HoaDon.TrangThai == "Đã thanh toán")
    elif trangThai == "CanHoanTien":
        query = query.filter(ChiTietChiDinhCLS.TrangThai == "DaHuy", HoaDon.TrangThai == "Đã thanh toán", ChiTietChiDinhCLS.HoanTienLuc.is_(None))
    elif trangThai:
        query = query.filter(ChiTietChiDinhCLS.TrangThai == trangThai)
    if ngay:
        dau = datetime.datetime.combine(ngay, datetime.time.min)
        query = query.filter(PhieuChiDinhCLS.NgayChiDinh >= dau, PhieuChiDinhCLS.NgayChiDinh < dau + datetime.timedelta(days=1))
    elif not trangThai:
        query = query.filter(or_(ChiTietChiDinhCLS.TrangThai == "ChoThucHien",
                                 (ChiTietChiDinhCLS.TrangThai == "DaHuy") & (HoaDon.TrangThai == "Đã thanh toán") & ChiTietChiDinhCLS.HoanTienLuc.is_(None)))
    if q and q.strip():
        mau = _mau_tim(q)
        query = query.filter(or_(_co(BenhNhan.HoTen, mau), _co(BenhNhan.MaBenhNhan, mau), _co(DichVuCanLamSang.TenDichVu, mau), _co(PhieuChiDinhCLS.MaHoaDon, mau)))
    rows = query.order_by(PhieuChiDinhCLS.NgayChiDinh, ChiTietChiDinhCLS.MaCTCD).limit(soDong).all()
    return [_dong_nv(*r) for r in rows]


class KetQuaReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    KetQua: str = Field(min_length=1, max_length=2000)
    BatThuong: bool = False


@nhan_vien.put("/cls/items/{ma_ctcd}/result")
def nhap_ket_qua(ma_ctcd: str, req: KetQuaReq, staff: NhanVien = Depends(get_current_staff), db: Session = Depends(get_db)):
    """Nhập kết quả một dịch vụ đã thu tiền (một lần, không sửa). Hết chỉ định chờ thì ca tự chuyển 'Có kết quả' và hiện ưu tiên ở bác sĩ."""
    ket_qua = " ".join(req.KetQua.split()) if "\n" not in req.KetQua else "\n".join(" ".join(d.split()) for d in req.KetQua.strip().splitlines())
    if not ket_qua.strip():
        raise HTTPException(status_code=422, detail="Kết quả không được để trống")
    row = (db.query(ChiTietChiDinhCLS.MaCTCD, PhieuChiDinhCLS.MaHoaDon, PhieuChiDinhCLS.MaPhieuTiepNhan, PhieuTiepNhan.MaDatLich)
           .join(PhieuChiDinhCLS, PhieuChiDinhCLS.MaChiDinh == ChiTietChiDinhCLS.MaChiDinh)
           .join(PhieuTiepNhan, PhieuTiepNhan.MaPhieuTiepNhan == PhieuChiDinhCLS.MaPhieuTiepNhan)
           .filter(ChiTietChiDinhCLS.MaCTCD == ma_ctcd.strip()).first())
    if not row:
        raise HTTPException(status_code=404, detail="Không tìm thấy chỉ định")
    _, ma_hd, ma_ptn, ma_dl = row
    ptn = db.query(PhieuTiepNhan).filter(PhieuTiepNhan.MaPhieuTiepNhan == ma_ptn).with_for_update().one()      # thứ tự khóa: ca -> lượt đặt -> hóa đơn -> dòng
    _, hd = khoa_dat_lich_va_hoa_don(db, ma_dl, ma_hd)
    ct = db.query(ChiTietChiDinhCLS).filter(ChiTietChiDinhCLS.MaCTCD == ma_ctcd.strip()).populate_existing().with_for_update().one()
    if ct.TrangThai != "ChoThucHien":
        raise HTTPException(status_code=409, detail="Dịch vụ này đã có kết quả hoặc đã hủy (%s)" % ct.TrangThai)
    if ptn.TrangThai in ("Hoàn thành", "Đã hủy"):
        raise HTTPException(status_code=409, detail="Ca khám đã kết thúc")
    if hd is None or hd.TrangThai != "Đã thanh toán":
        raise HTTPException(status_code=409, detail="Chưa thu tiền cận lâm sàng của dịch vụ này (hóa đơn %s), chưa nhập được kết quả" % (ma_hd or "?"))
    ct.TrangThai, ct.KetQua, ct.BatThuong = "CoKetQua", ket_qua, bool(req.BatThuong)
    ct.MaTaiKhoanNhap, ct.NgayCoKetQua = staff.MaTaiKhoan, bay_gio_vn()
    db.commit()
    db.refresh(ptn)
    return {"message": "Đã nhập kết quả", "MaCTCD": ct.MaCTCD, "TrangThai": ct.TrangThai, "TrangThaiCa": ptn.TrangThai}


@nhan_vien.put("/cls/items/{ma_ctcd}/refunded")
def hoan_tien_cls(ma_ctcd: str, staff: NhanVien = Depends(get_current_staff), db: Session = Depends(get_db)):
    """Ghi nhận ĐÃ hoàn tiền (chuyển tiền làm ngoài hệ thống) cho dòng cận lâm sàng đã hủy mà hóa đơn đã thu. Một lần."""
    row = (db.query(PhieuChiDinhCLS.MaHoaDon, PhieuChiDinhCLS.MaPhieuTiepNhan, PhieuTiepNhan.MaDatLich)
           .join(ChiTietChiDinhCLS, ChiTietChiDinhCLS.MaChiDinh == PhieuChiDinhCLS.MaChiDinh)
           .join(PhieuTiepNhan, PhieuTiepNhan.MaPhieuTiepNhan == PhieuChiDinhCLS.MaPhieuTiepNhan)
           .filter(ChiTietChiDinhCLS.MaCTCD == ma_ctcd.strip()).first())
    if not row:
        raise HTTPException(status_code=404, detail="Không tìm thấy chỉ định")
    ma_hd, ma_ptn, ma_dl = row
    db.query(PhieuTiepNhan).filter(PhieuTiepNhan.MaPhieuTiepNhan == ma_ptn).with_for_update().one()
    dl, hd = khoa_dat_lich_va_hoa_don(db, ma_dl, ma_hd)
    ct = db.query(ChiTietChiDinhCLS).filter(ChiTietChiDinhCLS.MaCTCD == ma_ctcd.strip()).populate_existing().with_for_update().one()
    if ct.TrangThai != "DaHuy" or hd is None or hd.TrangThai != "Đã thanh toán":
        raise HTTPException(status_code=409, detail="Chỉ ghi hoàn tiền cho dịch vụ đã hủy mà hóa đơn đã thu")
    if ct.HoanTienLuc is not None:
        raise HTTPException(status_code=409, detail="Dòng này đã được ghi nhận hoàn tiền trước đó")
    ct.HoanTienLuc, ct.MaNhanVienHoan = bay_gio_vn(), staff.MaNhanVien
    db.add(LichSuDatLich(MaLichSu=tao_ma("LS"), MaDatLich=dl.MaDatLich, ThoiGianThayDoi=bay_gio_vn(),
                         NoiDung=("Hoàn tiền dịch vụ cận lâm sàng %s (hóa đơn %s, nhân viên %s, %d đồng)" % (ct.MaCTCD, hd.MaHoaDon, staff.MaNhanVien, int(ct.DonGia)))[:255],
                         TrangThai=dl.TrangThai))
    db.commit()
    return {"message": "Đã ghi nhận hoàn tiền", "MaCTCD": ct.MaCTCD, "SoTien": float(ct.DonGia)}


# ====================================================================== Quản trị: danh mục
class DichVuReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    TenDichVu: str = Field(min_length=1, max_length=150)
    Nhom: str = Field(pattern=NHOM)
    DonGia: float = Field(ge=0, le=100_000_000)
    MoTa: Optional[str] = Field(default=None, max_length=300)
    TrangThai: bool = True


_TIEN_TO = {"XetNghiem": "XN", "HinhAnh": "HA", "ThamDo": "TD"}


@quan_tri.get("/cls/services")
def ds_dich_vu_admin(db: Session = Depends(get_db)):
    return [_dong_dich_vu(d) for d in db.query(DichVuCanLamSang).order_by(DichVuCanLamSang.Nhom, DichVuCanLamSang.MaDichVuCLS).all()]


@quan_tri.post("/cls/services")
def them_dich_vu(req: DichVuReq, db: Session = Depends(get_db)):
    ten = " ".join(req.TenDichVu.split())
    if db.query(DichVuCanLamSang.MaDichVuCLS).filter(func.lower(DichVuCanLamSang.TenDichVu) == ten.lower()).first():
        raise HTTPException(status_code=409, detail="Đã có dịch vụ trùng tên")
    tt = _TIEN_TO[req.Nhom]
    so = [int(m[2:]) for (m,) in db.query(DichVuCanLamSang.MaDichVuCLS).filter(DichVuCanLamSang.MaDichVuCLS.like(tt + "%")) if m[2:].isdigit()]
    ma = "%s%02d" % (tt, (max(so) + 1) if so else 1)
    db.add(DichVuCanLamSang(MaDichVuCLS=ma, TenDichVu=ten, Nhom=req.Nhom, DonGia=req.DonGia, MoTa=(req.MoTa or "").strip() or None, TrangThai=req.TrangThai))
    db.commit()
    return {"message": "Đã thêm dịch vụ", "MaDichVuCLS": ma}


@quan_tri.put("/cls/services/{ma}")
def sua_dich_vu(ma: str, req: DichVuReq, db: Session = Depends(get_db)):
    """Sửa dịch vụ. Đổi giá chỉ áp dụng cho chỉ định MỚI (chỉ định cũ giữ giá đã chụp)."""
    d = db.get(DichVuCanLamSang, ma.strip())
    if not d:
        raise HTTPException(status_code=404, detail="Không tìm thấy dịch vụ")
    ten = " ".join(req.TenDichVu.split())
    if db.query(DichVuCanLamSang.MaDichVuCLS).filter(func.lower(DichVuCanLamSang.TenDichVu) == ten.lower(), DichVuCanLamSang.MaDichVuCLS != d.MaDichVuCLS).first():
        raise HTTPException(status_code=409, detail="Đã có dịch vụ trùng tên")
    if req.Nhom != d.Nhom and db.query(ChiTietChiDinhCLS.MaCTCD).filter(ChiTietChiDinhCLS.MaDichVuCLS == d.MaDichVuCLS).first():
        raise HTTPException(status_code=409, detail="Dịch vụ đã được chỉ định, không đổi nhóm")
    d.TenDichVu, d.Nhom, d.DonGia, d.MoTa, d.TrangThai = ten, req.Nhom, req.DonGia, (req.MoTa or "").strip() or None, req.TrangThai
    db.commit()
    return {"message": "Đã cập nhật dịch vụ"}


class IcdReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    MaICD: str = Field(pattern=r"^[A-Z][0-9]{2}(\.[0-9A-Z]{1,4})?$")
    TenBenh: str = Field(min_length=1, max_length=200)
    Nhom: Optional[str] = Field(default=None, max_length=60)


@quan_tri.get("/icd")
def ds_icd_admin(q: str = Query(default="", max_length=100), soDong: int = Query(default=100, ge=1, le=500), db: Session = Depends(get_db)):
    query = db.query(ICD10)
    if q.strip():
        mau = _mau_tim(q)
        query = query.filter(or_(_co(ICD10.MaICD, mau), _co(ICD10.TenBenh, mau)))
    return [{"MaICD": i.MaICD, "TenBenh": i.TenBenh, "Nhom": i.Nhom} for i in query.order_by(ICD10.MaICD).limit(soDong).all()]


@quan_tri.post("/icd")
def them_icd(req: IcdReq, db: Session = Depends(get_db)):
    if db.get(ICD10, req.MaICD):
        raise HTTPException(status_code=409, detail="Mã ICD-10 đã có")
    db.add(ICD10(MaICD=req.MaICD, TenBenh=" ".join(req.TenBenh.split()), Nhom=(req.Nhom or "").strip() or None))
    db.commit()
    return {"message": "Đã thêm mã ICD-10", "MaICD": req.MaICD}


# ====================================================================== Bệnh nhân
@benh_nhan.get("/cls")
def cls_cua_toi(patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    """Chỉ định và kết quả cận lâm sàng của chính bệnh nhân, mới nhất trước. Nội dung kết quả chỉ hiện sau khi bác sĩ hoàn tất phiếu khám."""
    rows = (db.query(PhieuTiepNhan, DatLichKham, LichPhongKham, BacSi.HoTen)
            .join(DatLichKham, DatLichKham.MaDatLich == PhieuTiepNhan.MaDatLich)
            .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
            .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
            .join(BacSi, BacSi.MaBacSi == LichLamViec.MaBacSi)
            .filter(DatLichKham.MaBenhNhan == patient.MaBenhNhan,
                    PhieuTiepNhan.MaPhieuTiepNhan.in_(db.query(PhieuChiDinhCLS.MaPhieuTiepNhan)))
            .order_by(LichPhongKham.NgayKham.desc(), PhieuTiepNhan.NgayTiepNhan.desc()).limit(50).all())
    ket_qua = []
    for ptn, dl, lp, ten_bs in rows:
        xong = ptn.TrangThai == "Hoàn thành"
        ket_qua.append({"MaPhieuTiepNhan": ptn.MaPhieuTiepNhan, "MaDatLich": dl.MaDatLich, "NgayKham": lp.NgayKham, "TenBacSi": ten_bs, "TrangThaiCa": ptn.TrangThai,
                        "KetQuaDaCongBo": xong, "CacDot": cls_cua_ca(db, ptn.MaPhieuTiepNhan, hien_ket_qua=xong)})
    return ket_qua
