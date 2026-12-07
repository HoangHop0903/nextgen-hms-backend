"""Hỗ trợ dạng hội thoại hai chiều (bệnh nhân <-> nhân viên) dùng chung cho cổng bệnh nhân, nhân viên và quản trị.
Tin đầu tiên là chính YeuCauHoTro.NoiDung (bệnh nhân); các tin sau nằm ở PhanHoiHoTro với NguoiGui = 'NhanVien' hoặc 'BenhNhan'.
Quyền: bệnh nhân chỉ thấy hội thoại của mình; nhân viên thấy mọi hội thoại; quản trị chỉ đọc. Hội thoại đã đóng không nhận thêm tin."""
import datetime
from typing import Dict, Iterable, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.tien_ich import bay_gio_vn
from app.models.models import BenhNhan, NhanVien, PhanHoiHoTro, YeuCauHoTro

TOI_DA_TIN_MOI_YEU_CAU = 200      # trần số tin trong một hội thoại
TOI_DA_TIN_LIEN_TIEP = 5          # bệnh nhân gửi liên tiếp tối đa 5 tin khi nhân viên chưa trả lời (chống làm ngập)


def tin_nhan(db: Session, ds_yeu_cau: Iterable[YeuCauHoTro], hien_ten_nhan_vien: bool = True) -> Dict[str, List[dict]]:
    """{MaYeuCau: [tin cũ nhất trước]} gồm cả tin đầu. Mỗi tin: Ma, NguoiGui, Ten, NoiDung, Ngay.
    hien_ten_nhan_vien=False (dùng cho bệnh nhân): tin của nhân viên chỉ ghi nhãn chung, không lộ họ tên."""
    ds_yeu_cau = list(ds_yeu_cau)
    kq = {}
    if not ds_yeu_cau:
        return kq
    ten_bn = dict(db.query(BenhNhan.MaBenhNhan, BenhNhan.HoTen).filter(BenhNhan.MaBenhNhan.in_({y.MaBenhNhan for y in ds_yeu_cau})))
    for y in ds_yeu_cau:
        kq[y.MaYeuCau] = [{"Ma": y.MaYeuCau, "NguoiGui": "BenhNhan", "Ten": ten_bn.get(y.MaBenhNhan), "NoiDung": y.NoiDung, "Ngay": y.NgayGui}]
    rows = (db.query(PhanHoiHoTro, NhanVien.HoTen).outerjoin(NhanVien, NhanVien.MaNhanVien == PhanHoiHoTro.MaNhanVien)
            .filter(PhanHoiHoTro.MaYeuCau.in_(list(kq))).order_by(PhanHoiHoTro.NgayPhanHoi, PhanHoiHoTro.MaPhanHoi))
    chu = {y.MaYeuCau: y for y in ds_yeu_cau}
    for ph, ten_nv in rows:
        ten = (ten_nv if hien_ten_nhan_vien else "Nhân viên hỗ trợ") if ph.NguoiGui == "NhanVien" else ten_bn.get(chu[ph.MaYeuCau].MaBenhNhan)
        kq[ph.MaYeuCau].append({"Ma": ph.MaPhanHoi, "NguoiGui": ph.NguoiGui, "Ten": ten, "NoiDung": ph.NoiDung, "Ngay": ph.NgayPhanHoi})
    return kq


def so_tin_nhan_chua_doc_cua_benh_nhan(db: Session, ds_yeu_cau: Iterable[YeuCauHoTro]) -> Dict[str, int]:
    """Số tin của NHÂN VIÊN mới hơn lần bệnh nhân mở hội thoại lần cuối (chưa từng mở: tính mọi tin của nhân viên)."""
    ds = list(ds_yeu_cau)
    kq = {y.MaYeuCau: 0 for y in ds}
    if not ds:
        return kq
    moc = {y.MaYeuCau: y.BenhNhanXemLuc for y in ds}
    for ma, ngay in db.query(PhanHoiHoTro.MaYeuCau, PhanHoiHoTro.NgayPhanHoi).filter(PhanHoiHoTro.MaYeuCau.in_(list(kq)), PhanHoiHoTro.NguoiGui == "NhanVien"):
        if moc[ma] is None or ngay > moc[ma]:
            kq[ma] += 1
    return kq


def hoat_dong_benh_nhan_moi_nhat(db: Session, ds_yeu_cau: Iterable[YeuCauHoTro]) -> Dict[str, datetime.datetime]:
    """Thời điểm tin MỚI NHẤT của bệnh nhân trong từng hội thoại (tin đầu hoặc tin sau)."""
    ds = list(ds_yeu_cau)
    kq = {y.MaYeuCau: y.NgayGui for y in ds}
    if ds:
        for ma, ngay in (db.query(PhanHoiHoTro.MaYeuCau, func.max(PhanHoiHoTro.NgayPhanHoi)).filter(PhanHoiHoTro.MaYeuCau.in_(list(kq)), PhanHoiHoTro.NguoiGui == "BenhNhan")
                         .group_by(PhanHoiHoTro.MaYeuCau)):
            if ngay > kq[ma]:
                kq[ma] = ngay
    return kq


def nhan_vien_chua_doc(db: Session, ds_yeu_cau: Iterable[YeuCauHoTro]) -> Dict[str, bool]:
    """Hội thoại chưa đóng có tin của bệnh nhân mới hơn lần nhân viên mở lần cuối (hoặc chưa ai mở)."""
    ds = list(ds_yeu_cau)
    moi = hoat_dong_benh_nhan_moi_nhat(db, ds)
    return {y.MaYeuCau: y.TrangThai != "DaDong" and (y.NhanVienXemLuc is None or moi[y.MaYeuCau] > y.NhanVienXemLuc) for y in ds}


def tin_cuoi_luc(db: Session, yc: YeuCauHoTro) -> datetime.datetime:
    """Thời điểm tin mới nhất (của bất kỳ bên nào) trong hội thoại."""
    moi = db.query(func.max(PhanHoiHoTro.NgayPhanHoi)).filter(PhanHoiHoTro.MaYeuCau == yc.MaYeuCau).scalar()
    return moi if moi is not None and moi > yc.NgayGui else yc.NgayGui


def thoi_diem_tin_tiep(db: Session, yc: YeuCauHoTro) -> datetime.datetime:
    """Thời điểm cho tin sắp thêm: luôn LỚN HƠN HẲN tin trước (cộng 1 micro giây khi trùng) để so sánh "đã đọc" bằng > không bao giờ nhầm."""
    return max(bay_gio_vn(), tin_cuoi_luc(db, yc) + datetime.timedelta(microseconds=1))


def moc_da_thay(db: Session, yc: YeuCauHoTro, da_thay_den: Optional[datetime.datetime]) -> datetime.datetime:
    """Mốc "đã đọc tới": client báo tin cuối mà người dùng THỰC SỰ đã thấy (không vượt tin mới nhất hiện có). Không báo thì coi như đã thấy hết
    (tương thích bản cũ). Nhờ vậy tin đến sau khi tải màn hình không bị đánh dấu đã đọc oan."""
    cuoi = tin_cuoi_luc(db, yc)
    return min(da_thay_den, cuoi) if da_thay_den is not None else cuoi
