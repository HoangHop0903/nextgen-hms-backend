"""Cận lâm sàng: tạo đợt chỉ định (kèm hóa đơn riêng), hủy chỉ định, dựng danh sách chỉ định của một ca.
Luật tiền và trạng thái được CSDL chốt bằng trigger (sql/21); ở đây chỉ làm đúng thứ tự thao tác và báo lỗi dễ hiểu.
THỨ TỰ KHÓA chung toàn hệ thống: lịch phòng (advisory) -> PhieuTiepNhan -> DatLichKham -> HoaDon -> dòng chỉ định."""
import datetime
from decimal import Decimal
from typing import List, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.tien_ich import bay_gio_vn, tao_ma
from app.models.models import (BacSi, ChiTietChiDinhCLS, ChiTietHoaDon, DatLichKham, DichVuCanLamSang, HoaDon, PhieuChiDinhCLS,
                               PhieuTiepNhan)

DA_TT = "Đã thanh toán"
CHUA_TT = "Chưa thanh toán"
TT_CHO_CHI_DINH = ("Đang khám", "Chờ kết quả", "Có kết quả")
NHOM_TEN = {"XetNghiem": "Xét nghiệm", "HinhAnh": "Chẩn đoán hình ảnh", "ThamDo": "Thăm dò chức năng"}


def khoa_dat_lich_va_hoa_don(db: Session, ma_dat_lich: str, ma_hoa_don: Optional[str] = None):
    """Khóa DatLichKham rồi HoaDon (cùng thứ tự với thu tiền mặt, VNPay, hủy lịch) để không bế tắc. Trả (lịch, hóa đơn hoặc None)."""
    dl = db.query(DatLichKham).filter(DatLichKham.MaDatLich == ma_dat_lich).with_for_update().first()
    hd = db.query(HoaDon).filter(HoaDon.MaHoaDon == ma_hoa_don).with_for_update().first() if ma_hoa_don else None
    return dl, hd


