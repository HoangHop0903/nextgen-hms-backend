"""Truy vấn hồ sơ khám dùng chung cho cổng bệnh nhân, bác sĩ, quản trị. v2: phiếu khám không còn MaBenhNhan/MaBacSi,
nên đi qua PhieuTiepNhan -> DatLichKham -> LichLamViec -> BacSi."""
from sqlalchemy import desc
from sqlalchemy.orm import Session

from app.models.models import (BacSi, BenhNhan, ChiTietChiDinhCLS, ChiTietDonThuoc, DatLichKham, DichVuCanLamSang, DonThuoc, HoSoBenhAn, KhamLamSang,
                               LichLamViec, PhieuChiDinhCLS, PhieuKham, PhieuTiepNhan, Thuoc)


def lich_su_kham(db: Session, ma_benh_nhan: str, ma_bac_si: str = None, day_du: bool = False) -> list:
    """day_du=True: thêm khám lâm sàng + sinh hiệu (LamSang) và kết quả cận lâm sàng (CanLamSang) của từng lượt, dùng cho hồ sơ của bác sĩ / admin."""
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
    lam_sang, cls = {}, {}
    if day_du:
        ma_ptn = [pk.MaPhieuTiepNhan for pk, _, _ in rows]
        for k in db.query(KhamLamSang).filter(KhamLamSang.MaPhieuTiepNhan.in_(ma_ptn)).all():
            lam_sang[k.MaPhieuTiepNhan] = {"Mach": k.Mach, "HuyetApTamThu": k.HuyetApTamThu, "HuyetApTamTruong": k.HuyetApTamTruong, "NhietDo": float(k.NhietDo) if k.NhietDo is not None else None,
                                           "NhipTho": k.NhipTho, "SpO2": k.SpO2, "CanNang": float(k.CanNang) if k.CanNang is not None else None, "ChieuCao": float(k.ChieuCao) if k.ChieuCao is not None else None,
                                           "BenhSu": k.BenhSu, "TienSuBanThan": k.TienSuBanThan, "TienSuGiaDinh": k.TienSuGiaDinh, "KhamToanThan": k.KhamToanThan, "KhamBoPhan": k.KhamBoPhan, "ChanDoanSoBo": k.ChanDoanSoBo}
        for cd, ct, dv in (db.query(PhieuChiDinhCLS, ChiTietChiDinhCLS, DichVuCanLamSang)
                           .join(ChiTietChiDinhCLS, ChiTietChiDinhCLS.MaChiDinh == PhieuChiDinhCLS.MaChiDinh)
                           .join(DichVuCanLamSang, DichVuCanLamSang.MaDichVuCLS == ChiTietChiDinhCLS.MaDichVuCLS)
                           .filter(PhieuChiDinhCLS.MaPhieuTiepNhan.in_(ma_ptn), ChiTietChiDinhCLS.TrangThai == "CoKetQua")
                           .order_by(ChiTietChiDinhCLS.NgayCoKetQua, ChiTietChiDinhCLS.MaCTCD).all()):
            cls.setdefault(cd.MaPhieuTiepNhan, []).append({"TenDichVu": dv.TenDichVu, "Nhom": dv.Nhom, "KetQua": ct.KetQua, "BatThuong": bool(ct.BatThuong), "NgayCoKetQua": ct.NgayCoKetQua})
    ket_qua = []
    for pk, bs, ma_dl in rows:
        d = don.get(pk.MaPhieuKham)
        thuoc = chi_tiet.get(d.MaDonThuoc, []) if d else []
        ket_qua.append({"_ma_bac_si": bs.MaBacSi, "MaPhieuKham": pk.MaPhieuKham, "NgayKham": pk.NgayKham, "TrieuChung": pk.TrieuChung,
                        "ChanDoan": pk.ChanDoan, "KetLuan": pk.KetLuan, "MaICD": pk.MaICD, "HuongXuTri": pk.HuongXuTri, "LoiDan": pk.LoiDan, "NgayTaiKham": pk.NgayTaiKham,
                        "BacSiKham": bs.HoTen, "TenBacSi": bs.HoTen,
                        "DonThuoc": [{k: v for k, v in t.items() if k != "DonViTinh"} for t in thuoc],
                        **({"LamSang": lam_sang.get(pk.MaPhieuTiepNhan), "CanLamSang": cls.get(pk.MaPhieuTiepNhan, [])} if day_du else {}),
                        "_don": ({"MaDonThuoc": d.MaDonThuoc, "MaPhieuKham": pk.MaPhieuKham, "MaDatLich": ma_dl, "NgayKe": d.NgayKe, "GhiChu": d.GhiChu, "ChiTiet": thuoc} if d else None)})
    return ket_qua


def chi_tiet_benh_nhan(db: Session, bn: BenhNhan, ma_bac_si: str = None, lich_su: list = None, day_du: bool = False) -> dict:
    """lich_su: kết quả lich_su_kham đã có sẵn (tránh truy vấn lại). Khóa bắt đầu bằng '_' là nội bộ, không trả ra ngoài."""
    hs = db.query(HoSoBenhAn).filter(HoSoBenhAn.MaBenhNhan == bn.MaBenhNhan).first()
    if lich_su is None:
        lich_su = lich_su_kham(db, bn.MaBenhNhan, ma_bac_si, day_du)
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


_SINH_HIEU = ("Mach", "HuyetApTamThu", "HuyetApTamTruong", "NhietDo", "SpO2", "CanNang")


def dien_bien_sinh_hieu(db: Session, bn: BenhNhan, hom_nay) -> dict:
    """Số đo qua các lượt khám ĐÃ HOÀN TẤT (có phiếu khám) của một bệnh nhân, cũ trước mới sau, để vẽ biểu đồ.
    CHỈ trả ngày và con số: không bác sĩ, không triệu chứng, chẩn đoán hay ghi chú (bác sĩ được xem cả số đo của bác sĩ khác).
    Ngày của số đo là ngày TIẾP NHẬN (ngày bệnh nhân đến), không phải lúc hoàn tất phiếu: ca chờ cận lâm sàng có thể hoàn tất vào hôm sau.
    LaNguoiLon=False (chưa đủ 16 tuổi ở lần đo CŨ NHẤT, hoặc không rõ ngày sinh): giao diện không tô ngưỡng người lớn."""
    rows = (db.query(PhieuTiepNhan.NgayTiepNhan, KhamLamSang)
            .select_from(PhieuKham)
            .join(KhamLamSang, KhamLamSang.MaPhieuTiepNhan == PhieuKham.MaPhieuTiepNhan)
            .join(PhieuTiepNhan, PhieuTiepNhan.MaPhieuTiepNhan == PhieuKham.MaPhieuTiepNhan)
            .join(DatLichKham, DatLichKham.MaDatLich == PhieuTiepNhan.MaDatLich)
            .filter(DatLichKham.MaBenhNhan == bn.MaBenhNhan)
            .order_by(PhieuTiepNhan.NgayTiepNhan, PhieuKham.MaPhieuKham).all())
    diem = []
    for ngay, k in rows:
        so = {c: (None if getattr(k, c) is None else float(getattr(k, c))) for c in _SINH_HIEU}
        if any(v is not None for v in so.values()):
            diem.append({"NgayKham": ngay, **so})
    ns, moc = bn.NgaySinh, diem[0]["NgayKham"] if diem else hom_nay
    tuoi = None if ns is None else moc.year - ns.year - ((moc.month, moc.day) < (ns.month, ns.day))
    return {"LaNguoiLon": tuoi is not None and tuoi >= 16, "Diem": diem}
