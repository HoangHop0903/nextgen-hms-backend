"""Ảnh đại diện bác sĩ lưu trong CSDL.
- POST/DELETE /admin/doctor-photo/{ma}: CHỈ ADMIN (đã bắt buộc ở app/api/v1/__init__.py). Nhận JPG/PNG/WEBP nhận dạng theo NỘI DUNG, tối đa 400.000 byte (trình duyệt tự thu nhỏ trước khi gửi).
- GET /public/doctor-photo/{ma}: công khai, chỉ ảnh của bác sĩ đang hoạt động; trả đúng kiểu ảnh đã kiểm, kèm nosniff."""
import time

from sqlalchemy.dialects.postgresql import insert as pg_insert
from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.tien_ich import bay_gio_vn
from app.models.models import AnhBacSi, BacSi

GIOI_HAN = 400_000
TOI_THIEU = 100
quan_tri = APIRouter()
cong_khai = APIRouter()


def _kieu_anh(d: bytes):
    """Nhận dạng theo nội dung (không tin tên tệp hay Content-Type)."""
    if d[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if d[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if d[:4] == b"RIFF" and d[8:12] == b"WEBP":
        return "image/webp"
    return None


@quan_tri.post("/{ma_bs}")
def tai_anh_len(ma_bs: str, file: UploadFile = File(...), db: Session = Depends(get_db)):
    bs = db.get(BacSi, ma_bs)
    if not bs:
        raise HTTPException(status_code=404, detail="Không tìm thấy bác sĩ")
    du_lieu = file.file.read(GIOI_HAN + 1)
    if len(du_lieu) > GIOI_HAN:
        raise HTTPException(status_code=413, detail="Ảnh quá lớn sau khi thu nhỏ (tối đa 400 KB)")
    kieu = _kieu_anh(du_lieu) if len(du_lieu) >= TOI_THIEU else None
    if not kieu:
        raise HTTPException(status_code=415, detail="Chỉ nhận ảnh JPG, PNG hoặc WEBP")
    # ghi một câu lệnh duy nhất (thêm hoặc thay): hai lần tải cùng lúc không gây lỗi khóa chính
    ghi = pg_insert(AnhBacSi).values(MaBacSi=ma_bs, KieuMime=kieu, DuLieu=du_lieu, NgayCapNhat=bay_gio_vn())
    db.execute(ghi.on_conflict_do_update(index_elements=[AnhBacSi.MaBacSi], set_={"KieuMime": kieu, "DuLieu": du_lieu, "NgayCapNhat": bay_gio_vn()}))
    url = "/api/v1/public/doctor-photo/%s?v=%d" % (ma_bs, int(time.time()))
    bs.AnhDaiDien = url
    db.commit()
    return {"url": url, "kichThuoc": len(du_lieu)}


@quan_tri.delete("/{ma_bs}")
def xoa_anh(ma_bs: str, db: Session = Depends(get_db)):
    bs = db.get(BacSi, ma_bs)
    if not bs:
        raise HTTPException(status_code=404, detail="Không tìm thấy bác sĩ")
    anh = db.get(AnhBacSi, ma_bs)
    if anh:
        db.delete(anh)
    bs.AnhDaiDien = None
    db.commit()
    return {"message": "Đã xóa ảnh"}


@cong_khai.get("/doctor-photo/{ma_bs}")
def xem_anh(ma_bs: str, db: Session = Depends(get_db)):
    anh = db.query(AnhBacSi).join(BacSi, BacSi.MaBacSi == AnhBacSi.MaBacSi).filter(AnhBacSi.MaBacSi == ma_bs, BacSi.TrangThai.is_(True)).first()
    if not anh:
        raise HTTPException(status_code=404, detail="Không có ảnh")
    return Response(content=bytes(anh.DuLieu), media_type=anh.KieuMime,
                    headers={"Cache-Control": "public, max-age=3600", "X-Content-Type-Options": "nosniff", "Content-Disposition": "inline", "Content-Security-Policy": "default-src 'none'; sandbox"})