def tao_dot_chi_dinh(db: Session, ptn: PhieuTiepNhan, bs: BacSi, ma_dich_vu: List[str], ghi_chu: Optional[str], tam_dung: bool) -> dict:
    """Tạo một đợt chỉ định + hóa đơn CLS (chưa thu) trong cùng giao dịch của người gọi. ptn phải đã được khóa. Chỉ flush."""
    if ptn.TrangThai not in TT_CHO_CHI_DINH:
        raise HTTPException(status_code=409, detail="Chỉ chỉ định cận lâm sàng khi ca đang khám hoặc đang chờ kết quả (hiện là '%s'; hãy bấm Bắt đầu khám trước)" % ptn.TrangThai)
    ma_dich_vu = [m.strip() for m in ma_dich_vu]
    if len(set(ma_dich_vu)) != len(ma_dich_vu):
        raise HTTPException(status_code=422, detail="Mỗi dịch vụ chỉ xuất hiện một lần trong một đợt chỉ định")
    dv = {d.MaDichVuCLS: d for d in db.query(DichVuCanLamSang).filter(DichVuCanLamSang.MaDichVuCLS.in_(ma_dich_vu)).all()}
    for m in ma_dich_vu:
        if m not in dv or not dv[m].TrangThai:
            raise HTTPException(status_code=400, detail="Dịch vụ cận lâm sàng %s không tồn tại hoặc đã ngừng" % m)
    da_co = [r[0] for r in db.query(DichVuCanLamSang.TenDichVu).join(ChiTietChiDinhCLS, ChiTietChiDinhCLS.MaDichVuCLS == DichVuCanLamSang.MaDichVuCLS)
             .join(PhieuChiDinhCLS, PhieuChiDinhCLS.MaChiDinh == ChiTietChiDinhCLS.MaChiDinh)
             .filter(PhieuChiDinhCLS.MaPhieuTiepNhan == ptn.MaPhieuTiepNhan, ChiTietChiDinhCLS.MaDichVuCLS.in_(ma_dich_vu),
                     ChiTietChiDinhCLS.TrangThai != "DaHuy").all()]
    if da_co:
        raise HTTPException(status_code=409, detail="Đã chỉ định trong ca này (chưa hủy): " + "; ".join(da_co))
    bay_gio = bay_gio_vn()
    ngay_dat = db.query(DatLichKham.NgayDat).filter(DatLichKham.MaDatLich == ptn.MaDatLich).scalar()
    hd = HoaDon(MaHoaDon=tao_ma("HD"), MaDatLich=ptn.MaDatLich, LoaiHoaDon="CLS", TongTien=Decimal(0), NgayLap=max(bay_gio, ngay_dat), TrangThai=CHUA_TT)
    db.add(hd)
    db.flush()
    cd = PhieuChiDinhCLS(MaChiDinh=tao_ma("CD"), MaPhieuTiepNhan=ptn.MaPhieuTiepNhan, MaBacSi=bs.MaBacSi, NgayChiDinh=max(bay_gio, ptn.NgayTiepNhan),
                         GhiChuLamSang=(ghi_chu or "").strip() or None, MaHoaDon=hd.MaHoaDon)
    db.add(cd)
    db.flush()
    dong = []
    for m in ma_dich_vu:
        ct = ChiTietChiDinhCLS(MaCTCD=tao_ma("CC"), MaChiDinh=cd.MaChiDinh, MaDichVuCLS=m, DonGia=dv[m].DonGia)   # giá chụp từ danh mục hiện hành
        db.add(ct)
        dong.append(ct)
    db.flush()
    for ct in dong:
        db.add(ChiTietHoaDon(MaCTHD=tao_ma("CT"), MaHoaDon=hd.MaHoaDon, MaCTCD=ct.MaCTCD, SoLuong=1, DonGia=ct.DonGia))
    db.flush()
    if tam_dung and ptn.TrangThai in ("Đang khám", "Có kết quả"):
        ptn.TrangThai = "Chờ kết quả"
        db.flush()
    return {"MaChiDinh": cd.MaChiDinh, "MaHoaDon": hd.MaHoaDon, "SoDichVu": len(dong), "TrangThaiCa": ptn.TrangThai}


def huy_chi_tiet(db: Session, ct: ChiTietChiDinhCLS, ly_do: str) -> dict:
    """Hủy một dòng đang chờ thực hiện. Đã khóa lịch/hóa đơn bởi người gọi.
    - Hóa đơn CHƯA thu: bỏ dòng khỏi hóa đơn (hết dòng thì xóa luôn hóa đơn).
    - Hóa đơn ĐÃ thu: dòng giữ nguyên (hóa đơn đã thu không sửa), dòng này thành 'cần hoàn tiền' để nhân viên hoàn cho bệnh nhân."""
    if ct.TrangThai != "ChoThucHien":
        raise HTTPException(status_code=409, detail="Chỉ hủy được chỉ định đang chờ thực hiện (hiện là '%s')" % ct.TrangThai)
    cd = db.get(PhieuChiDinhCLS, ct.MaChiDinh)
    hd = db.get(HoaDon, cd.MaHoaDon) if cd.MaHoaDon else None
    ly_do = " ".join((ly_do or "").split())[:200]
    if not ly_do:
        raise HTTPException(status_code=422, detail="Cần nhập lý do hủy")
    can_hoan = bool(hd and hd.TrangThai == DA_TT)
    if hd is not None and not can_hoan:
        db.query(ChiTietHoaDon).filter(ChiTietHoaDon.MaCTCD == ct.MaCTCD).delete(synchronize_session=False)
        db.flush()
    ct.TrangThai = "DaHuy"
    ct.LyDoHuy = ly_do
    ct.NgayHuy = bay_gio_vn()
    db.flush()
    if hd is not None and not can_hoan:
        con = db.query(ChiTietHoaDon.MaCTHD).filter(ChiTietHoaDon.MaHoaDon == hd.MaHoaDon).first()
        if con is None:
            cd.MaHoaDon = None
            db.flush()
            db.delete(hd)
            db.flush()
    return {"MaCTCD": ct.MaCTCD, "TrangThai": ct.TrangThai, "CanHoanTien": can_hoan, "DonGia": float(ct.DonGia)}


