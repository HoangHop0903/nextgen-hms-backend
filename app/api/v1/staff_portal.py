"""Cổng nhân viên (quầy tiếp nhận / thu ngân): tổng quan, lịch hẹn, bệnh nhân, đặt lịch tại quầy, tiếp nhận, hàng đợi,
hóa đơn, hoàn tiền, thuốc (chỉ đọc), yêu cầu hỗ trợ. Mục chỉ đọc không gắn với một nhân viên cụ thể cho phép thêm ADMIN."""
import datetime
import unicodedata
import logging
import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.security import OAuth2PasswordBearer
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import and_, desc, exists, func, literal, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.thu_dien_tu import gui_phieu
from app.api.v1.patient_portal import (CHO_XAC_NHAN, NOI_DUNG_THU_TRUNG, DA_HUY, DA_TT, DA_XAC_NHAN, HoSoYTeReq, _dong_hoa_don, _dong_nguoi_nha, _hhmm,
                                       _tao_lich_va_hoa_don, _thong_tin_benh_nhan, cap_nhat_ho_so, chi_tiet_hoa_don, get_doctor_schedule,
                                       get_doctors, get_services)
from app.core.dat_lich import TRANG_THAI_DAT_LICH, doi_trang_thai, khoa_lich_phong, ma_lich_phong_cua
from app.core import ho_tro
from app.core.database import get_db
from app.core.tien_ich import bay_gio_vn, tao_ma
from app.core.xac_thuc import tai_khoan_tu_token
from app.models.models import (BacSi, BangGiaKham, BenhNhan, BenhNhanNguoiNha, CaKham, ChiTietHoaDon, ChuyenKhoa, DatLichKham, HoaDon, HoSoBenhAn,
                               LichLamViec, LichPhongKham, LichSuDatLich, NguoiNha, NhanVien, PhanHoiHoTro, PhieuKham, PhieuTiepNhan,
                               PhongKham, TaiKhoan, Thuoc, YeuCauHoTro)
from app.schemas.schemas import CCCD as KieuCCCD, GIOI_TINH, SDT as KieuSDT

router = APIRouter()
log = logging.getLogger(__name__)
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login")

TIEN_TO_DA_HOAN = "ĐÃ HOÀN TIỀN: "  # + mã hóa đơn: một dòng LichSuDatLich cho mỗi hóa đơn đã hoàn (chống hoàn hai lần)
TRANG_THAI_HO_TRO = ("ChoXuLy", "DangXuLy", "DaPhanHoi", "DaDong")


# ------------------------------------------------------------------ Xác thực
def _nhan_vien_cua(tk: TaiKhoan, db: Session) -> NhanVien:
    nv = db.query(NhanVien).filter(NhanVien.MaTaiKhoan == tk.MaTaiKhoan).first()
    if not nv:
        raise HTTPException(status_code=404, detail="Không tìm thấy hồ sơ nhân viên")
    if not nv.TrangThai:
        raise HTTPException(status_code=403, detail="Hồ sơ nhân viên đã bị khóa")
    return nv


def get_current_staff(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)) -> NhanVien:
    tk = tai_khoan_tu_token(token, db)
    if (tk.VaiTro or '').upper() != 'NHANVIEN':
        raise HTTPException(status_code=403, detail='Chỉ tài khoản nhân viên mới dùng được chức năng này')
    return _nhan_vien_cua(tk, db)


def get_staff_or_admin(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)) -> TaiKhoan:
    """Cho mục chỉ đọc: nhân viên (còn hoạt động) hoặc quản trị viên."""
    tk = tai_khoan_tu_token(token, db)
    vai_tro = (tk.VaiTro or '').upper()
    if vai_tro == 'NHANVIEN':
        _nhan_vien_cua(tk, db)
    elif vai_tro != 'ADMIN':
        raise HTTPException(status_code=403, detail='Chỉ nhân viên hoặc quản trị viên mới dùng được chức năng này')
    return tk


# ------------------------------------------------------------------ Tiện ích chung
def _lap_bang_bo_dau():
    """Bảng đổi chữ có dấu -> không dấu (cả hoa lẫn thường, kể cả đ/Đ) để tìm kiếm không phụ thuộc gõ dấu."""
    co, khong = {}, {}
    for cp in range(0x00C0, 0x1EFA):
        ch = chr(cp); d = unicodedata.normalize("NFD", ch)
        if len(d) > 1 and d[0].isascii() and d[0].isalpha():
            co[ch] = d[0].lower()
    co["đ"] = co["Đ"] = "d"
    return "".join(co.keys()), "".join(co.values())


_CO_DAU, _KHONG_DAU = _lap_bang_bo_dau()
_BANG_PY = str.maketrans(_CO_DAU, _KHONG_DAU)


def _mau_tim(q: str) -> str:
    """Mẫu LIKE '%q%' không phân biệt hoa thường và DẤU tiếng Việt ("Quoc Bao" tìm được "Lê Quốc Bảo"),
    đã thoát ký tự đặc biệt (% _ \\) để từ khóa người dùng không thành ký tự đại diện. Dùng cùng _co()."""
    t = q.strip().translate(_BANG_PY).lower()
    return "%" + t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _co(cot, mau: str):
    """cot chứa mẫu (đã bỏ dấu và chữ thường ở cả hai phía; xem _mau_tim)."""
    return func.lower(func.translate(cot, _CO_DAU, _KHONG_DAU)).like(mau, escape="\\")


def _phan_trang(query, trang: int, so_dong: int, response: Response):
    """Trả phần trang; tổng số dòng ở tiêu đề X-Tong-So (cùng X-Trang, X-So-Dong) để phản hồi vẫn là một mảng."""
    response.headers["X-Tong-So"] = str(query.order_by(None).count())
    response.headers["X-Trang"] = str(trang)
    response.headers["X-So-Dong"] = str(so_dong)
    return query.offset((trang - 1) * so_dong).limit(so_dong)


def _da_hoan_tien(db: Session, ds_hoa_don: list) -> set:
    """Các mã hóa đơn (trong danh sách) đã có dòng 'ĐÃ HOÀN TIỀN: <mã>' ở LichSuDatLich."""
    if not ds_hoa_don:
        return set()
    ket_qua = set()
    ma_hd = {h.MaDatLich: [] for h in ds_hoa_don}
    for h in ds_hoa_don:
        ma_hd[h.MaDatLich].append(h.MaHoaDon)
    for ma_dl, nd in db.query(LichSuDatLich.MaDatLich, LichSuDatLich.NoiDung).filter(
            LichSuDatLich.MaDatLich.in_(list(ma_hd)), LichSuDatLich.NoiDung.like(TIEN_TO_DA_HOAN + "%")):
        for ma in ma_hd[ma_dl]:
            if nd.startswith(TIEN_TO_DA_HOAN + ma):
                ket_qua.add(ma)
    return ket_qua


def _loc_can_hoan_tien():
    """Hóa đơn cần hoàn: đã thu tiền, CHƯA có dòng 'ĐÃ HOÀN TIỀN: <mã hóa đơn>', và hoặc lượt đặt đã hủy, hoặc VNPay đã thu trùng
    (có dòng 'CẦN HOÀN TIỀN: VNPay thu trùng ... (<mã hóa đơn>)')."""
    da_hoan = exists().where(LichSuDatLich.MaDatLich == HoaDon.MaDatLich,
                             LichSuDatLich.NoiDung.like(literal(TIEN_TO_DA_HOAN) + HoaDon.MaHoaDon + literal("%")))
    thu_trung = exists().where(LichSuDatLich.MaDatLich == HoaDon.MaDatLich,
                               LichSuDatLich.NoiDung == literal(NOI_DUNG_THU_TRUNG + " (") + HoaDon.MaHoaDon + literal(")"))
    # thanh toán MÔ PHỎNG (hình thức 'MoPhong') không có tiền thật nên KHÔNG bao giờ cần hoàn
    return and_(HoaDon.TrangThai == DA_TT, HoaDon.PhuongThucThanhToan != "MoPhong", or_(DatLichKham.TrangThai == DA_HUY, thu_trung), ~da_hoan)


