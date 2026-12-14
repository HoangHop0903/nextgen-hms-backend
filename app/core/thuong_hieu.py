"""Thương hiệu do quản trị đặt: TÊN trang web và LOGO. Dùng cho email, PDF và API công khai.
Tên lưu ở CauHinhTrangWeb (khóa 'ten-trang'), logo ở AnhTrangWeb (khóa 'logo'). Không có dòng = dùng mặc định.
Đọc bằng phiên CSDL riêng, nhớ tạm 60 giây trong tiến trình; MỌI lỗi đọc đều rơi về mặc định (không bao giờ làm hỏng việc gửi thư/tạo PDF)."""
import logging
import os
import threading
import time
import unicodedata
from typing import Optional

from app.core.database import SessionLocal
from app.models.models import AnhTrangWeb, CauHinhTrangWeb

MAC_DINH = "NextGen HMS"
TOI_THIEU, TOI_DA = 2, 60
KHOA_TEN, KHOA_LOGO = "ten-trang", "logo"
_HAN_GIAY = 60
_khoa = threading.Lock()
_nho = {"t": 0.0, "ten": None, "logo_v": None}
log = logging.getLogger(__name__)


def ten_hop_le(v) -> bool:
    """Văn bản thuần 2..60 ký tự: không ký tự điều khiển/định dạng/ngắt dòng, không < >, không khoảng trắng thừa hai đầu."""
    if not isinstance(v, str) or v != v.strip() or not (TOI_THIEU <= len(v) <= TOI_DA):
        return False
    return not any(c in "<>" or unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in v)


def lam_moi() -> None:
    """Gọi sau khi quản trị đổi tên/logo để lần đọc kế tiếp lấy bản mới (chỉ trong tiến trình này)."""
    with _khoa:
        _nho["t"] = 0.0


def _doc() -> dict:
    with _khoa:
        if time.time() - _nho["t"] < _HAN_GIAY:
            return dict(_nho)
    ten, logo_v, loi = None, None, False
    try:
        with SessionLocal() as db:
            r = db.get(CauHinhTrangWeb, KHOA_TEN)
            if r is not None and ten_hop_le(r.GiaTri):
                ten = r.GiaTri
            a = db.query(AnhTrangWeb.NgayCapNhat).filter(AnhTrangWeb.Khoa == KHOA_LOGO).first()
            if a is not None:
                logo_v = int(a[0].timestamp())
    except Exception:   # CSDL tạm lỗi: dùng mặc định, không báo lỗi cho việc đang làm
        loi = True
        log.warning("Không đọc được thương hiệu, dùng mặc định", exc_info=True)
    with _khoa:
        # kết quả lỗi chỉ nhớ ~5 giây (thử lại sớm), kết quả đọc được nhớ _HAN_GIAY giây
        _nho.update(t=time.time() - ((_HAN_GIAY - 5) if loi else 0), ten=ten, logo_v=logo_v)
        return dict(_nho)


def ten_tuy_chinh() -> Optional[str]:
    """Tên do quản trị đặt, hoặc None nếu chưa đặt."""
    return _doc()["ten"]


def ten() -> str:
    return ten_tuy_chinh() or MAC_DINH


def url_logo() -> Optional[str]:
    """Địa chỉ công khai của logo (dùng trong email), hoặc None nếu chưa có logo."""
    v = _doc()["logo_v"]
    if v is None:
        return None
    goc = os.environ.get("PUBLIC_BASE_URL", "https://nextgen-hms-api.vercel.app").strip().rstrip("/")
    return "%s/api/v1/public/trang-anh/%s?v=%d" % (goc, KHOA_LOGO, v)


def logo_bytes():
    """(bytes, mime) của logo hoặc None (dùng khi tạo PDF)."""
    try:
        with SessionLocal() as db:
            a = db.get(AnhTrangWeb, KHOA_LOGO)
            return (bytes(a.DuLieu), a.KieuMime) if a is not None else None
    except Exception:
        log.warning("Không đọc được logo", exc_info=True)
        return None
