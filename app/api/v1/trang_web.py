"""Cài đặt trang chủ do quản trị chỉnh.
- Quản trị (ADMIN): GET /admin/trang-web (xem cấu hình hiện tại), PUT /admin/trang-web/chu (tiêu đề/phụ đề banner; chuỗi rỗng = về mặc định),
  POST/DELETE /admin/trang-anh/{khoa} (ảnh banner, ảnh giới thiệu 1 và 2).
- Công khai: GET /public/trang-web (chỉ đọc), GET /public/trang-anh/{khoa} (ảnh).
- Giao diện trang chủ: PUT /admin/trang-web/giao-dien (màu header, thanh trên, banner, chữ banner, màu nhấn, màu tiêu đề; phông chữ; cỡ chữ). Chỉ nhận mã màu #rrggbb,
  phông trong danh sách cho phép, số trong khoảng cho phép; KHÔNG nhận CSS tự do. null = về mặc định. Công khai nhận lại trong trường "giaoDien".
- Thương hiệu: PUT /admin/trang-web/ten (TÊN trang web, 2..60 ký tự văn bản thuần; null = mặc định), logo tải bằng POST/DELETE /admin/trang-anh/logo. Công khai: trường "tenTrang" và anh.logo.
  Tên/logo được giao diện, email và PDF dùng (app/core/thuong_hieu.py).
Ảnh nhận dạng theo NỘI DUNG (JPG/PNG/WEBP), 100..800.000 byte (trình duyệt tự thu nhỏ trước khi gửi). Chữ chỉ là văn bản thuần, giao diện hiển thị bằng textContent."""
import re
import time
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.api.v1.anh_ho_so import kieu_anh
from app.core.database import get_db
from app.core import thuong_hieu
from app.core.tien_ich import bay_gio_vn
from app.models.models import AnhTrangWeb, CauHinhTrangWeb

GIOI_HAN = 800_000
TOI_THIEU = 100
KHOA_ANH = ("banner", "banner-2", "banner-3", "banner-4", "banner-5", "gioi-thieu-1", "gioi-thieu-2", "logo")
KHOA_CHU = {"TieuDe": "banner-tieu-de", "PhuDe": "banner-phu-de"}
# Giao diện trang chủ: khóa lưu "gd-<tên>" trong CauHinhTrangWeb (GiaTri là chuỗi). Màu #rrggbb; phông theo mã; số nguyên trong khoảng.
TIEN_TO_GD = "gd-"
TRUONG_MAU = ("mauHeader", "mauThanhTren", "mauBanner", "mauChuBanner", "mauNhan", "mauTieuDe")
TRUONG_PHONG = ("phongChu", "phongTieuDe")
PHONG_CHO_PHEP = ("he-thong", "arial", "tahoma", "verdana", "trebuchet", "georgia", "times")   # phông có sẵn trong máy, đủ dấu tiếng Việt
KHOANG_SO = {"doPhuBanner": (0, 100), "coChu": (85, 125), "coTieuDe": (80, 140), "coMenu": (85, 130)}   # đơn vị: phần trăm
_MAU = re.compile(r"#[0-9a-fA-F]{6}")   # dùng fullmatch (không dùng $: $ còn khớp trước ký tự xuống dòng cuối)
_SO = re.compile(r"[0-9]{1,3}")
quan_tri = APIRouter()
cong_khai = APIRouter()


def _cau_hinh(db: Session) -> dict:
    anh = {a.Khoa: a.NgayCapNhat for a in db.query(AnhTrangWeb.Khoa, AnhTrangWeb.NgayCapNhat)}
    chu = {c.Khoa: c.GiaTri for c in db.query(CauHinhTrangWeb.Khoa, CauHinhTrangWeb.GiaTri)}
    kq = {"anh": {k: ("/api/v1/public/trang-anh/%s?v=%d" % (k, int(anh[k].timestamp())) if k in anh else None) for k in KHOA_ANH}}
    for ten, khoa in KHOA_CHU.items():
        kq[ten] = chu.get(khoa)
    kq["giaoDien"] = _giao_dien(chu)
    ten = chu.get(thuong_hieu.KHOA_TEN)
    kq["tenTrang"] = ten if ten and thuong_hieu.ten_hop_le(ten) else None
    return kq


def _giao_dien(chu: dict) -> dict:
    """Chỉ trả các giá trị đang đặt và còn hợp lệ (dòng hỏng/lạ bị bỏ qua, trang chủ dùng mặc định)."""
    kq = {}
    for t in TRUONG_MAU:
        v = chu.get(TIEN_TO_GD + t)
        if v and _MAU.fullmatch(v):
            kq[t] = v.lower()
    for t in TRUONG_PHONG:
        v = chu.get(TIEN_TO_GD + t)
        if v in PHONG_CHO_PHEP:
            kq[t] = v
    for t, (lo, hi) in KHOANG_SO.items():
        v = chu.get(TIEN_TO_GD + t)
        if v and _SO.fullmatch(v) and lo <= int(v) <= hi:
            kq[t] = int(v)
    return kq


class ChuReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    TieuDe: Optional[str] = Field(default=None, max_length=200)
    PhuDe: Optional[str] = Field(default=None, max_length=300)


@quan_tri.get("/trang-web")
def xem_cau_hinh(db: Session = Depends(get_db)):
    return _cau_hinh(db)


@quan_tri.put("/trang-web/chu")
def doi_chu(req: ChuReq, db: Session = Depends(get_db)):
    """Gửi chuỗi rỗng hoặc null để về chữ mặc định; không gửi trường nào thì giữ nguyên trường đó."""
    for ten in req.model_fields_set:
        khoa, gia_tri = KHOA_CHU[ten], (getattr(req, ten) or "").strip()
        if not gia_tri:
            db.query(CauHinhTrangWeb).filter(CauHinhTrangWeb.Khoa == khoa).delete()
        else:
            ghi = pg_insert(CauHinhTrangWeb).values(Khoa=khoa, GiaTri=gia_tri, NgayCapNhat=bay_gio_vn())
            db.execute(ghi.on_conflict_do_update(index_elements=[CauHinhTrangWeb.Khoa], set_={"GiaTri": gia_tri, "NgayCapNhat": bay_gio_vn()}))
    db.commit()
    return _cau_hinh(db)


class GiaoDienReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mauHeader: Optional[str] = None
    mauThanhTren: Optional[str] = None
    mauBanner: Optional[str] = None
    mauChuBanner: Optional[str] = None
    mauNhan: Optional[str] = None
    mauTieuDe: Optional[str] = None
    phongChu: Optional[str] = None
    phongTieuDe: Optional[str] = None
    doPhuBanner: Optional[StrictInt] = None   # chỉ nhận số nguyên JSON (không true, 90.0, "90")
    coChu: Optional[StrictInt] = None   # chỉ nhận số nguyên JSON (không true, 90.0, "90")
    coTieuDe: Optional[StrictInt] = None   # chỉ nhận số nguyên JSON (không true, 90.0, "90")
    coMenu: Optional[StrictInt] = None   # chỉ nhận số nguyên JSON (không true, 90.0, "90")

    @field_validator(*TRUONG_MAU)
    @classmethod
    def _mau(cls, v):
        if v is not None and not _MAU.fullmatch(v):
            raise ValueError("Màu phải có dạng #rrggbb")
        return v

    @field_validator(*TRUONG_PHONG)
    @classmethod
    def _phong(cls, v):
        if v is not None and v not in PHONG_CHO_PHEP:
            raise ValueError("Phông chữ không có trong danh sách cho phép")
        return v

    @field_validator(*KHOANG_SO.keys())
    @classmethod
    def _so(cls, v, info):
        lo, hi = KHOANG_SO[info.field_name]
        if v is not None and not lo <= v <= hi:
            raise ValueError("Giá trị phải từ %d đến %d" % (lo, hi))
        return v


class TenReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    TenTrang: Optional[str] = None

    @field_validator("TenTrang")
    @classmethod
    def _ten(cls, v):
        if v is None:
            return None
        v = v.strip()
        if not v:
            return None   # chuỗi rỗng = về mặc định
        if not thuong_hieu.ten_hop_le(v):
            raise ValueError("Tên trang web dài %d đến %d ký tự, chỉ là văn bản thường (không dùng < >, không xuống dòng)" % (thuong_hieu.TOI_THIEU, thuong_hieu.TOI_DA))
        return v


@quan_tri.put("/trang-web/ten")
def doi_ten(req: TenReq, db: Session = Depends(get_db)):
    """Đặt tên trang web (dùng ở giao diện, email, PDF). null hoặc rỗng = về tên mặc định."""
    if req.TenTrang is None:
        db.query(CauHinhTrangWeb).filter(CauHinhTrangWeb.Khoa == thuong_hieu.KHOA_TEN).delete()
    else:
        ghi = pg_insert(CauHinhTrangWeb).values(Khoa=thuong_hieu.KHOA_TEN, GiaTri=req.TenTrang, NgayCapNhat=bay_gio_vn())
        db.execute(ghi.on_conflict_do_update(index_elements=[CauHinhTrangWeb.Khoa], set_={"GiaTri": req.TenTrang, "NgayCapNhat": bay_gio_vn()}))
    db.commit()
    thuong_hieu.lam_moi()
    return _cau_hinh(db)