# ------------------------------------------------------------------ Thông tin cá nhân, tổng quan
@router.get("/me")
def get_my_info(staff: NhanVien = Depends(get_current_staff)):
    return {"MaNhanVien": staff.MaNhanVien, "HoTen": staff.HoTen, "ChucVu": staff.ChucVu, "SDT": staff.SDT, "AnhDaiDien": staff.AnhDaiDien}


@router.get("/overview")
def tong_quan(db: Session = Depends(get_db), tk: TaiKhoan = Depends(get_staff_or_admin)):
    """Các con số trong ngày cho quầy. lichChoDuyet: lượt 'Chờ xác nhận' có ngày khám từ hôm nay trở đi; hoaDonChuaThu: hóa đơn chưa
    thanh toán của lượt khám hôm nay (chưa hủy); soCanHoanTien/tongTienCanHoan: hóa đơn đã thu nhưng lượt đã hủy và chưa ghi hoàn."""
    hom_nay = bay_gio_vn().date()
    ngay = (db.query(DatLichKham.MaDatLich).join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
            .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong))
    cho_duyet = ngay.filter(DatLichKham.TrangThai == CHO_XAC_NHAN, LichPhongKham.NgayKham >= hom_nay).count()
    lich_hom_nay = ngay.filter(LichPhongKham.NgayKham == hom_nay, DatLichKham.TrangThai != DA_HUY).count()
    da_tiep_nhan = (db.query(PhieuTiepNhan.MaPhieuTiepNhan).join(DatLichKham, DatLichKham.MaDatLich == PhieuTiepNhan.MaDatLich)
                    .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
                    .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
                    .filter(LichPhongKham.NgayKham == hom_nay, PhieuTiepNhan.TrangThai != "Đã hủy").count())
    ho_tro = db.query(YeuCauHoTro.MaYeuCau).filter(YeuCauHoTro.TrangThai.in_(("ChoXuLy", "DangXuLy"))).count()
    chua_thu = (db.query(HoaDon.MaHoaDon).join(DatLichKham, DatLichKham.MaDatLich == HoaDon.MaDatLich)
                .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
                .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
                .filter(HoaDon.TrangThai != DA_TT, DatLichKham.TrangThai != DA_HUY, LichPhongKham.NgayKham == hom_nay).count())
    so_hoan, tien_hoan = (db.query(func.count(HoaDon.MaHoaDon), func.coalesce(func.sum(HoaDon.TongTien), 0))
                          .join(DatLichKham, DatLichKham.MaDatLich == HoaDon.MaDatLich).filter(_loc_can_hoan_tien()).one())
    return {"lichChoDuyet": cho_duyet, "lichHomNay": lich_hom_nay, "daTiepNhanHomNay": da_tiep_nhan, "yeuCauHoTroChuaXuLy": ho_tro,
            "hoaDonChuaThu": chua_thu, "soCanHoanTien": so_hoan, "tongTienCanHoan": float(tien_hoan), "ngay": hom_nay}


# ------------------------------------------------------------------ Lịch hẹn
def _truy_van_lich(db: Session):
    return (db.query(DatLichKham, BenhNhan, BacSi, LichPhongKham, CaKham, PhongKham, ChuyenKhoa, BangGiaKham.TenDichVu)
            .join(BenhNhan, BenhNhan.MaBenhNhan == DatLichKham.MaBenhNhan)
            .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
            .join(BacSi, BacSi.MaBacSi == LichLamViec.MaBacSi)
            .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
            .join(CaKham, CaKham.MaCaKham == LichPhongKham.MaCaKham)
            .join(PhongKham, PhongKham.MaPhong == LichPhongKham.MaPhong)
            .join(ChuyenKhoa, ChuyenKhoa.MaChuyenKhoa == BacSi.MaChuyenKhoa)
            .join(BangGiaKham, BangGiaKham.MaBangGia == DatLichKham.MaBangGia))


def _dong_lich(rows: list, hoa_don: dict, tiep_nhan: dict) -> list:
    ket_qua = []
    for b, bn, bs, lp, ca, ph, ck, ten_dv in rows:
        h, t = hoa_don.get(b.MaDatLich), tiep_nhan.get(b.MaDatLich)
        ket_qua.append({
            "MaDatLich": b.MaDatLich, "MaBenhNhan": bn.MaBenhNhan, "TenBenhNhan": bn.HoTen, "SDT": bn.SDT,
            "MaBacSi": bs.MaBacSi, "BacSi": bs.HoTen, "MaChuyenKhoa": ck.MaChuyenKhoa, "TenChuyenKhoa": ck.TenChuyenKhoa,
            "MaPhong": ph.MaPhong, "TenPhong": ph.TenPhong, "NgayKham": lp.NgayKham, "CaKham": ca.TenCa,
            "GioBatDauCa": _hhmm(ca.GioBatDau), "GioKetThucCa": _hhmm(ca.GioKetThuc), "KhungGio": _hhmm(b.KhungGio),
            "LyDoKham": b.LyDoKham, "TrangThai": b.TrangThai, "NgayDat": b.NgayDat, "LoaiDat": b.LoaiDat, "TenDichVu": ten_dv,
            "MaHoaDonKham": h.MaHoaDon if h else None, "TrangThaiThanhToan": h.TrangThai if h else None,
            "TongTienKham": float(h.TongTien) if h else None,
            "SoThuTu": t.SoThuTu if t else None, "TrangThaiTiepNhan": t.TrangThai if t else None})
    return ket_qua


def _hoa_don_kham_va_tiep_nhan(db: Session, ma_dat_lich: list) -> tuple:
    hoa_don, tiep_nhan = {}, {}
    if ma_dat_lich:
        for h in db.query(HoaDon).filter(HoaDon.MaDatLich.in_(ma_dat_lich), HoaDon.LoaiHoaDon == "Khám"):
            hoa_don[h.MaDatLich] = h
        for t in db.query(PhieuTiepNhan).filter(PhieuTiepNhan.MaDatLich.in_(ma_dat_lich)):
            tiep_nhan[t.MaDatLich] = t
    return hoa_don, tiep_nhan


