"""Ảnh đại diện lưu trong CSDL cho bác sĩ, nhân viên, bệnh nhân.
- Quản trị (ADMIN): POST/DELETE /admin/photo/{loai}/{ma} (loai = doctor|staff|patient; còn đường cũ /admin/doctor-photo/{ma}).
- Xem: bác sĩ CÔNG KHAI (GET /public/doctor-photo/{ma}, chỉ bác sĩ đang hoạt động); nhân viên/bệnh nhân CẦN ĐĂNG NHẬP (GET /photo/{loai}/{ma}):
  ADMIN và NHANVIEN xem được mọi ảnh, người khác chỉ xem ảnh của chính mình (ảnh bệnh nhân là dữ liệu cá nhân).
- Tự đổi ảnh của mình: /auth/upload-avatar gọi luu_anh() ở đây.
Ảnh nhận dạng theo NỘI DUNG (JPG/PNG/WEBP), 100..400.000 byte (trình duyệt tự thu nhỏ trước khi gửi)."""
import time
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.tien_ich import bay_gio_vn
from app.core.xac_thuc import lay_tai_khoan_hien_tai
from app.models.models import AnhBacSi, AnhBenhNhan, AnhNhanVien, BacSi, BenhNhan, NhanVien, TaiKhoan

GIOI_HAN = 400_000
TOI_THIEU = 100
# loại -> (model hồ sơ, model ảnh, cột khóa, công khai)
LOAI = {"doctor": (BacSi, AnhBacSi, "MaBacSi", True), "staff": (NhanVien, AnhNhanVien, "MaNhanVien", False), "patient": (BenhNhan, AnhBenhNhan, "MaBenhNhan", False)}
VAI_TRO_LOAI = {"BACSI": "doctor", "NHANVIEN": "staff", "BENHNHAN": "patient"}
quan_tri = APIRouter()
dang_nhap = APIRouter()
cong_khai = APIRouter()


def kieu_anh(d: bytes):
    """Nhận dạng theo nội dung (không tin tên tệp hay Content-Type)."""
    if d[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if d[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if d[:4] == b"RIFF" and d[8:12] == b"WEBP":
        return "image/webp"
    return None


def duong_dan(loai: str, ma: str) -> str:
    base = "/api/v1/public/doctor-photo/%s" if loai == "doctor" else "/api/v1/photo/" + loai + "/%s"
    return (base % ma) + "?v=%d" % int(time.time())


def _lay(loai: str, ma: str, db: Session):
    if loai not in LOAI:
        raise HTTPException(status_code=404, detail="Loại hồ sơ không hợp lệ")
    ho_so = db.get(LOAI[loai][0], ma)
    if not ho_so:
        raise HTTPException(status_code=404, detail="Không tìm thấy hồ sơ")
    return ho_so


def luu_anh(db: Session, loai: str, ma: str, du_lieu: bytes) -> str:
    """Kiểm ảnh rồi thêm-hoặc-thay trong MỘT câu lệnh; cập nhật cột AnhDaiDien của hồ sơ; commit. Trả đường dẫn dùng làm AnhDaiDien."""
    ho_so = _lay(loai, ma, db)
    if len(du_lieu) > GIOI_HAN:
        raise HTTPException(status_code=413, detail="Ảnh quá lớn sau khi thu nhỏ (tối đa 400 KB)")
    kieu = kieu_anh(du_lieu) if len(du_lieu) >= TOI_THIEU else None
    if not kieu:
        raise HTTPException(status_code=415, detail="Chỉ nhận ảnh JPG, PNG hoặc WEBP")
    anh_model, cot = LOAI[loai][1], LOAI[loai][2]
    ghi = pg_insert(anh_model).values(**{cot: ma}, KieuMime=kieu, DuLieu=du_lieu, NgayCapNhat=bay_gio_vn())
    db.execute(ghi.on_conflict_do_update(index_elements=[getattr(anh_model, cot)], set_={"KieuMime": kieu, "DuLieu": du_lieu, "NgayCapNhat": bay_gio_vn()}))
    url = duong_dan(loai, ma)
    ho_so.AnhDaiDien = url
    db.commit()
    return url


def _tai(loai: str, ma: str, file: UploadFile, db: Session):
    _lay(loai, ma, db)
    du_lieu = file.file.read(GIOI_HAN + 1)
    url = luu_anh(db, loai, ma, du_lieu)
    return {"url": url, "kichThuoc": len(du_lieu)}


def _xoa(loai: str, ma: str, db: Session):
    ho_so = _lay(loai, ma, db)
    anh = db.get(LOAI[loai][1], ma)
    if anh:
        db.delete(anh)
    ho_so.AnhDaiDien = None
    db.commit()
    return {"message": "Đã xóa ảnh"}


@quan_tri.post("/photo/{loai}/{ma}")
def tai_anh_len(loai: str, ma: str, file: UploadFile = File(...), db: Session = Depends(get_db)):
    return _tai(loai, ma, file, db)


@quan_tri.delete("/photo/{loai}/{ma}")
def xoa_anh(loai: str, ma: str, db: Session = Depends(get_db)):
    return _xoa(loai, ma, db)


@quan_tri.post("/doctor-photo/{ma}")
def tai_anh_bac_si(ma: str, file: UploadFile = File(...), db: Session = Depends(get_db)):
    return _tai("doctor", ma, file, db)


@quan_tri.delete("/doctor-photo/{ma}")
def xoa_anh_bac_si(ma: str, db: Session = Depends(get_db)):
    return _xoa("doctor", ma, db)


def _tra_anh(anh, rieng_tu: bool, co_phien_ban: bool = False) -> Response:
    # Ảnh công khai có ?v=<mốc thời gian> (đổi mỗi lần tải ảnh mới) → cho trình duyệt/CDN lưu 1 năm, lần sau không hỏi lại.
    cache = "private, max-age=300" if rieng_tu else ("public, max-age=31536000, s-maxage=31536000, immutable" if co_phien_ban else "public, max-age=3600")
    return Response(content=bytes(anh.DuLieu), media_type=anh.KieuMime,
                    headers={"Cache-Control": cache, "X-Content-Type-Options": "nosniff",
                             "Content-Disposition": "inline", "Content-Security-Policy": "default-src 'none'; sandbox"})


@cong_khai.get("/doctor-photo/{ma_bs}")
def xem_anh_bac_si(ma_bs: str, v: Optional[int] = None, db: Session = Depends(get_db)):
    anh = db.query(AnhBacSi).join(BacSi, BacSi.MaBacSi == AnhBacSi.MaBacSi).filter(AnhBacSi.MaBacSi == ma_bs, BacSi.TrangThai.is_(True)).first()
    if not anh:
        raise HTTPException(status_code=404, detail="Không có ảnh")
    return _tra_anh(anh, False, v is not None)


@dang_nhap.get("/photo/{loai}/{ma}")
def xem_anh(loai: str, ma: str, db: Session = Depends(get_db), tk: TaiKhoan = Depends(lay_tai_khoan_hien_tai)):
    ho_so = _lay(loai, ma, db)
    vai = (tk.VaiTro or "").strip().upper()
    if vai not in ("ADMIN", "NHANVIEN") and not (loai == "doctor" or ho_so.MaTaiKhoan == tk.MaTaiKhoan):
        raise HTTPException(status_code=403, detail="Không có quyền xem ảnh này")
    anh = db.get(LOAI[loai][1], ma)
    if not anh:
        raise HTTPException(status_code=404, detail="Không có ảnh")
    return _tra_anh(anh, True)