@quan_tri.put("/trang-web/giao-dien")
def doi_giao_dien(req: GiaoDienReq, db: Session = Depends(get_db)):
    """Trường gửi null thì về mặc định; trường không gửi thì giữ nguyên."""
    for ten in req.model_fields_set:
        khoa, v = TIEN_TO_GD + ten, getattr(req, ten)
        if v is None:
            db.query(CauHinhTrangWeb).filter(CauHinhTrangWeb.Khoa == khoa).delete()
        else:
            gia_tri = str(v).lower() if ten in TRUONG_MAU else str(v)
            ghi = pg_insert(CauHinhTrangWeb).values(Khoa=khoa, GiaTri=gia_tri, NgayCapNhat=bay_gio_vn())
            db.execute(ghi.on_conflict_do_update(index_elements=[CauHinhTrangWeb.Khoa], set_={"GiaTri": gia_tri, "NgayCapNhat": bay_gio_vn()}))
    db.commit()
    return _cau_hinh(db)


def _kiem_khoa(khoa: str):
    if khoa not in KHOA_ANH:
        raise HTTPException(status_code=404, detail="Vị trí ảnh không hợp lệ")


@quan_tri.post("/trang-anh/{khoa}")
def tai_anh(khoa: str, file: UploadFile = File(...), db: Session = Depends(get_db)):
    _kiem_khoa(khoa)
    du_lieu = file.file.read(GIOI_HAN + 1)
    if len(du_lieu) > GIOI_HAN:
        raise HTTPException(status_code=413, detail="Ảnh quá lớn sau khi thu nhỏ (tối đa 800 KB)")
    kieu = kieu_anh(du_lieu) if len(du_lieu) >= TOI_THIEU else None
    if not kieu:
        raise HTTPException(status_code=415, detail="Chỉ nhận ảnh JPG, PNG hoặc WEBP")
    ghi = pg_insert(AnhTrangWeb).values(Khoa=khoa, KieuMime=kieu, DuLieu=du_lieu, NgayCapNhat=bay_gio_vn())
    db.execute(ghi.on_conflict_do_update(index_elements=[AnhTrangWeb.Khoa], set_={"KieuMime": kieu, "DuLieu": du_lieu, "NgayCapNhat": bay_gio_vn()}))
    db.commit()
    thuong_hieu.lam_moi()
    return {"url": "/api/v1/public/trang-anh/%s?v=%d" % (khoa, int(time.time())), "kichThuoc": len(du_lieu)}


@quan_tri.delete("/trang-anh/{khoa}")
def xoa_anh(khoa: str, db: Session = Depends(get_db)):
    """Xóa ảnh đã chọn: trang chủ quay về ảnh mặc định."""
    _kiem_khoa(khoa)
    db.query(AnhTrangWeb).filter(AnhTrangWeb.Khoa == khoa).delete()
    db.commit()
    thuong_hieu.lam_moi()
    return {"message": "Đã xóa ảnh, trang chủ dùng ảnh mặc định"}


@cong_khai.get("/trang-web")
def trang_web_cong_khai(response: Response, db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "public, max-age=30, s-maxage=60, stale-while-revalidate=300"
    return _cau_hinh(db)


@cong_khai.get("/logo-mac-dinh.png")
def logo_mac_dinh():
    """Logo AURACARE đi kèm hệ thống: email dùng khi quản trị chưa tải logo riêng."""
    du_lieu = thuong_hieu.logo_mac_dinh_bytes()
    if du_lieu is None:
        raise HTTPException(status_code=404, detail="Không có logo")
    return Response(content=du_lieu, media_type="image/png",
                    headers={"Cache-Control": "public, max-age=86400, s-maxage=86400", "X-Content-Type-Options": "nosniff", "Content-Disposition": "inline",
                             "Content-Security-Policy": "default-src 'none'; sandbox"})


@cong_khai.get("/trang-anh/{khoa}")
def xem_anh(khoa: str, v: Optional[int] = None, db: Session = Depends(get_db)):
    _kiem_khoa(khoa)
    anh = db.get(AnhTrangWeb, khoa)
    if not anh:
        raise HTTPException(status_code=404, detail="Không có ảnh")
    return Response(content=bytes(anh.DuLieu), media_type=anh.KieuMime,
                    headers={"Cache-Control": "public, max-age=31536000, s-maxage=31536000, immutable" if v is not None else "public, max-age=3600, s-maxage=3600",
                             "X-Content-Type-Options": "nosniff", "Content-Disposition": "inline",
                             "Content-Security-Policy": "default-src 'none'; sandbox"})