@router.get("/bookings")
def get_all_bookings(response: Response, tuNgay: Optional[datetime.date] = None, denNgay: Optional[datetime.date] = None,
                     trangThai: Optional[str] = None, loaiDat: Optional[str] = Query(default=None, pattern="^(Online|TaiQuay)$"),
                     maBacSi: Optional[str] = Query(default=None, max_length=10), maChuyenKhoa: Optional[str] = Query(default=None, max_length=10),
                     q: Optional[str] = Query(default=None, max_length=100), trang: int = Query(default=1, ge=1),
                     soDong: int = Query(default=100, ge=1, le=200), db: Session = Depends(get_db), staff: NhanVien = Depends(get_current_staff)):
    """Lọc theo ngày khám (tuNgay/denNgay; không gửi gì thì lấy từ 7 ngày trước trở đi như cũ), trạng thái, loại đặt, bác sĩ, chuyên khoa,
    từ khóa q (mã lịch, tên, SĐT, CCCD bệnh nhân). Vẫn trả mảng; tổng số dòng ở tiêu đề X-Tong-So."""
    if trangThai is not None and trangThai not in TRANG_THAI_DAT_LICH:
        raise HTTPException(status_code=422, detail="Trạng thái không hợp lệ")
    if tuNgay and denNgay and tuNgay > denNgay:
        raise HTTPException(status_code=422, detail="Ngày bắt đầu không được sau ngày kết thúc")
    if tuNgay is None and denNgay is None:
        tuNgay = bay_gio_vn().date() - datetime.timedelta(days=7)
    query = _truy_van_lich(db)
    if tuNgay:
        query = query.filter(LichPhongKham.NgayKham >= tuNgay)
    if denNgay:
        query = query.filter(LichPhongKham.NgayKham <= denNgay)
    if trangThai:
        query = query.filter(DatLichKham.TrangThai == trangThai)
    if loaiDat:
        query = query.filter(DatLichKham.LoaiDat == loaiDat)
    if maBacSi:
        query = query.filter(BacSi.MaBacSi == maBacSi.strip())
    if maChuyenKhoa:
        query = query.filter(BacSi.MaChuyenKhoa == maChuyenKhoa.strip())
    if q and q.strip():
        m = _mau_tim(q)
        query = query.filter(or_(_co(DatLichKham.MaDatLich, m), _co(BenhNhan.HoTen, m), _co(BenhNhan.SDT, m), _co(BenhNhan.CCCD, m)))
    rows = _phan_trang(query.order_by(desc(DatLichKham.NgayDat), DatLichKham.MaDatLich), trang, soDong, response).all()
    hoa_don, tiep_nhan = _hoa_don_kham_va_tiep_nhan(db, [r[0].MaDatLich for r in rows])
    return _dong_lich(rows, hoa_don, tiep_nhan)


class UpdateStatusRequest(BaseModel):
    status: str
    LyDo: Optional[str] = Field(default=None, max_length=150)  # lý do (nhất là khi hủy), ghi vào LichSuDatLich


@router.put("/bookings/{ma_dat_lich}/status")
def update_booking_status(ma_dat_lich: str, req: UpdateStatusRequest, db: Session = Depends(get_db), staff: NhanVien = Depends(get_current_staff)):
    booking = db.query(DatLichKham).filter(DatLichKham.MaDatLich == ma_dat_lich).first()
    if not booking:
        raise HTTPException(status_code=404, detail="Không tìm thấy mã đặt lịch")
    noi_dung = "Nhân viên %s đổi trạng thái" % staff.MaNhanVien
    ly_do = " ".join((req.LyDo or "").split())
    if ly_do:
        noi_dung += ". Lý do: " + ly_do
    cu = booking.TrangThai
    doi_trang_thai(db, booking, req.status, noi_dung)
    db.commit()
    if booking.TrangThai != cu and booking.TrangThai in ("Đã xác nhận", "Đã hủy"):   # chỉ gửi khi trạng thái thật sự đổi
        gui_phieu(db, ma_dat_lich, "xac_nhan" if booking.TrangThai == "Đã xác nhận" else "huy")
    return {"message": "Đã chuyển trạng thái thành %s" % req.status, "MaDatLich": ma_dat_lich, "TrangThai": booking.TrangThai}


# ------------------------------------------------------------------ Bệnh nhân
@router.get("/patients")
def tim_benh_nhan(q: str = Query(max_length=100), db: Session = Depends(get_db), staff: NhanVien = Depends(get_current_staff)):
    """Tìm theo họ tên, SĐT, CCCD, số BHYT (chứa từ khóa); tối đa 20 dòng."""
    if len(q.strip()) < 2:
        raise HTTPException(status_code=422, detail="Từ khóa tìm kiếm cần ít nhất 2 ký tự")
    m = _mau_tim(q)
    rows = (db.query(BenhNhan).filter(or_(_co(BenhNhan.HoTen, m), _co(BenhNhan.SDT, m), _co(BenhNhan.CCCD, m), _co(BenhNhan.SoBHYT, m)))
            .order_by(BenhNhan.HoTen, BenhNhan.MaBenhNhan).limit(20).all())
    return [_dong_benh_nhan(b) for b in rows]


def _dong_benh_nhan(b: BenhNhan) -> dict:
    return {"MaBenhNhan": b.MaBenhNhan, "HoTen": b.HoTen, "NgaySinh": b.NgaySinh, "GioiTinh": b.GioiTinh, "SDT": b.SDT, "CCCD": b.CCCD,
            "SoBHYT": b.SoBHYT, "DiaChi": b.DiaChi, "TienSuDiUng": b.TienSuDiUng, "TrangThai": b.TrangThai, "CoTaiKhoan": b.MaTaiKhoan is not None}


def _lay_benh_nhan(db: Session, ma: str) -> BenhNhan:
    bn = db.query(BenhNhan).filter(BenhNhan.MaBenhNhan == ma.strip()).first()
    if not bn:
        raise HTTPException(status_code=404, detail="Không tìm thấy bệnh nhân")
    return bn


@router.get("/patients/{ma_benh_nhan}")
def chi_tiet_benh_nhan_quay(ma_benh_nhan: str, db: Session = Depends(get_db), staff: NhanVien = Depends(get_current_staff)):
    """Hồ sơ + 10 lịch hẹn gần nhất + 20 hóa đơn gần nhất + người nhà + tóm tắt bệnh án (không kèm đơn thuốc, chẩn đoán, kết luận)."""
    bn = _lay_benh_nhan(db, ma_benh_nhan)
    rows = (_truy_van_lich(db).filter(DatLichKham.MaBenhNhan == bn.MaBenhNhan)
            .order_by(desc(LichPhongKham.NgayKham), desc(DatLichKham.KhungGio)).limit(10).all())
    hoa_don_kham, tiep_nhan = _hoa_don_kham_va_tiep_nhan(db, [r[0].MaDatLich for r in rows])
    hd_rows = (db.query(HoaDon, BacSi.HoTen).join(DatLichKham, DatLichKham.MaDatLich == HoaDon.MaDatLich)
               .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec).join(BacSi, BacSi.MaBacSi == LichLamViec.MaBacSi)
               .filter(DatLichKham.MaBenhNhan == bn.MaBenhNhan).order_by(desc(HoaDon.NgayLap)).limit(20).all())
    da_hoan = _da_hoan_tien(db, [h for h, _ in hd_rows])
    so_dong = dict(db.query(ChiTietHoaDon.MaHoaDon, func.count(ChiTietHoaDon.MaCTHD))
                   .filter(ChiTietHoaDon.MaHoaDon.in_([h.MaHoaDon for h, _ in hd_rows])).group_by(ChiTietHoaDon.MaHoaDon).all()) if hd_rows else {}
    nguoi_nha = (db.query(NguoiNha, BenhNhanNguoiNha.QuanHe).join(BenhNhanNguoiNha, BenhNhanNguoiNha.MaNguoiNha == NguoiNha.MaNguoiNha)
                 .filter(BenhNhanNguoiNha.MaBenhNhan == bn.MaBenhNhan).order_by(NguoiNha.MaNguoiNha).all())
    hs = db.query(HoSoBenhAn).filter(HoSoBenhAn.MaBenhNhan == bn.MaBenhNhan).first()
    luot_kham = (db.query(PhieuKham).join(PhieuTiepNhan, PhieuTiepNhan.MaPhieuTiepNhan == PhieuKham.MaPhieuTiepNhan)
                 .join(DatLichKham, DatLichKham.MaDatLich == PhieuTiepNhan.MaDatLich).filter(DatLichKham.MaBenhNhan == bn.MaBenhNhan))
    gan_nhat = luot_kham.order_by(desc(PhieuKham.NgayKham)).first()
    return {"BenhNhan": _dong_benh_nhan(bn),
            "LichHenGanDay": _dong_lich(rows, hoa_don_kham, tiep_nhan),
            "HoaDon": [{**_dong_hoa_don(h, ten_bs, so_dong.get(h.MaHoaDon, 0)), "DaHoanTien": h.MaHoaDon in da_hoan} for h, ten_bs in hd_rows],
            "NguoiNha": [_dong_nguoi_nha(nn, qh) for nn, qh in nguoi_nha],
            "HoSoBenhAn": {"MaHoSo": hs.MaHoSo if hs else None, "NgayLap": hs.NgayLap if hs else None, "TienSuBenh": hs.TienSuBenh if hs else None,
                           "GhiChu": hs.GhiChu if hs else None, "SoLanKham": luot_kham.count(),
                           "NgayKhamGanNhat": gan_nhat.NgayKham if gan_nhat else None}}


