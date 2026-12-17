"""Báo cáo cho quản trị: doanh thu, lượt khám, danh sách hóa đơn, hóa đơn cần hoàn tiền; xuất CSV.
CHỈ ĐỌC (không ghi CSDL). Gắn dưới /admin/reports, đã bắt buộc vai trò ADMIN ở app/api/v1/__init__.py.

QUY ƯỚC SỐ TIỀN (ghi rõ để báo cáo không bị hiểu sai):
- DoanhThuGop = tổng TongTien các hóa đơn 'Đã thanh toán' có NgayThanhToan trong khoảng ngày (giờ Việt Nam). CHƯA trừ tiền đã hoàn:
  hoàn tiền chỉ được GHI NHẬN trong hệ thống, việc chuyển tiền thật làm ngoài. Tiền còn phải hoàn nằm riêng ở TienCanHoan.
- Lượt khám tính theo NGÀY KHÁM của lịch phòng, không theo ngày đặt."""
import csv
import datetime
import math
import io
from typing import List, Optional, Union

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.api.v1.staff_portal import _co, _da_hoan_tien, _loc_can_hoan_tien, _mau_tim, _phan_trang
from app.core import xuat_excel
from app.core.database import get_db
from app.core.tien_ich import bay_gio_vn
from app.models.models import (BacSi, BangGiaKham, BenhNhan, ChiTietChiDinhCLS, ChuyenKhoa, DatLichKham, HoaDon, LichLamViec, LichPhongKham, PhieuChiDinhCLS)

router = APIRouter()

DA_TT = "Đã thanh toán"
DA_HUY = "Đã hủy"
HOAN_THANH = "Hoàn thành"
TOI_DA_NGAY = 366
TOI_DA_DONG_CSV = 20000


def _khoang_ngay(tu: Optional[datetime.date], den: Optional[datetime.date]):
    """Mặc định: từ ngày 1 tháng này đến hôm nay. Tối đa 366 ngày để báo cáo không quá nặng."""
    hom_nay = bay_gio_vn().date()
    den = den or hom_nay
    tu = tu or den.replace(day=1)
    if den < tu:
        raise HTTPException(status_code=422, detail="Ngày kết thúc phải sau hoặc bằng ngày bắt đầu")
    if (den - tu).days > TOI_DA_NGAY:
        raise HTTPException(status_code=422, detail="Khoảng ngày tối đa %d ngày" % TOI_DA_NGAY)
    return tu, den


def _het_ngay(d: datetime.date) -> datetime.datetime:
    return datetime.datetime.combine(d + datetime.timedelta(days=1), datetime.time.min)


def _tien(v) -> float:
    return float(v or 0)


