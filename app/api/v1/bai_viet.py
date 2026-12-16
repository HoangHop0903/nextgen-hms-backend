"""Bài viết/tin tức: API công khai (chỉ đọc) cho trang chủ và API quản trị (chỉ ADMIN).
Nội dung bài viết lưu và trả về dạng VĂN BẢN THUẦN (không HTML); giao diện hiển thị bằng textContent nên không có XSS."""
import datetime
import re
import secrets
import unicodedata
from typing import Optional

from fastapi import Response, APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.xac_thuc import yeu_cau_vai_tro
from app.models.models import BacSi, BaiViet, ChuyenKhoa, TaiKhoan

cong_khai = APIRouter()
quan_tri = APIRouter()

DA_DANG, NHAP, AN = "Đã đăng", "Nháp", "Ẩn"
_KY_TU_CAM = "\\s\"'<>\\\\\\x00-\\x1f\\x7f"
_DUONG_DAN_ANH = re.compile(r"^(https?://[^" + _KY_TU_CAM + r"]+|/uploads/[^" + _KY_TU_CAM + r"]+)$")
_SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def _bay_gio() -> datetime.datetime:
    return datetime.datetime.utcnow().replace(microsecond=0)


def _iso(d: Optional[datetime.datetime]) -> Optional[str]:
    return d.isoformat() + "Z" if d else None  # giờ lưu là UTC


def tao_slug(tieu_de: str) -> str:
    s = unicodedata.normalize("NFD", tieu_de).replace("đ", "d").replace("Đ", "D")
    s = "".join(c for c in s if unicodedata.category(c) != "Mn").lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:80] or "bai-viet"


def _slug_duy_nhat(db: Session, goc: str) -> str:
    for i in range(1, 50):
        ung_vien = goc if i == 1 else "%s-%d" % (goc, i)
        if not db.query(BaiViet.MaBaiViet).filter(BaiViet.Slug == ung_vien).first():
            return ung_vien
    return "%s-%s" % (goc, secrets.token_hex(3))