class SuaBenhNhanReq(BaseModel):
    """Nhân viên sửa định danh/liên hệ. KHÔNG có TienSuDiUng (dữ liệu y tế do bệnh nhân/bác sĩ cập nhật): gửi lên bị 422.
    Chỉ các trường gửi lên mới đổi; CCCD/BHYT/DiaChi rỗng nghĩa là xóa."""
    model_config = {"extra": "forbid"}
    CCCD: Optional[str] = None
    SoBHYT: Optional[str] = Field(default=None, max_length=15)
    SDT: Optional[str] = None
    DiaChi: Optional[str] = Field(default=None, max_length=255)
    NgaySinh: Optional[datetime.date] = None
    GioiTinh: Optional[str] = None

    # dùng lại đúng các bộ kiểm của hồ sơ y tế bệnh nhân (CCCD, BHYT, giới tính, ngày sinh)
    _cccd = field_validator("CCCD")(classmethod(HoSoYTeReq.cccd_hop_le.__func__))
    _bhyt = field_validator("SoBHYT")(classmethod(HoSoYTeReq.bhyt_hop_le.__func__))
    _gt = field_validator("GioiTinh")(classmethod(HoSoYTeReq.gioi_tinh.__func__))
    _ns = field_validator("NgaySinh")(classmethod(HoSoYTeReq.ngay_sinh.__func__))

    @field_validator("SDT")
    @classmethod
    def sdt_hop_le(cls, v):
        v = (v or "").strip()
        if not re.fullmatch(r"[0-9]{10,11}", v):
            raise ValueError("Số điện thoại phải gồm 10 hoặc 11 chữ số")
        return v


@router.put("/patients/{ma_benh_nhan}")
def sua_benh_nhan(ma_benh_nhan: str, req: SuaBenhNhanReq, db: Session = Depends(get_db), staff: NhanVien = Depends(get_current_staff)):
    bn = _lay_benh_nhan(db, ma_benh_nhan)
    cap_nhat_ho_so(db, bn, req)
    log.info("Nhân viên %s sửa hồ sơ bệnh nhân %s, trường: %s", staff.MaNhanVien, bn.MaBenhNhan, ",".join(sorted(req.model_fields_set)))  # chỉ tên trường, không giá trị
    return {"message": "Đã cập nhật hồ sơ bệnh nhân", **_thong_tin_benh_nhan(bn), "SDT": bn.SDT}


class TaoBenhNhanReq(BaseModel):
    HoTen: str = Field(min_length=1, max_length=100)
    NgaySinh: datetime.date
    GioiTinh: str
    SDT: KieuSDT
    CCCD: Optional[KieuCCCD] = None
    SoBHYT: Optional[str] = Field(default=None, max_length=15)
    DiaChi: Optional[str] = Field(default=None, max_length=255)

    @field_validator("HoTen")
    @classmethod
    def ho_ten(cls, v):
        v = " ".join(v.split())
        if not v:
            raise ValueError("Họ tên không được để trống")
        return v

    @field_validator("GioiTinh")
    @classmethod
    def gioi_tinh(cls, v):
        if v not in GIOI_TINH:
            raise ValueError("Giới tính phải là Nam, Nữ hoặc Khác")
        return v

    @field_validator("NgaySinh")
    @classmethod
    def ngay_sinh(cls, v):
        if v > bay_gio_vn().date() or v < datetime.date(1900, 1, 1):
            raise ValueError("Ngày sinh không được ở tương lai hoặc trước năm 1900")
        return v

    @field_validator("CCCD", mode="before")
    @classmethod
    def cccd_rong(cls, v):
        return None if v is not None and str(v).strip() == "" else v

    @field_validator("SoBHYT")
    @classmethod
    def bhyt_hop_le(cls, v):
        v = (v or "").strip()
        if v and not (v.isascii() and v.isalnum()):
            raise ValueError("Số BHYT chỉ gồm chữ và số, tối đa 15 ký tự")
        return v or None


@router.post("/patients")
def tao_benh_nhan(req: TaoBenhNhanReq, db: Session = Depends(get_db), staff: NhanVien = Depends(get_current_staff)):
    """Tạo nhanh hồ sơ bệnh nhân tại quầy, KHÔNG có tài khoản đăng nhập; tạo luôn hồ sơ bệnh án rỗng."""
    if req.CCCD and db.query(BenhNhan.MaBenhNhan).filter(BenhNhan.CCCD == req.CCCD).first():
        raise HTTPException(status_code=409, detail="Số CCCD này đã được đăng ký cho một hồ sơ khác")
    if req.SoBHYT and db.query(BenhNhan.MaBenhNhan).filter(BenhNhan.SoBHYT == req.SoBHYT).first():
        raise HTTPException(status_code=409, detail="Số BHYT này đã được đăng ký cho một hồ sơ khác")
    trung = (db.query(BenhNhan.MaBenhNhan).filter(func.lower(BenhNhan.HoTen) == req.HoTen.lower(), BenhNhan.NgaySinh == req.NgaySinh,
                                                  BenhNhan.SDT == req.SDT).first())
    if trung:
        raise HTTPException(status_code=409, detail="Đã có hồ sơ cùng họ tên, ngày sinh và số điện thoại (mã %s), hãy dùng hồ sơ đó" % trung[0])
    bn = BenhNhan(MaBenhNhan=tao_ma("BN"), MaTaiKhoan=None, HoTen=req.HoTen, NgaySinh=req.NgaySinh, GioiTinh=req.GioiTinh, SDT=req.SDT,
                  CCCD=req.CCCD, SoBHYT=req.SoBHYT, DiaChi=(req.DiaChi or "").strip() or None, TrangThai=True)
    db.add(bn)
    db.flush()
    hs = HoSoBenhAn(MaHoSo=tao_ma("HS"), MaBenhNhan=bn.MaBenhNhan, NgayLap=bay_gio_vn().date())
    db.add(hs)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="CCCD hoặc số BHYT này vừa được đăng ký cho một hồ sơ khác")
    return {"message": "Đã tạo hồ sơ bệnh nhân", "MaHoSo": hs.MaHoSo, **_dong_benh_nhan(bn)}


# ------------------------------------------------------------------ Đặt lịch tại quầy
@router.get("/doctors")
def ds_bac_si(db: Session = Depends(get_db), tk: TaiKhoan = Depends(get_staff_or_admin)):
    return get_doctors(db)


@router.get("/services")
def ds_dich_vu(db: Session = Depends(get_db), tk: TaiKhoan = Depends(get_staff_or_admin)):
    return get_services(db)