def cls_cua_ca(db: Session, ma_phieu_tiep_nhan: str, hien_ket_qua: bool = True) -> list:
    """Các đợt chỉ định của một ca, mỗi đợt kèm hóa đơn và từng dịch vụ (trạng thái, kết quả, có cần hoàn tiền không)."""
    dots = db.query(PhieuChiDinhCLS).filter(PhieuChiDinhCLS.MaPhieuTiepNhan == ma_phieu_tiep_nhan).order_by(PhieuChiDinhCLS.NgayChiDinh, PhieuChiDinhCLS.MaChiDinh).all()
    if not dots:
        return []
    ma_hd = [d.MaHoaDon for d in dots if d.MaHoaDon]
    hds = {h.MaHoaDon: h for h in db.query(HoaDon).filter(HoaDon.MaHoaDon.in_(ma_hd)).all()} if ma_hd else {}
    ten_bs = dict(db.query(BacSi.MaBacSi, BacSi.HoTen).filter(BacSi.MaBacSi.in_({d.MaBacSi for d in dots})).all())
    chi_tiet = {}
    for ct, dv in (db.query(ChiTietChiDinhCLS, DichVuCanLamSang).join(DichVuCanLamSang, DichVuCanLamSang.MaDichVuCLS == ChiTietChiDinhCLS.MaDichVuCLS)
                   .filter(ChiTietChiDinhCLS.MaChiDinh.in_([d.MaChiDinh for d in dots])).order_by(ChiTietChiDinhCLS.MaCTCD).all()):
        chi_tiet.setdefault(ct.MaChiDinh, []).append((ct, dv))
    ket_qua = []
    for d in dots:
        h = hds.get(d.MaHoaDon)
        da_thu = bool(h and h.TrangThai == DA_TT)
        dong = []
        for ct, dv in chi_tiet.get(d.MaChiDinh, []):
            co_kq = ct.TrangThai == "CoKetQua"
            dong.append({"MaCTCD": ct.MaCTCD, "MaDichVuCLS": dv.MaDichVuCLS, "TenDichVu": dv.TenDichVu, "Nhom": dv.Nhom, "NhomTen": NHOM_TEN.get(dv.Nhom, dv.Nhom),
                         "DonGia": float(ct.DonGia), "TrangThai": ct.TrangThai,
                         "KetQua": ct.KetQua if (co_kq and hien_ket_qua) else None, "BatThuong": ct.BatThuong if (co_kq and hien_ket_qua) else None,
                         "NgayCoKetQua": ct.NgayCoKetQua if co_kq else None, "LyDoHuy": ct.LyDoHuy, "NgayHuy": ct.NgayHuy,
                         "DaThu": da_thu, "CanHoanTien": ct.TrangThai == "DaHuy" and da_thu and ct.HoanTienLuc is None, "DaHoanTien": ct.HoanTienLuc is not None})
        ket_qua.append({"MaChiDinh": d.MaChiDinh, "NgayChiDinh": d.NgayChiDinh, "GhiChuLamSang": d.GhiChuLamSang, "BacSiChiDinh": ten_bs.get(d.MaBacSi),
                        "MaHoaDon": d.MaHoaDon, "TrangThaiHoaDon": h.TrangThai if h else None, "TongTien": float(h.TongTien) if h else 0.0,
                        "PhuongThucThanhToan": h.PhuongThucThanhToan if h else None, "ChiTiet": dong})
    return ket_qua