def _an_toan_csv(v):
    """Chống CSV injection: ô bắt đầu bằng = + - @ (hoặc tab, xuống dòng) sẽ bị Excel hiểu là công thức, nên thêm dấu nháy đơn phía trước."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r", "\n"):
        return "'" + v
    return v


def _tra_csv(ten_tep: str, tieu_de: list, dong: list) -> Response:
    if len(dong) > TOI_DA_DONG_CSV:
        raise HTTPException(status_code=422, detail="Quá %d dòng, hãy thu hẹp khoảng ngày" % TOI_DA_DONG_CSV)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(tieu_de)
    for r in dong:
        w.writerow([_an_toan_csv(x) for x in r])
    noi_dung = "﻿" + buf.getvalue()  # BOM để Excel mở đúng tiếng Việt
    return Response(content=noi_dung.encode("utf-8"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="%s"' % ten_tep, "Cache-Control": "no-store"})


MIME_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _tra_xlsx(ten_tep: str, sheets: list) -> Response:
    if sum(len(x["dong"]) for x in sheets) > TOI_DA_DONG_CSV:
        raise HTTPException(status_code=422, detail="Quá %d dòng, hãy thu hẹp khoảng ngày" % TOI_DA_DONG_CSV)
    return Response(content=xuat_excel.dung_xlsx(sheets), media_type=MIME_XLSX,
                    headers={"Content-Disposition": 'attachment; filename="%s"' % ten_tep, "Cache-Control": "no-store"})


def _tra_bang(dinh_dang: str, ten_goc: str, tieu_de: list, dong: list, ten_trang: str) -> Response:
    """csv hoặc xlsx cùng một bảng dữ liệu."""
    if dinh_dang == "xlsx":
        return _tra_xlsx(ten_goc + ".xlsx", [{"ten": ten_trang, "tieuDe": tieu_de, "dong": [[_an_toan_csv_xlsx(x) for x in r] for r in dong]}])
    return _tra_csv(ten_goc + ".csv", tieu_de, dong)


def _an_toan_csv_xlsx(v):
    return v if v is None or isinstance(v, (int, float, bool)) else str(v)


def _hoa_don_goc(db: Session, *cot):
    """Hóa đơn nối lượt đặt, bảng giá (chuyên khoa), lịch làm việc (bác sĩ), bệnh nhân."""
    return (db.query(*cot).select_from(HoaDon)
            .join(DatLichKham, DatLichKham.MaDatLich == HoaDon.MaDatLich)
            .join(BangGiaKham, BangGiaKham.MaBangGia == DatLichKham.MaBangGia)
            .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec))


def _loc_phu(query, ma_chuyen_khoa, ma_bac_si):
    if ma_chuyen_khoa:
        query = query.filter(BangGiaKham.MaChuyenKhoa == ma_chuyen_khoa)
    if ma_bac_si:
        query = query.filter(LichLamViec.MaBacSi == ma_bac_si)
    return query


@router.get("/summary")
def bao_cao_tong_quan(tuNgay: Optional[datetime.date] = None, denNgay: Optional[datetime.date] = None,
                      nhom: str = Query(default="ngay", pattern="^(ngay|thang)$"), maChuyenKhoa: Optional[str] = Query(default=None, max_length=10),
                      maBacSi: Optional[str] = Query(default=None, max_length=10), db: Session = Depends(get_db)):
    """Tổng quan trong khoảng ngày: doanh thu gộp (khám, thuốc), lượt hoàn thành/hủy, chuỗi theo ngày hoặc tháng, theo chuyên khoa, theo bác sĩ."""
    tu, den = _khoang_ngay(tuNgay, denNgay)
    tu_dt, den_dt = datetime.datetime.combine(tu, datetime.time.min), _het_ngay(den)

    # --- tiền: hóa đơn đã thanh toán trong khoảng
    # thanh toán MÔ PHỎNG (hình thức 'MoPhong', không có tiền thật) KHÔNG tính vào doanh thu
    dk_tien = [HoaDon.TrangThai == DA_TT, HoaDon.PhuongThucThanhToan != "MoPhong", HoaDon.NgayThanhToan >= tu_dt, HoaDon.NgayThanhToan < den_dt]
    q_tien = _loc_phu(_hoa_don_goc(db, HoaDon.LoaiHoaDon, func.sum(HoaDon.TongTien), func.count(HoaDon.MaHoaDon)).filter(*dk_tien), maChuyenKhoa, maBacSi)
    theo_loai = {loai: (_tien(tong), n) for loai, tong, n in q_tien.group_by(HoaDon.LoaiHoaDon).all()}
    doanh_thu_gop = sum(t for t, _ in theo_loai.values())
    so_hoa_don = sum(n for _, n in theo_loai.values())

    cot_ky = func.to_char(HoaDon.NgayThanhToan, "YYYY-MM-DD" if nhom == "ngay" else "YYYY-MM")
    ky = (_loc_phu(_hoa_don_goc(db, cot_ky, func.sum(HoaDon.TongTien), func.count(HoaDon.MaHoaDon)).filter(*dk_tien), maChuyenKhoa, maBacSi)
          .group_by(cot_ky).order_by(cot_ky).all())

    # --- lượt khám theo ngày khám trong khoảng
    def luot(*dk):
        q = (db.query(func.count(DatLichKham.MaDatLich)).select_from(DatLichKham)
             .join(BangGiaKham, BangGiaKham.MaBangGia == DatLichKham.MaBangGia)
             .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
             .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
             .filter(LichPhongKham.NgayKham >= tu, LichPhongKham.NgayKham <= den, *dk))
        return _loc_phu(q, maChuyenKhoa, maBacSi).scalar() or 0
    luot_hoan_thanh, luot_huy, luot_tong = luot(DatLichKham.TrangThai == HOAN_THANH), luot(DatLichKham.TrangThai == DA_HUY), luot()

    # --- theo chuyên khoa: doanh thu + lượt hoàn thành
    dt_ck = dict(_loc_phu(_hoa_don_goc(db, BangGiaKham.MaChuyenKhoa, func.sum(HoaDon.TongTien)).filter(*dk_tien), maChuyenKhoa, maBacSi)
                 .group_by(BangGiaKham.MaChuyenKhoa).all())
    lt_ck = dict(_loc_phu(db.query(BangGiaKham.MaChuyenKhoa, func.count(DatLichKham.MaDatLich)).select_from(DatLichKham)
                          .join(BangGiaKham, BangGiaKham.MaBangGia == DatLichKham.MaBangGia)
                          .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
                          .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
                          .filter(LichPhongKham.NgayKham >= tu, LichPhongKham.NgayKham <= den, DatLichKham.TrangThai == HOAN_THANH),
                          maChuyenKhoa, maBacSi).group_by(BangGiaKham.MaChuyenKhoa).all())
    ten_ck = dict(db.query(ChuyenKhoa.MaChuyenKhoa, ChuyenKhoa.TenChuyenKhoa).filter(ChuyenKhoa.MaChuyenKhoa.in_(set(dt_ck) | set(lt_ck))).all()) if (dt_ck or lt_ck) else {}
    theo_ck = sorted(({"MaChuyenKhoa": m, "TenChuyenKhoa": ten_ck.get(m), "DoanhThu": _tien(dt_ck.get(m)), "LuotHoanThanh": lt_ck.get(m, 0)}
                      for m in set(dt_ck) | set(lt_ck)), key=lambda x: (-x["DoanhThu"], x["MaChuyenKhoa"]))

    # --- theo bác sĩ: lượt hoàn thành + doanh thu
    dt_bs = dict(_loc_phu(_hoa_don_goc(db, LichLamViec.MaBacSi, func.sum(HoaDon.TongTien)).filter(*dk_tien), maChuyenKhoa, maBacSi)
                 .group_by(LichLamViec.MaBacSi).all())
    lt_bs = dict(_loc_phu(db.query(LichLamViec.MaBacSi, func.count(DatLichKham.MaDatLich)).select_from(DatLichKham)
                          .join(BangGiaKham, BangGiaKham.MaBangGia == DatLichKham.MaBangGia)
                          .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
                          .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
                          .filter(LichPhongKham.NgayKham >= tu, LichPhongKham.NgayKham <= den, DatLichKham.TrangThai == HOAN_THANH),
                          maChuyenKhoa, maBacSi).group_by(LichLamViec.MaBacSi).all())
    ten_bs = dict(db.query(BacSi.MaBacSi, BacSi.HoTen).filter(BacSi.MaBacSi.in_(set(dt_bs) | set(lt_bs))).all()) if (dt_bs or lt_bs) else {}
    theo_bs = sorted(({"MaBacSi": m, "HoTen": ten_bs.get(m), "DoanhThu": _tien(dt_bs.get(m)), "LuotHoanThanh": lt_bs.get(m, 0)}
                      for m in set(dt_bs) | set(lt_bs)), key=lambda x: (-x["DoanhThu"], -x["LuotHoanThanh"], x["MaBacSi"]))

    # --- tiền còn phải hoàn: tính đến thời điểm hiện tại, không phụ thuộc khoảng ngày
    can_hoan = _loc_phu(_hoa_don_goc(db, func.sum(HoaDon.TongTien), func.count(HoaDon.MaHoaDon)).filter(_loc_can_hoan_tien()), maChuyenKhoa, maBacSi)
    tong_hoan, so_hoan = can_hoan.one()
    # dòng cận lâm sàng đã hủy mà hóa đơn đã thu và chưa ghi nhận hoàn tiền (hoàn theo từng dòng, không theo cả hóa đơn)
    cls_hoan = _loc_phu(_hoa_don_goc(db, func.coalesce(func.sum(ChiTietChiDinhCLS.DonGia), 0), func.count(ChiTietChiDinhCLS.MaCTCD))
                        .join(PhieuChiDinhCLS, PhieuChiDinhCLS.MaHoaDon == HoaDon.MaHoaDon).join(ChiTietChiDinhCLS, ChiTietChiDinhCLS.MaChiDinh == PhieuChiDinhCLS.MaChiDinh)
                        .filter(ChiTietChiDinhCLS.TrangThai == "DaHuy", HoaDon.TrangThai == DA_TT, ChiTietChiDinhCLS.HoanTienLuc.is_(None)), maChuyenKhoa, maBacSi).one()
    return {"TuNgay": tu, "DenNgay": den, "Nhom": nhom,
            "TongQuan": {"DoanhThuGop": doanh_thu_gop, "DoanhThuKham": theo_loai.get("Khám", (0.0, 0))[0], "DoanhThuThuoc": theo_loai.get("Thuốc", (0.0, 0))[0], "DoanhThuCLS": theo_loai.get("CLS", (0.0, 0))[0],
                         "SoHoaDonDaThu": so_hoa_don, "LuotDat": luot_tong, "LuotHoanThanh": luot_hoan_thanh, "LuotHuy": luot_huy,
                         "TienCanHoan": _tien(tong_hoan), "SoHoaDonCanHoan": so_hoan or 0, "TienCLSCanHoan": _tien(cls_hoan[0]), "SoDongCLSCanHoan": cls_hoan[1] or 0},
            "ChuoiThoiGian": [{"Ky": k, "DoanhThu": _tien(t), "SoHoaDon": n} for k, t, n in ky],
            "TheoChuyenKhoa": theo_ck, "TheoBacSi": theo_bs,
            "GhiChu": "DoanhThuGop chưa trừ tiền đã hoàn (hoàn tiền chỉ ghi nhận trong hệ thống). TienCanHoan là số còn phải hoàn tính đến hiện tại (không phụ thuộc khoảng ngày, nhưng theo bộ lọc chuyên khoa/bác sĩ nếu có)."}


def _truy_van_hoa_don(db: Session, tu, den, theo_ngay, trang_thai, loai, q, ma_chuyen_khoa, ma_bac_si):
    cot_ngay = HoaDon.NgayLap if theo_ngay == "lap" else HoaDon.NgayThanhToan
    query = (_hoa_don_goc(db, HoaDon, DatLichKham, BenhNhan.HoTen, BacSi.HoTen, ChuyenKhoa.TenChuyenKhoa)
             .join(BenhNhan, BenhNhan.MaBenhNhan == DatLichKham.MaBenhNhan)
             .join(BacSi, BacSi.MaBacSi == LichLamViec.MaBacSi)
             .join(ChuyenKhoa, ChuyenKhoa.MaChuyenKhoa == BangGiaKham.MaChuyenKhoa)
             .filter(cot_ngay >= datetime.datetime.combine(tu, datetime.time.min), cot_ngay < _het_ngay(den)))
    if trang_thai:
        query = query.filter(HoaDon.TrangThai == trang_thai)
    if loai:
        query = query.filter(HoaDon.LoaiHoaDon == loai)
    if q and q.strip():
        mau = _mau_tim(q)
        query = query.filter(or_(_co(BenhNhan.HoTen, mau), _co(HoaDon.MaHoaDon, mau), _co(HoaDon.MaDatLich, mau)))
    return _loc_phu(query, ma_chuyen_khoa, ma_bac_si)


def _dong_hoa_don(db: Session, rows) -> list:
    ds = [h for h, _, _, _, _ in rows]
    da_hoan = _da_hoan_tien(db, ds)
    ma_can = set()
    if ds:
        ma_can = {m for (m,) in _hoa_don_goc(db, HoaDon.MaHoaDon).filter(HoaDon.MaHoaDon.in_([h.MaHoaDon for h in ds]), _loc_can_hoan_tien())}
    return [{"MaHoaDon": h.MaHoaDon, "MaDatLich": h.MaDatLich, "TenBenhNhan": bn, "TenBacSi": bs, "ChuyenKhoa": ck, "LoaiHoaDon": h.LoaiHoaDon,
             "TongTien": _tien(h.TongTien), "TrangThai": h.TrangThai, "NgayLap": h.NgayLap, "NgayThanhToan": h.NgayThanhToan,
             "PhuongThucThanhToan": h.PhuongThucThanhToan, "TrangThaiLich": dl.TrangThai, "CanHoanTien": h.MaHoaDon in ma_can,
             "DaHoanTien": h.MaHoaDon in da_hoan} for h, dl, bn, bs, ck in rows]


@router.get("/invoices")
def bao_cao_hoa_don(response: Response, tuNgay: Optional[datetime.date] = None, denNgay: Optional[datetime.date] = None,
                    theoNgay: str = Query(default="lap", pattern="^(lap|thanhToan)$"), trangThai: Optional[str] = Query(default=None, max_length=20),
                    loaiHoaDon: Optional[str] = Query(default=None, pattern="^(Khám|Thuốc)$"), q: Optional[str] = Query(default=None, max_length=100),
                    maChuyenKhoa: Optional[str] = Query(default=None, max_length=10), maBacSi: Optional[str] = Query(default=None, max_length=10),
                    dinhDang: str = Query(default="json", pattern="^(json|csv|xlsx)$"), trang: int = Query(default=1, ge=1),
                    soDong: int = Query(default=100, ge=1, le=500), db: Session = Depends(get_db)):
    """Danh sách hóa đơn trong khoảng ngày (theoNgay=lap: ngày lập; thanhToan: ngày thanh toán). dinhDang=csv tải toàn bộ kết quả lọc (bỏ phân trang)."""
    tu, den = _khoang_ngay(tuNgay, denNgay)
    query = _truy_van_hoa_don(db, tu, den, theoNgay, trangThai, loaiHoaDon, q, maChuyenKhoa, maBacSi)
    if dinhDang in ("csv", "xlsx"):
        dong = _dong_hoa_don(db, query.order_by(HoaDon.NgayLap, HoaDon.MaHoaDon).limit(TOI_DA_DONG_CSV + 1).all())
        return _tra_bang(dinhDang, "hoa-don_%s_%s" % (tu, den),
                        ["Mã hóa đơn", "Mã lịch", "Bệnh nhân", "Bác sĩ", "Chuyên khoa", "Loại", "Số tiền", "Trạng thái", "Ngày lập", "Ngày thanh toán",
                         "Hình thức", "Trạng thái lịch", "Cần hoàn tiền", "Đã ghi hoàn tiền"],
                        [[d["MaHoaDon"], d["MaDatLich"], d["TenBenhNhan"], d["TenBacSi"], d["ChuyenKhoa"], d["LoaiHoaDon"], d["TongTien"], d["TrangThai"],
                          d["NgayLap"], d["NgayThanhToan"] or "", d["PhuongThucThanhToan"] or "", d["TrangThaiLich"],
                          "Có" if d["CanHoanTien"] else "Không", "Có" if d["DaHoanTien"] else "Không"] for d in dong], "Hóa đơn")
    rows = _phan_trang(query.order_by(HoaDon.NgayLap.desc(), HoaDon.MaHoaDon), trang, soDong, response).all()
    return _dong_hoa_don(db, rows)


@router.get("/refunds-needed")
def bao_cao_can_hoan_tien(response: Response, dinhDang: str = Query(default="json", pattern="^(json|csv|xlsx)$"), trang: int = Query(default=1, ge=1),
                          soDong: int = Query(default=100, ge=1, le=500), db: Session = Depends(get_db)):
    """Hóa đơn đã thu tiền nhưng lượt đã hủy (hoặc VNPay thu trùng) và CHƯA ghi nhận hoàn tiền. Chỉ đọc; ghi nhận hoàn tiền là việc của nhân viên."""
    query = (_hoa_don_goc(db, HoaDon, DatLichKham, BenhNhan.HoTen, BacSi.HoTen, ChuyenKhoa.TenChuyenKhoa)
             .join(BenhNhan, BenhNhan.MaBenhNhan == DatLichKham.MaBenhNhan)
             .join(BacSi, BacSi.MaBacSi == LichLamViec.MaBacSi)
             .join(ChuyenKhoa, ChuyenKhoa.MaChuyenKhoa == BangGiaKham.MaChuyenKhoa)
             .filter(_loc_can_hoan_tien()))
    if dinhDang in ("csv", "xlsx"):
        dong = _dong_hoa_don(db, query.order_by(HoaDon.NgayThanhToan, HoaDon.MaHoaDon).limit(TOI_DA_DONG_CSV + 1).all())
        return _tra_bang(dinhDang, "can-hoan-tien_%s" % bay_gio_vn().date(),
                        ["Mã hóa đơn", "Mã lịch", "Bệnh nhân", "Chuyên khoa", "Loại", "Số tiền", "Ngày thanh toán", "Hình thức", "Trạng thái lịch"],
                        [[d["MaHoaDon"], d["MaDatLich"], d["TenBenhNhan"], d["ChuyenKhoa"], d["LoaiHoaDon"], d["TongTien"], d["NgayThanhToan"] or "",
                          d["PhuongThucThanhToan"] or "", d["TrangThaiLich"]] for d in dong], "Cần hoàn tiền")
    rows = _phan_trang(query.order_by(HoaDon.NgayThanhToan, HoaDon.MaHoaDon), trang, soDong, response).all()
    return _dong_hoa_don(db, rows)


# ------------------------------------------------------------------ chuyển bảng bất kỳ sang Excel
_O = Optional[Union[StrictStr, StrictInt, StrictFloat, StrictBool]]


class TrangTinh(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ten: str = Field(min_length=1, max_length=31)
    tieuDe: List[str] = Field(min_length=1, max_length=30)
    dong: List[List[_O]] = Field(max_length=TOI_DA_DONG_CSV)   # mỗi dòng <= số tiêu đề (kiểm ở xuat_xlsx)


class XlsxReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenTep: str = Field(pattern=r"^[A-Za-z0-9._-]{1,80}$")
    trang: List[TrangTinh] = Field(min_length=1, max_length=8)


@router.post("/xlsx")
def xuat_xlsx(req: XlsxReq):
    """Chuyển các bảng mà trang quản trị đang hiển thị thành tệp Excel (nhiều trang tính). Chỉ định dạng dữ liệu được gửi lên, không đọc CSDL."""
    for t in req.trang:
        for r in t.dong:
            if len(r) > len(t.tieuDe):
                raise HTTPException(status_code=422, detail="Số cột của dòng dữ liệu vượt số tiêu đề")
            if any(isinstance(x, float) and not math.isfinite(x) for x in r):
                raise HTTPException(status_code=422, detail="Ô số không hợp lệ (NaN hoặc vô cực)")
            if any(isinstance(x, str) and len(x) > 2000 for x in r) or any(len(h) > 100 for h in t.tieuDe):
                raise HTTPException(status_code=422, detail="Ô dữ liệu quá dài")
    ten = req.tenTep if req.tenTep.lower().endswith(".xlsx") else req.tenTep + ".xlsx"
    return _tra_xlsx(ten, [{"ten": t.ten, "tieuDe": t.tieuDe, "dong": t.dong} for t in req.trang])