@router.get("/doctors/{ma_bac_si}/schedule")
def lich_bac_si(ma_bac_si: str, db: Session = Depends(get_db), tk: TaiKhoan = Depends(get_staff_or_admin)):
    return get_doctor_schedule(ma_bac_si, db)


class DatLichQuayReq(BaseModel):
    """Chọn lịch bằng MaLichLamViec, hoặc bằng cặp NgayKham + MaCaKham + MaBacSi. Giá luôn lấy từ bảng giá (không nhận số tiền từ client)."""
    MaBenhNhan: str = Field(min_length=1, max_length=10)
    MaLichLamViec: Optional[str] = Field(default=None, max_length=10)
    NgayKham: Optional[datetime.date] = None
    MaCaKham: Optional[str] = Field(default=None, max_length=10)
    MaBacSi: Optional[str] = Field(default=None, max_length=10)
    MaBangGia: Optional[str] = Field(default=None, max_length=10)
    KhungGio: str = Field(max_length=5)  # "09:00"
    LyDoKham: str = Field(default="", max_length=255)

    @model_validator(mode="after")
    def chon_lich(self):
        cap = (self.NgayKham, self.MaCaKham, self.MaBacSi)
        if self.MaLichLamViec:
            if any(cap):
                raise ValueError("Chỉ gửi MaLichLamViec hoặc cặp NgayKham + MaCaKham + MaBacSi, không gửi cả hai")
        elif not all(cap):
            raise ValueError("Cần MaLichLamViec hoặc đủ NgayKham, MaCaKham và MaBacSi")
        return self


@router.post("/bookings")
def dat_lich_tai_quay(req: DatLichQuayReq, db: Session = Depends(get_db), staff: NhanVien = Depends(get_current_staff)):
    bn = _lay_benh_nhan(db, req.MaBenhNhan)
    if not bn.TrangThai:
        raise HTTPException(status_code=409, detail="Hồ sơ bệnh nhân đã bị khóa, không đặt lịch được")
    ma_llv = req.MaLichLamViec.strip() if req.MaLichLamViec else (
        db.query(LichLamViec.MaLichLamViec).join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
        .filter(LichLamViec.MaBacSi == req.MaBacSi.strip(), LichPhongKham.NgayKham == req.NgayKham,
                LichPhongKham.MaCaKham == req.MaCaKham.strip(), LichLamViec.TrangThai == "HoatDong").scalar())
    if not ma_llv:
        raise HTTPException(status_code=404, detail="Bác sĩ không có lịch làm việc vào ngày và ca này")
    dat_lich, hd = _tao_lich_va_hoa_don(db, bn.MaBenhNhan, ma_llv, req.KhungGio, req.LyDoKham, req.MaBangGia.strip() if req.MaBangGia else None,
                                        loai_dat="TaiQuay", trang_thai=DA_XAC_NHAN,
                                        noi_dung_ls="Nhân viên %s đặt lịch tại quầy" % staff.MaNhanVien)
    db.commit()
    db.refresh(hd)
    return {"message": "Đặt lịch tại quầy thành công", "MaDatLich": dat_lich.MaDatLich, "MaBenhNhan": bn.MaBenhNhan, "LoaiDat": "TaiQuay",
            "TrangThai": dat_lich.TrangThai, "KhungGio": req.KhungGio.strip(), "MaHoaDon": hd.MaHoaDon, "TongTien": float(hd.TongTien)}


# ------------------------------------------------------------------ Tiếp nhận, hàng đợi
@router.get("/reception/today")
def can_tiep_nhan_hom_nay(db: Session = Depends(get_db), staff: NhanVien = Depends(get_current_staff)):
    """Lượt đặt có ngày khám hôm nay, đang 'Đã xác nhận'. DuDieuKienTiepNhan=false thì LyDoChan nói thiếu gì (giao diện khóa nút)."""
    hom_nay = bay_gio_vn().date()
    rows = (_truy_van_lich(db).filter(LichPhongKham.NgayKham == hom_nay, DatLichKham.TrangThai == DA_XAC_NHAN)
            .order_by(DatLichKham.KhungGio, DatLichKham.MaDatLich).all())
    hoa_don, tiep_nhan = _hoa_don_kham_va_tiep_nhan(db, [r[0].MaDatLich for r in rows])
    ket_qua = _dong_lich(rows, hoa_don, tiep_nhan)
    for d in ket_qua:
        da_tra = d["TrangThaiThanhToan"] == DA_TT
        ly_do = "Lịch đặt online phải thanh toán phí khám trước khi tiếp nhận" if d["LoaiDat"] == "Online" and not da_tra else None
        d.update({"DungNgay": True, "DaThanhToanPhiKham": da_tra, "DuDieuKienTiepNhan": ly_do is None, "LyDoChan": ly_do})
    return ket_qua


class ReceptionRequest(BaseModel):
    MaDatLich: str


@router.post("/reception")
def create_reception(req: ReceptionRequest, staff: NhanVien = Depends(get_current_staff), db: Session = Depends(get_db)):
    booking = db.query(DatLichKham).filter(DatLichKham.MaDatLich == req.MaDatLich).first()
    if not booking:
        raise HTTPException(status_code=404, detail="Không tìm thấy lịch")
    ma_lp = ma_lich_phong_cua(db, booking)
    khoa_lich_phong(db, ma_lp)  # cùng khóa với trigger: số thứ tự không trùng khi nhiều nhân viên tiếp nhận cùng lúc
    db.refresh(booking)
    if booking.TrangThai != "Đã xác nhận":
        raise HTTPException(status_code=400, detail="Chỉ có thể tiếp nhận lịch đã xác nhận")
    bay_gio = bay_gio_vn()
    ngay_kham = db.query(LichPhongKham.NgayKham).filter(LichPhongKham.MaLichPhong == ma_lp).scalar()
    if ngay_kham != bay_gio.date():
        raise HTTPException(status_code=409, detail="Chỉ tiếp nhận trong đúng ngày khám (%s)" % ngay_kham.strftime("%d/%m/%Y"))
    if booking.LoaiDat == "Online" and not db.query(HoaDon.MaHoaDon).filter(
            HoaDon.MaDatLich == booking.MaDatLich, HoaDon.LoaiHoaDon == "Khám", HoaDon.TrangThai == "Đã thanh toán").first():
        raise HTTPException(status_code=409, detail="Lịch đặt online phải thanh toán phí khám trước khi tiếp nhận")
    so_thu_tu = (db.query(func.coalesce(func.max(PhieuTiepNhan.SoThuTu), 0))
                 .join(DatLichKham, DatLichKham.MaDatLich == PhieuTiepNhan.MaDatLich)
                 .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
                 .filter(LichLamViec.MaLichPhong == ma_lp).scalar()) + 1
    ptn = PhieuTiepNhan(MaPhieuTiepNhan=tao_ma("TN"), MaDatLich=booking.MaDatLich, MaNhanVien=staff.MaNhanVien, NgayTiepNhan=bay_gio,
                        SoThuTu=so_thu_tu, TrangThai="Chờ khám")
    db.add(ptn)
    db.commit()  # trigger CSDL chuyển lượt đặt sang 'Đã tiếp nhận' (RB-42)
    return {"message": "Tiếp nhận thành công", "SoThuTu": so_thu_tu, "MaPhieuTiepNhan": ptn.MaPhieuTiepNhan, "MaDatLich": booking.MaDatLich,
            "TrangThai": ptn.TrangThai}