# ---------------------------------------------------------------- Dữ liệu vào
class BaiVietVao(BaseModel):
    TieuDe: str = Field(min_length=1, max_length=200)
    TomTat: Optional[str] = Field(default=None, max_length=500)
    NoiDung: str = Field(min_length=1, max_length=50000)
    AnhDaiDien: Optional[str] = Field(default=None, max_length=500)

    @field_validator("TieuDe", "NoiDung")
    @classmethod
    def khong_rong(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Không được để trống")
        return v

    @field_validator("TomTat")
    @classmethod
    def gon_tom_tat(cls, v: Optional[str]) -> Optional[str]:
        return v.strip() or None if v else None

    @field_validator("AnhDaiDien")
    @classmethod
    def anh_hop_le(cls, v: Optional[str]) -> Optional[str]:
        if not v or not v.strip():
            return None
        v = v.strip()
        if not _DUONG_DAN_ANH.match(v) or (v.startswith("/uploads/") and re.search(r"\.\.|%2e", v, re.I)):
            raise ValueError("Đường dẫn ảnh phải bắt đầu bằng http://, https:// hoặc /uploads/")
        return v


class NoiBatVao(BaseModel):
    ThuTu: Optional[int] = Field(default=None, description="1 hoặc 2 để đặt bài nổi bật; null để bỏ nổi bật")

    @field_validator("ThuTu")
    @classmethod
    def thu_tu_hop_le(cls, v: Optional[int]) -> Optional[int]:
        if v is not None and v not in (1, 2):
            raise ValueError("Thứ tự nổi bật chỉ là 1 hoặc 2")
        return v


# ---------------------------------------------------------------- Dữ liệu ra
def _tom_tat_bai(b: BaiViet) -> dict:
    return {"ma": b.MaBaiViet, "slug": b.Slug, "tieuDe": b.TieuDe, "tomTat": b.TomTat, "anhDaiDien": b.AnhDaiDien,
            "ngayDang": _iso(b.NgayDang), "thuTuNoiBat": b.ThuTuNoiBat}


def _bai_day_du(b: BaiViet) -> dict:
    d = _tom_tat_bai(b)
    d.update({"noiDung": b.NoiDung, "trangThai": b.TrangThai, "ngayTao": _iso(b.NgayTao), "ngayCapNhat": _iso(b.NgayCapNhat), "maTaiKhoan": b.MaTaiKhoan})
    return d


# ================================================================ CÔNG KHAI
# Dữ liệu công khai cho trang chủ: bộ đệm của CDN 60 giây (đổi bài viết/bác sĩ hiện sau tối đa ~1 phút), tránh mở kết nối CSDL ở xa cho mỗi lượt xem.
CACHE_CONG_KHAI = "public, max-age=30, s-maxage=60, stale-while-revalidate=300"
def _bai_da_dang(db: Session):
    return db.query(BaiViet).filter(BaiViet.TrangThai == DA_DANG, BaiViet.NgayDang <= _bay_gio())


@cong_khai.get("/bai-viet")
def ds_bai_viet_cong_khai(response: Response, limit: int = Query(6, ge=1, le=50), noi_bat: Optional[bool] = None, db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = CACHE_CONG_KHAI
    q = _bai_da_dang(db)
    if noi_bat is True:
        q = q.filter(BaiViet.ThuTuNoiBat.isnot(None)).order_by(BaiViet.ThuTuNoiBat.asc())
    else:
        if noi_bat is False:
            q = q.filter(BaiViet.ThuTuNoiBat.is_(None))
        q = q.order_by(BaiViet.NgayDang.desc(), BaiViet.MaBaiViet.desc())
    return {"items": [_tom_tat_bai(b) for b in q.limit(limit).all()]}


@cong_khai.get("/bai-viet/{slug}")
def chi_tiet_bai_viet_cong_khai(slug: str, response: Response, db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = CACHE_CONG_KHAI
    b = _bai_da_dang(db).filter(BaiViet.Slug == slug).first()
    if not b:
        raise HTTPException(status_code=404, detail="Không tìm thấy bài viết")
    d = _tom_tat_bai(b)
    d["noiDung"] = b.NoiDung
    return d


@cong_khai.get("/chuyen-khoa")
def ds_chuyen_khoa_cong_khai(response: Response, db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = CACHE_CONG_KHAI
    ds = db.query(ChuyenKhoa).filter(ChuyenKhoa.TrangThai.is_(True)).order_by(ChuyenKhoa.TenChuyenKhoa).all()
    dem = dict(db.query(BacSi.MaChuyenKhoa, func.count(BacSi.MaBacSi)).filter(BacSi.TrangThai.is_(True)).group_by(BacSi.MaChuyenKhoa).all())
    return {"items": [{"ma": c.MaChuyenKhoa, "ten": c.TenChuyenKhoa, "moTa": c.MoTa, "soBacSi": int(dem.get(c.MaChuyenKhoa, 0))} for c in ds]}


@cong_khai.get("/so-lieu")
def so_lieu_cong_khai(response: Response, db: Session = Depends(get_db)):
    """Số liệu hiện ở trang chủ (đếm thật): chuyên khoa đang hoạt động và bác sĩ đang hoạt động thuộc chuyên khoa đang hoạt động."""
    response.headers["Cache-Control"] = CACHE_CONG_KHAI
    khoa = db.query(func.count(ChuyenKhoa.MaChuyenKhoa)).filter(ChuyenKhoa.TrangThai.is_(True)).scalar() or 0
    bs = (db.query(func.count(BacSi.MaBacSi)).join(ChuyenKhoa, BacSi.MaChuyenKhoa == ChuyenKhoa.MaChuyenKhoa)
          .filter(BacSi.TrangThai.is_(True), ChuyenKhoa.TrangThai.is_(True)).scalar() or 0)
    return {"SoChuyenKhoa": khoa, "SoBacSi": bs}


def _bo_dau(v: str) -> str:
    """Chữ thường, bỏ dấu tiếng Việt: để tìm 'tim mach' ra 'Tim mạch'."""
    s = unicodedata.normalize("NFD", v or "").replace("đ", "d").replace("Đ", "D")
    return "".join(c for c in s if unicodedata.category(c) != "Mn").lower().strip()


def _the_bac_si(b, c) -> dict:
    return {"ma": b.MaBacSi, "hoTen": b.HoTen, "hocVi": b.HocVi, "chuyenKhoa": c.TenChuyenKhoa, "maChuyenKhoa": c.MaChuyenKhoa,
            "kinhNghiemNam": b.KinhNghiemNam, "anh": b.AnhDaiDien}


def _bac_si_dang_lam(db: Session):
    return (db.query(BacSi, ChuyenKhoa).join(ChuyenKhoa, BacSi.MaChuyenKhoa == ChuyenKhoa.MaChuyenKhoa)
            .filter(BacSi.TrangThai.is_(True), ChuyenKhoa.TrangThai.is_(True)).order_by(BacSi.HoTen))


@cong_khai.get("/bac-si")
def ds_bac_si_cong_khai(response: Response, limit: int = Query(12, ge=1, le=100), q: Optional[str] = Query(None, max_length=60),
                        khoa: Optional[str] = Query(None, max_length=10), db: Session = Depends(get_db)):
    """Chỉ trả thông tin công khai: tên, học vị, chuyên khoa, kinh nghiệm, ảnh. Không trả số điện thoại, email.
    q: tìm theo tên (không phân biệt dấu); khoa: mã chuyên khoa."""
    response.headers["Cache-Control"] = CACHE_CONG_KHAI
    truy_van = _bac_si_dang_lam(db)
    if khoa:
        truy_van = truy_van.filter(BacSi.MaChuyenKhoa == khoa)
    ds = truy_van.all()
    if q and q.strip():
        k = _bo_dau(q)
        ds = [(b, c) for b, c in ds if k in _bo_dau(b.HoTen) or k in _bo_dau(c.TenChuyenKhoa)]
    return {"items": [_the_bac_si(b, c) for b, c in ds[:limit]]}


@cong_khai.get("/tim-kiem")
def tim_kiem_cong_khai(response: Response, q: str = Query(..., min_length=2, max_length=60), db: Session = Depends(get_db)):
    """Tìm nhanh trên cả trang: bác sĩ, chuyên khoa, bài viết đã đăng (không phân biệt dấu/hoa thường). Mỗi nhóm tối đa 8 kết quả."""
    response.headers["Cache-Control"] = CACHE_CONG_KHAI
    k = _bo_dau(q)
    if len(k) < 2:
        return {"bacSi": [], "chuyenKhoa": [], "baiViet": []}
    bs = [(b, c) for b, c in _bac_si_dang_lam(db).all() if k in _bo_dau(b.HoTen) or k in _bo_dau(c.TenChuyenKhoa) or k in _bo_dau(b.ChuyenMon or "")][:8]
    ck = [c for c in db.query(ChuyenKhoa).filter(ChuyenKhoa.TrangThai.is_(True)).order_by(ChuyenKhoa.TenChuyenKhoa).all()
          if k in _bo_dau(c.TenChuyenKhoa) or k in _bo_dau(c.MoTa or "")][:8]
    bv = [b for b in _bai_da_dang(db).order_by(BaiViet.NgayDang.desc()).limit(300).all() if k in _bo_dau(b.TieuDe) or k in _bo_dau(b.TomTat or "")][:8]
    return {"bacSi": [_the_bac_si(b, c) for b, c in bs],
            "chuyenKhoa": [{"ma": c.MaChuyenKhoa, "ten": c.TenChuyenKhoa, "moTa": c.MoTa} for c in ck],
            "baiViet": [_tom_tat_bai(b) for b in bv]}


@cong_khai.get("/bac-si/{ma}")
def chi_tiet_bac_si_cong_khai(ma: str, response: Response, db: Session = Depends(get_db)):
    """Hồ sơ giới thiệu cho popup trang chủ. Chỉ bác sĩ đang hoạt động thuộc chuyên khoa đang hoạt động; không trả số điện thoại, email."""
    response.headers["Cache-Control"] = CACHE_CONG_KHAI
    r = (db.query(BacSi, ChuyenKhoa).join(ChuyenKhoa, BacSi.MaChuyenKhoa == ChuyenKhoa.MaChuyenKhoa)
         .filter(BacSi.MaBacSi == ma, BacSi.TrangThai.is_(True), ChuyenKhoa.TrangThai.is_(True)).first())
    if not r:
        raise HTTPException(status_code=404, detail="Không tìm thấy bác sĩ")
    b, c = r
    return {"ma": b.MaBacSi, "hoTen": b.HoTen, "hocVi": b.HocVi, "chuyenKhoa": c.TenChuyenKhoa, "anh": b.AnhDaiDien,
            "kinhNghiemNam": b.KinhNghiemNam, "gioiThieu": b.GioiThieu, "chuyenMon": b.ChuyenMon,
            "thanhTich": [d.strip() for d in (b.ThanhTich or "").splitlines() if d.strip()]}


# ================================================================ QUẢN TRỊ (ADMIN)
admin = Depends(yeu_cau_vai_tro("ADMIN"))


def _lay(db: Session, ma: str) -> BaiViet:
    b = db.get(BaiViet, ma)
    if not b:
        raise HTTPException(status_code=404, detail="Không tìm thấy bài viết")
    return b


@quan_tri.get("")
def ds_bai_viet_quan_tri(q: Optional[str] = None, trang_thai: Optional[str] = None, trang: int = Query(1, ge=1),
                         so_luong: int = Query(20, ge=1, le=100), db: Session = Depends(get_db), _tk: TaiKhoan = admin):
    truy_van = db.query(BaiViet)
    if trang_thai:
        if trang_thai not in (NHAP, DA_DANG, AN):
            raise HTTPException(status_code=400, detail="Trạng thái không hợp lệ")
        truy_van = truy_van.filter(BaiViet.TrangThai == trang_thai)
    if q and q.strip():
        mau = "%" + q.strip().replace("%", r"\%").replace("_", r"\_") + "%"
        truy_van = truy_van.filter(or_(BaiViet.TieuDe.ilike(mau, escape="\\"), BaiViet.TomTat.ilike(mau, escape="\\")))
    tong = truy_van.count()
    ds = truy_van.order_by(BaiViet.NgayCapNhat.desc(), BaiViet.MaBaiViet.desc()).offset((trang - 1) * so_luong).limit(so_luong).all()
    return {"tong": tong, "trang": trang, "items": [_bai_day_du(b) for b in ds]}


@quan_tri.get("/{ma}")
def xem_bai_viet(ma: str, db: Session = Depends(get_db), _tk: TaiKhoan = admin):
    return _bai_day_du(_lay(db, ma))


@quan_tri.post("", status_code=201)
def tao_bai_viet(req: BaiVietVao, db: Session = Depends(get_db), tk: TaiKhoan = admin):
    b = BaiViet(MaBaiViet="BV" + secrets.token_hex(4), Slug=_slug_duy_nhat(db, tao_slug(req.TieuDe)), TieuDe=req.TieuDe, TomTat=req.TomTat,
                NoiDung=req.NoiDung, AnhDaiDien=req.AnhDaiDien, TrangThai=NHAP, MaTaiKhoan=tk.MaTaiKhoan,
                NgayTao=_bay_gio(), NgayCapNhat=_bay_gio())
    db.add(b)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Đường dẫn bài viết bị trùng, vui lòng thử lại")
    return _bai_day_du(b)


@quan_tri.put("/{ma}")
def sua_bai_viet(ma: str, req: BaiVietVao, db: Session = Depends(get_db), _tk: TaiKhoan = admin):
    b = _lay(db, ma)
    b.TieuDe, b.TomTat, b.NoiDung, b.AnhDaiDien, b.NgayCapNhat = req.TieuDe, req.TomTat, req.NoiDung, req.AnhDaiDien, _bay_gio()
    db.commit()
    return _bai_day_du(b)


@quan_tri.post("/{ma}/dang")
def dang_bai(ma: str, db: Session = Depends(get_db), _tk: TaiKhoan = admin):
    b = _lay(db, ma)
    b.TrangThai = DA_DANG
    if b.NgayDang is None:
        b.NgayDang = _bay_gio()
    b.NgayCapNhat = _bay_gio()
    db.commit()
    return _bai_day_du(b)


@quan_tri.post("/{ma}/an")
def an_bai(ma: str, db: Session = Depends(get_db), _tk: TaiKhoan = admin):
    b = _lay(db, ma)
    b.TrangThai = AN
    b.ThuTuNoiBat = None  # bài ẩn không được nổi bật
    b.NgayCapNhat = _bay_gio()
    db.commit()
    return _bai_day_du(b)


@quan_tri.put("/{ma}/noi-bat")
def dat_noi_bat(ma: str, req: NoiBatVao, db: Session = Depends(get_db), _tk: TaiKhoan = admin):
    """Đặt bài thành nổi bật vị trí 1 hoặc 2 (bài đang giữ vị trí đó bị bỏ nổi bật), hoặc ThuTu=null để bỏ nổi bật."""
    b = _lay(db, ma)
    if req.ThuTu is not None:
        if b.TrangThai != DA_DANG:
            raise HTTPException(status_code=409, detail="Chỉ bài đã đăng mới được đặt nổi bật")
        cu = db.query(BaiViet).filter(BaiViet.ThuTuNoiBat == req.ThuTu, BaiViet.MaBaiViet != ma).first()
        if cu:
            cu.ThuTuNoiBat = None
            db.flush()  # giải phóng vị trí trước khi gán, tránh vi phạm chỉ số duy nhất
    b.ThuTuNoiBat = req.ThuTu
    b.NgayCapNhat = _bay_gio()
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Vị trí nổi bật vừa bị thay đổi, vui lòng thử lại")
    return _bai_day_du(b)


@quan_tri.delete("/{ma}", status_code=204)
def xoa_bai_viet(ma: str, db: Session = Depends(get_db), _tk: TaiKhoan = admin):
    db.delete(_lay(db, ma))
    db.commit()
