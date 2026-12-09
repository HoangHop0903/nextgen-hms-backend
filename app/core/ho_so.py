"""Truy vấn hồ sơ khám dùng chung cho cổng bệnh nhân, bác sĩ, quản trị. v2: phiếu khám không còn MaBenhNhan/MaBacSi,
nên đi qua PhieuTiepNhan -> DatLichKham -> LichLamViec -> BacSi."""
from sqlalchemy import desc
from sqlalchemy.orm import Session

from app.models.models import (BacSi, BenhNhan, ChiTietDonThuoc, DatLichKham, DonThuoc, HoSoBenhAn, LichLamViec,
                               PhieuKham, PhieuTiepNhan, Thuoc)


def lich_su_kham(db: Session, ma_benh_nhan: str, ma_bac_si: str = None) -> list:
    q = (db.query(PhieuKham, BacSi, DatLichKham.MaDatLich)
         .join(PhieuTiepNhan, PhieuTiepNhan.MaPhieuTiepNhan == PhieuKham.MaPhieuTiepNhan)
         .join(DatLichKham, DatLichKham.MaDatLich == PhieuTiepNhan.MaDatLich)
         .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
         .join(BacSi, BacSi.MaBacSi == LichLamViec.MaBacSi)
         .filter(DatLichKham.MaBenhNhan == ma_benh_nhan))
    if ma_bac_si:
        q = q.filter(LichLamViec.MaBacSi == ma_bac_si)
    rows = q.order_by(desc(PhieuKham.NgayKham)).all()
    if not rows:
        return []
    don = {d.MaPhieuKham: d for d in db.query(DonThuoc).filter(DonThuoc.MaPhieuKham.in_([pk.MaPhieuKham for pk, _, _ in rows])).all()}
    chi_tiet = {}
    if don:
        for ct, th in (db.query(ChiTietDonThuoc, Thuoc).join(Thuoc, Thuoc.MaThuoc == ChiTietDonThuoc.MaThuoc)
                       .filter(ChiTietDonThuoc.MaDonThuoc.in_([d.MaDonThuoc for d in don.values()])).all()):
            chi_tiet.setdefault(ct.MaDonThuoc, []).append({"TenThuoc": th.TenThuoc, "DonViTinh": th.DonViTinh, "SoLuong": ct.SoLuong,
                                                           "LieuDung": ct.LieuDung, "SoNgayDung": ct.SoNgayDung})
    ket_qua = []
    for pk, bs, ma_dl in rows:
        d = don.get(pk.MaPhieuKham)
        thuoc = chi_tiet.get(d.MaDonThuoc, []) if d else []
        ket_qua.append({"_ma_bac_si": bs.MaBacSi, "MaPhieuKham": pk.MaPhieuKham, "NgayKham": pk.NgayKham, "TrieuChung": pk.TrieuChung,
                        "ChanDoan": pk.ChanDoan, "KetLuan": pk.KetLuan, "MaICD": pk.MaICD, "HuongXuTri": pk.HuongXuTri, "LoiDan": pk.LoiDan, "NgayTaiKham": pk.NgayTaiKham,
                        "BacSiKham": bs.HoTen, "TenBacSi": bs.HoTen,
                        "DonThuoc": [{k: v for k, v in t.items() if k != "DonViTinh"} for t in thuoc],
                        "_don": ({"MaDonThuoc": d.MaDonThuoc, "MaPhieuKham": pk.MaPhieuKham, "MaDatLich": ma_dl, "NgayKe": d.NgayKe, "GhiChu": d.GhiChu, "ChiTiet": thuoc} if d else None)})
    return ket_qua


def chi_tiet_benh_nhan(db: Session, bn: BenhNhan, ma_bac_si: str = None, lich_su: list = None) -> dict:
    """lich_su: kết quả lich_su_kham đã có sẵn (tránh truy vấn lại). Khóa bắt đầu bằng '_' là nội bộ, không trả ra ngoài."""
    hs = db.query(HoSoBenhAn).filter(HoSoBenhAn.MaBenhNhan == bn.MaBenhNhan).first()
    if lich_su is None:
        lich_su = lich_su_kham(db, bn.MaBenhNhan, ma_bac_si)
    gan_nhat = next((p["KetLuan"] or p["ChanDoan"] for p in lich_su if p["KetLuan"] or p["ChanDoan"]), "")
    return {
        "BenhNhan": {"MaBenhNhan": bn.MaBenhNhan, "HoTen": bn.HoTen, "NgaySinh": bn.NgaySinh.isoformat() if bn.NgaySinh else None,
                     "GioiTinh": bn.GioiTinh, "SDT": bn.SDT, "DiaChi": bn.DiaChi, "SoBHYT": bn.SoBHYT,
                     "TienSuDiUng": bn.TienSuDiUng, "AnhDaiDien": bn.AnhDaiDien},
        # v2 bỏ cột HoSoBenhAn.KetQuaGanNhat: giữ khóa cũ cho giao diện, giá trị lấy từ kết luận phiếu khám gần nhất
        "HoSoBenhAn": {"TienSuBenh": hs.TienSuBenh if hs and hs.TienSuBenh else "", "KetQuaGanNhat": gan_nhat or "",
                       "GhiChu": hs.GhiChu if hs and hs.GhiChu else ""},
        "LichSuKham": [{k: v for k, v in p.items() if k != "TenBacSi" and not k.startswith("_")} for p in lich_su],
    }