@router.get("/queue")
def hang_doi_hom_nay(db: Session = Depends(get_db), staff: NhanVien = Depends(get_current_staff)):
    """Hàng đợi hôm nay gom theo lịch phòng (phòng + ca), mỗi nhóm sắp theo số thứ tự."""
    hom_nay = bay_gio_vn().date()
    rows = (db.query(PhieuTiepNhan, DatLichKham, BenhNhan, BacSi, LichPhongKham, CaKham, PhongKham)
            .join(DatLichKham, DatLichKham.MaDatLich == PhieuTiepNhan.MaDatLich)
            .join(BenhNhan, BenhNhan.MaBenhNhan == DatLichKham.MaBenhNhan)
            .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
            .join(BacSi, BacSi.MaBacSi == LichLamViec.MaBacSi)
            .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
            .join(CaKham, CaKham.MaCaKham == LichPhongKham.MaCaKham)
            .join(PhongKham, PhongKham.MaPhong == LichPhongKham.MaPhong)
            .filter(LichPhongKham.NgayKham == hom_nay)
            .order_by(PhongKham.TenPhong, CaKham.GioBatDau, PhieuTiepNhan.SoThuTu).all())
    nhom = {}
    for ptn, dl, bn, bs, lp, ca, ph in rows:
        g = nhom.get(lp.MaLichPhong)
        if g is None:
            g = nhom[lp.MaLichPhong] = {"MaLichPhong": lp.MaLichPhong, "MaPhong": ph.MaPhong, "TenPhong": ph.TenPhong, "MaCaKham": ca.MaCaKham,
                                        "TenCa": ca.TenCa, "GioBatDau": _hhmm(ca.GioBatDau), "GioKetThuc": _hhmm(ca.GioKetThuc),
                                        "MaBacSi": bs.MaBacSi, "BacSi": bs.HoTen, "SoLuot": 0, "SoDangCho": 0, "DanhSach": []}
        g["SoLuot"] += 1
        g["SoDangCho"] += ptn.TrangThai == "Chờ khám"
        g["DanhSach"].append({"MaPhieuTiepNhan": ptn.MaPhieuTiepNhan, "MaDatLich": dl.MaDatLich, "SoThuTu": ptn.SoThuTu, "TrangThai": ptn.TrangThai,
                              "MaBenhNhan": bn.MaBenhNhan, "TenBenhNhan": bn.HoTen, "SDT": bn.SDT, "KhungGio": _hhmm(dl.KhungGio),
                              "LoaiDat": dl.LoaiDat, "NgayTiepNhan": ptn.NgayTiepNhan})
    return list(nhom.values())


# ------------------------------------------------------------------ Thu ngân
def _truy_van_hoa_don(db: Session):
    return (db.query(HoaDon, DatLichKham, BenhNhan, BacSi.HoTen)
            .join(DatLichKham, DatLichKham.MaDatLich == HoaDon.MaDatLich)
            .join(BenhNhan, BenhNhan.MaBenhNhan == DatLichKham.MaBenhNhan)
            .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
            .join(BacSi, BacSi.MaBacSi == LichLamViec.MaBacSi))


@router.get("/invoices")
def ds_hoa_don(response: Response, trangThai: Optional[str] = Query(default=None, pattern="^(Chưa thanh toán|Đã thanh toán)$"),
               loai: Optional[str] = Query(default=None, pattern="^(Khám|Thuốc)$"), q: Optional[str] = Query(default=None, max_length=100),
               trang: int = Query(default=1, ge=1), soDong: int = Query(default=100, ge=1, le=200), db: Session = Depends(get_db),
               tk: TaiKhoan = Depends(get_staff_or_admin)):
    """Lọc theo trạng thái, loại (Khám/Thuốc), từ khóa q (mã hóa đơn, mã lịch, tên, SĐT); tổng số dòng ở tiêu đề X-Tong-So."""
    query = _truy_van_hoa_don(db)
    if trangThai:
        query = query.filter(HoaDon.TrangThai == trangThai)
    if loai:
        query = query.filter(HoaDon.LoaiHoaDon == loai)
    if q and q.strip():
        m = _mau_tim(q)
        query = query.filter(or_(_co(HoaDon.MaHoaDon, m), _co(DatLichKham.MaDatLich, m), _co(BenhNhan.HoTen, m), _co(BenhNhan.SDT, m)))
    rows = _phan_trang(query.order_by(desc(HoaDon.NgayLap), HoaDon.MaHoaDon), trang, soDong, response).all()
    dem = {}
    if rows:
        dem = dict(db.query(ChiTietHoaDon.MaHoaDon, func.count(ChiTietHoaDon.MaCTHD))
                   .filter(ChiTietHoaDon.MaHoaDon.in_([r[0].MaHoaDon for r in rows])).group_by(ChiTietHoaDon.MaHoaDon).all())
    da_hoan = _da_hoan_tien(db, [r[0] for r in rows])
    return [{**_dong_hoa_don(h, ten_bs, dem.get(h.MaHoaDon, 0)), "MaBenhNhan": bn.MaBenhNhan, "TenBenhNhan": bn.HoTen, "SDT": bn.SDT,
             "TrangThaiLich": dl.TrangThai, "DaHoanTien": h.MaHoaDon in da_hoan} for h, dl, bn, ten_bs in rows]


@router.get("/invoices/{ma_hoa_don}")
def chi_tiet_hoa_don_quay(ma_hoa_don: str, db: Session = Depends(get_db), tk: TaiKhoan = Depends(get_staff_or_admin)):
    row = _truy_van_hoa_don(db).filter(HoaDon.MaHoaDon == ma_hoa_don.strip()).first()
    if not row:
        raise HTTPException(status_code=404, detail="Không tìm thấy hóa đơn")
    h, dl, bn, _ = row
    lich = (db.query(LichPhongKham.NgayKham, PhongKham.TenPhong, ChuyenKhoa.TenChuyenKhoa).select_from(DatLichKham)
            .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec).join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
            .join(PhongKham, PhongKham.MaPhong == LichPhongKham.MaPhong).join(ChuyenKhoa, ChuyenKhoa.MaChuyenKhoa == PhongKham.MaChuyenKhoa)
            .filter(DatLichKham.MaDatLich == dl.MaDatLich).first())
    return {**chi_tiet_hoa_don(db, h), "MaBenhNhan": bn.MaBenhNhan, "TenBenhNhan": bn.HoTen, "SDT": bn.SDT, "TrangThaiLich": dl.TrangThai,
            "NgaySinh": bn.NgaySinh, "GioiTinh": bn.GioiTinh, "KhungGio": _hhmm(dl.KhungGio), "NgayKham": lich[0] if lich else None,
            "TenPhong": lich[1] if lich else None, "ChuyenKhoa": lich[2] if lich else None, "LyDoKham": dl.LyDoKham,
            "MaNhanVienThu": h.MaNhanVienThu, "TenNhanVienThu": db.query(NhanVien.HoTen).filter(NhanVien.MaNhanVien == h.MaNhanVienThu).scalar() if h.MaNhanVienThu else None,
            "DaHoanTien": h.MaHoaDon in _da_hoan_tien(db, [h])}


@router.put("/invoices/{ma_hoa_don}/cash")
def thu_tien_mat(ma_hoa_don: str, db: Session = Depends(get_db), staff: NhanVien = Depends(get_current_staff)):
    """Ghi nhận bệnh nhân đã trả tiền mặt tại quầy. Khóa dòng hóa đơn: bấm hai lần không ghi hai lần."""
    # Thứ tự khóa thống nhất: DatLichKham rồi HoaDon (cùng thứ tự với hủy lịch và thanh toán VNPay) để không bế tắc.
    ma_dl = db.query(HoaDon.MaDatLich).filter(HoaDon.MaHoaDon == ma_hoa_don).scalar()
    dl = db.query(DatLichKham).filter(DatLichKham.MaDatLich == ma_dl).with_for_update().first() if ma_dl else None
    hd = db.query(HoaDon).filter(HoaDon.MaHoaDon == ma_hoa_don).with_for_update().first()
    if not hd or dl is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy hóa đơn")
    if hd.TrangThai == "Đã thanh toán":
        raise HTTPException(status_code=409, detail="Hóa đơn đã được thanh toán")
    if dl.TrangThai == "Đã hủy":
        raise HTTPException(status_code=409, detail="Lịch hẹn đã hủy, không thu tiền")
    hd.TrangThai = "Đã thanh toán"
    hd.PhuongThucThanhToan = "TienMat"
    hd.MaNhanVienThu = staff.MaNhanVien   # ghi nhận người thu để in biên lai và đối chiếu
    hd.NgayThanhToan = max(bay_gio_vn(), hd.NgayLap)
    db.commit()
    if hd.LoaiHoaDon == "Khám":
        gui_phieu(db, hd.MaDatLich, "da_thanh_toan")
    return {"message": "Đã ghi nhận thanh toán tiền mặt", "MaHoaDon": hd.MaHoaDon, "TongTien": float(hd.TongTien)}


@router.get("/refunds-needed")
def refunds_needed(db: Session = Depends(get_db), tk: TaiKhoan = Depends(get_staff_or_admin)):
    """Hóa đơn đã thu tiền nhưng lượt đặt đã hủy, và CHƯA được ghi nhận hoàn tiền (PUT /invoices/{ma}/refunded)."""
    rows = (db.query(HoaDon, DatLichKham, BenhNhan)
            .join(DatLichKham, DatLichKham.MaDatLich == HoaDon.MaDatLich)
            .join(BenhNhan, BenhNhan.MaBenhNhan == DatLichKham.MaBenhNhan)
            .filter(_loc_can_hoan_tien())
            .order_by(HoaDon.NgayThanhToan, HoaDon.MaHoaDon).all())
    return [{"MaHoaDon": h.MaHoaDon, "MaDatLich": h.MaDatLich, "LoaiHoaDon": h.LoaiHoaDon, "TongTien": float(h.TongTien or 0),
             "PhuongThucThanhToan": h.PhuongThucThanhToan, "NgayThanhToan": h.NgayThanhToan, "MaBenhNhan": bn.MaBenhNhan,
             "TenBenhNhan": bn.HoTen, "SDT": bn.SDT} for h, dl, bn in rows]


class HoanTienReq(BaseModel):
    GhiChu: Optional[str] = Field(default=None, max_length=120)


@router.put("/invoices/{ma_hoa_don}/refunded")
def da_hoan_tien(ma_hoa_don: str, req: Optional[HoanTienReq] = None, db: Session = Depends(get_db), staff: NhanVien = Depends(get_current_staff)):
    """Ghi nhận ĐÃ hoàn tiền cho bệnh nhân (việc chuyển tiền làm ngoài hệ thống). Chỉ cho hóa đơn Đã thanh toán của lượt Đã hủy hoặc bị VNPay thu trùng; gọi lần hai 409."""
    ma_dl = db.query(HoaDon.MaDatLich).filter(HoaDon.MaHoaDon == ma_hoa_don).scalar()
    dl = db.query(DatLichKham).filter(DatLichKham.MaDatLich == ma_dl).with_for_update().first() if ma_dl else None  # khóa DatLichKham trước HoaDon
    hd = db.query(HoaDon).filter(HoaDon.MaHoaDon == ma_hoa_don).with_for_update().first()
    if not hd or dl is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy hóa đơn")
    if hd.TrangThai != DA_TT:
        raise HTTPException(status_code=409, detail="Hóa đơn chưa thanh toán, không có tiền để hoàn")
    if hd.PhuongThucThanhToan == "MoPhong":
        raise HTTPException(status_code=409, detail="Hóa đơn này thanh toán mô phỏng, không có tiền thật để hoàn")
    thu_trung = db.query(LichSuDatLich.MaLichSu).filter(LichSuDatLich.MaDatLich == dl.MaDatLich,
                                                       LichSuDatLich.NoiDung == "%s (%s)" % (NOI_DUNG_THU_TRUNG, hd.MaHoaDon)).first() is not None
    if dl.TrangThai != DA_HUY and not thu_trung:
        raise HTTPException(status_code=409, detail="Chỉ ghi hoàn tiền cho lịch hẹn đã hủy hoặc hóa đơn bị VNPay thu trùng")
    if _da_hoan_tien(db, [hd]):
        raise HTTPException(status_code=409, detail="Hóa đơn này đã được ghi nhận hoàn tiền trước đó")
    noi_dung = "%s%s (nhân viên %s, %d đồng)" % (TIEN_TO_DA_HOAN, hd.MaHoaDon, staff.MaNhanVien, int(hd.TongTien or 0))
    ghi_chu = " ".join(((req.GhiChu if req else None) or "").split())
    if ghi_chu:
        noi_dung += ". " + ghi_chu
    db.add(LichSuDatLich(MaLichSu=tao_ma("LS"), MaDatLich=dl.MaDatLich, ThoiGianThayDoi=bay_gio_vn(), NoiDung=noi_dung[:255], TrangThai=dl.TrangThai))
    db.commit()
    return {"message": "Đã ghi nhận hoàn tiền", "MaHoaDon": hd.MaHoaDon, "MaDatLich": dl.MaDatLich, "TongTien": float(hd.TongTien or 0)}


# ------------------------------------------------------------------ Thuốc (chỉ đọc)
@router.get("/medicines")
def ds_thuoc(response: Response, q: Optional[str] = Query(default=None, max_length=100), trang: int = Query(default=1, ge=1),
             soDong: int = Query(default=100, ge=1, le=200), db: Session = Depends(get_db), tk: TaiKhoan = Depends(get_staff_or_admin)):
    query = db.query(Thuoc)
    if q and q.strip():
        m = _mau_tim(q)
        query = query.filter(or_(_co(Thuoc.TenThuoc, m), _co(Thuoc.MaThuoc, m)))
    rows = _phan_trang(query.order_by(Thuoc.TenThuoc, Thuoc.MaThuoc), trang, soDong, response).all()
    return [{"MaThuoc": t.MaThuoc, "TenThuoc": t.TenThuoc, "DonViTinh": t.DonViTinh, "GiaThuoc": float(t.GiaThuoc), "CachDung": t.CachDung,
             "TrangThai": t.TrangThai} for t in rows]


# ------------------------------------------------------------------ Yêu cầu hỗ trợ
@router.get("/support-requests/unread-count")
def so_yeu_cau_chua_doc(db: Session = Depends(get_db), staff: NhanVien = Depends(get_current_staff)):
    """Số hội thoại chưa đóng có tin mới của bệnh nhân mà chưa ai mở (hiện trên thanh điều hướng)."""
    ds = db.query(YeuCauHoTro).filter(YeuCauHoTro.TrangThai != "DaDong").all()
    return {"SoYeuCau": sum(1 for v in ho_tro.nhan_vien_chua_doc(db, ds).values() if v)}


@router.get("/support-requests")
def get_support_requests(response: Response, trangThai: Optional[str] = None, trang: int = Query(default=1, ge=1),
                         soDong: int = Query(default=200, ge=1, le=200), db: Session = Depends(get_db), staff: NhanVien = Depends(get_current_staff)):
    """Lọc theo trạng thái (ChoXuLy|DangXuLy|DaPhanHoi|DaDong). Mỗi yêu cầu kèm toàn bộ phản hồi, SĐT và lịch khám gần nhất của bệnh nhân."""
    return danh_sach_ho_tro(db, response, trangThai, trang, soDong)


def danh_sach_ho_tro(db: Session, response: Response, trangThai: Optional[str], trang: int, soDong: int, ma_yeu_cau: Optional[str] = None):
    """Dùng chung cho nhân viên và quản trị (quản trị chỉ đọc). ma_yeu_cau: chỉ lấy một yêu cầu."""
    if trangThai is not None and trangThai not in TRANG_THAI_HO_TRO:
        raise HTTPException(status_code=422, detail="Trạng thái không hợp lệ")
    query = db.query(YeuCauHoTro, BenhNhan).join(BenhNhan, BenhNhan.MaBenhNhan == YeuCauHoTro.MaBenhNhan)
    if trangThai:
        query = query.filter(YeuCauHoTro.TrangThai == trangThai)
    if ma_yeu_cau:
        query = query.filter(YeuCauHoTro.MaYeuCau == ma_yeu_cau)
    rows = _phan_trang(query.order_by(desc(YeuCauHoTro.NgayGui), YeuCauHoTro.MaYeuCau), trang, soDong, response).all()
    phan_hoi, lich_gan_nhat = {}, {}
    ds_yc = [r for r, _ in rows]
    tin_theo = ho_tro.tin_nhan(db, ds_yc) if rows else {}
    chua_doc = ho_tro.nhan_vien_chua_doc(db, ds_yc) if rows else {}
    if rows:
        for ma_yc, ds_tin in tin_theo.items():
            phan_hoi[ma_yc] = [{"MaPhanHoi": t["Ma"], "NoiDung": t["NoiDung"], "NgayPhanHoi": t["Ngay"], "TenNhanVien": t["Ten"], "NguoiGui": t["NguoiGui"]} for t in ds_tin[1:]]
        for dl, ngay in (db.query(DatLichKham, LichPhongKham.NgayKham)
                         .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
                         .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
                         .filter(DatLichKham.MaBenhNhan.in_({bn.MaBenhNhan for _, bn in rows}), DatLichKham.TrangThai != DA_HUY)
                         .order_by(desc(LichPhongKham.NgayKham), desc(DatLichKham.KhungGio))):
            lich_gan_nhat.setdefault(dl.MaBenhNhan, {"MaDatLich": dl.MaDatLich, "NgayKham": ngay, "KhungGio": _hhmm(dl.KhungGio), "TrangThai": dl.TrangThai})
    def phan_hoi_nv_cuoi(ma):   # phản hồi gần nhất của NHÂN VIÊN (giữ nguyên ý nghĩa trường PhanHoi cũ)
        ds = [t for t in phan_hoi.get(ma, []) if t["NguoiGui"] == "NhanVien"]
        return ds[-1]["NoiDung"] if ds else None
    return [{"MaYeuCau": r.MaYeuCau, "MaBenhNhan": bn.MaBenhNhan, "TenBenhNhan": bn.HoTen, "SDT": bn.SDT, "NoiDung": r.NoiDung, "NgayGui": r.NgayGui,
             "TrangThai": r.TrangThai, "PhanHoi": phan_hoi_nv_cuoi(r.MaYeuCau),
             "PhanHoiTatCa": phan_hoi.get(r.MaYeuCau, []), "SoTin": len(tin_theo.get(r.MaYeuCau, [])), "ChuaDoc": chua_doc.get(r.MaYeuCau, False),
             "LichKhamGanNhat": lich_gan_nhat.get(bn.MaBenhNhan)} for r, bn in rows]


class ReplySupportReq(BaseModel):
    NoiDung: str = Field(min_length=1, max_length=500)
    DaThayDen: Optional[datetime.datetime] = None   # tin cuối nhân viên đã thấy khi bấm gửi (tin bệnh nhân đến sau đó vẫn là chưa đọc, chưa xử lý)


class DaDocReq(BaseModel):
    DaThayDen: Optional[datetime.datetime] = None


@router.post("/support-requests/{ma_yeu_cau}/reply")
def reply_support_request(ma_yeu_cau: str, req: ReplySupportReq, db: Session = Depends(get_db), staff: NhanVien = Depends(get_current_staff)):
    yc = db.query(YeuCauHoTro).filter(YeuCauHoTro.MaYeuCau == ma_yeu_cau).with_for_update().first()
    if not yc:
        raise HTTPException(status_code=404, detail="Không tìm thấy yêu cầu")
    if yc.TrangThai == "DaDong":
        raise HTTPException(status_code=409, detail="Yêu cầu đã đóng, không phản hồi thêm được")
    moc = ho_tro.moc_da_thay(db, yc, req.DaThayDen)
    co_tin_moi = req.DaThayDen is not None and ho_tro.hoat_dong_benh_nhan_moi_nhat(db, [yc])[yc.MaYeuCau] > moc   # bệnh nhân vừa nhắn thêm mà nhân viên chưa thấy
    ngay = ho_tro.thoi_diem_tin_tiep(db, yc)
    db.add(PhanHoiHoTro(MaPhanHoi=tao_ma("PH"), MaYeuCau=ma_yeu_cau, MaNhanVien=staff.MaNhanVien, NguoiGui="NhanVien", NoiDung=req.NoiDung.strip(), NgayPhanHoi=ngay))
    if not co_tin_moi:
        yc.TrangThai = "DaPhanHoi"
    if yc.NhanVienXemLuc is None or (ngay if not co_tin_moi else moc) > yc.NhanVienXemLuc:
        yc.NhanVienXemLuc = ngay if not co_tin_moi else moc
    db.commit()
    return {"message": "Đã phản hồi thành công", "CoTinMoi": co_tin_moi, "TrangThai": yc.TrangThai}


@router.put("/support-requests/{ma_yeu_cau}/read")
def danh_dau_da_doc(ma_yeu_cau: str, req: Optional[DaDocReq] = None, db: Session = Depends(get_db), staff: NhanVien = Depends(get_current_staff)):
    """Nhân viên mở hội thoại: ghi nhận đã đọc (để đếm tin chưa đọc)."""
    yc = db.query(YeuCauHoTro).filter(YeuCauHoTro.MaYeuCau == ma_yeu_cau).first()
    if not yc:
        raise HTTPException(status_code=404, detail="Không tìm thấy yêu cầu")
    moc = ho_tro.moc_da_thay(db, yc, req.DaThayDen if req else None)
    if yc.NhanVienXemLuc is None or moc > yc.NhanVienXemLuc:
        yc.NhanVienXemLuc = moc
    db.commit()
    return {"message": "Đã đánh dấu đã đọc"}


@router.put("/support-requests/{ma_yeu_cau}/close")
def close_support_request(ma_yeu_cau: str, db: Session = Depends(get_db), staff: NhanVien = Depends(get_current_staff)):
    yc = db.query(YeuCauHoTro).filter(YeuCauHoTro.MaYeuCau == ma_yeu_cau).with_for_update().first()
    if not yc:
        raise HTTPException(status_code=404, detail="Không tìm thấy yêu cầu")
    if yc.TrangThai == "DaDong":
        raise HTTPException(status_code=409, detail="Yêu cầu đã được đóng trước đó")
    if yc.TrangThai == "ChoXuLy":
        raise HTTPException(status_code=409, detail="Yêu cầu chưa được xử lý, hãy phản hồi trước khi đóng")
    yc.TrangThai = "DaDong"
    db.commit()
    return {"message": "Đã đóng yêu cầu hỗ trợ", "MaYeuCau": yc.MaYeuCau, "TrangThai": yc.TrangThai}
