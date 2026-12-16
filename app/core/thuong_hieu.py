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


LOGO_MAC_DINH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "logo-mac-dinh.png")


def logo_mac_dinh_bytes() -> Optional[bytes]:
    """Logo AURACARE đi kèm hệ thống (PNG nền trong suốt), dùng khi quản trị chưa tải logo riêng."""
    try:
        with open(LOGO_MAC_DINH, "rb") as f:
            return f.read()
    except OSError:
        log.warning("Không đọc được logo mặc định", exc_info=True)
        return None


def url_logo() -> Optional[str]:
    """Địa chỉ công khai của logo (dùng trong email): logo quản trị tải lên, nếu chưa có thì logo mặc định của hệ thống."""
    v = _doc()["logo_v"]
    goc = os.environ.get("PUBLIC_BASE_URL", "https://nextgen-hms-api.vercel.app").strip().rstrip("/")
    if v is None:
        return "%s/api/v1/public/logo-mac-dinh.png" % goc if os.path.exists(LOGO_MAC_DINH) else None
    return "%s/api/v1/public/trang-anh/%s?v=%d" % (goc, KHOA_LOGO, v)


def logo_bytes():
    """(bytes, mime) của logo (logo quản trị tải lên, nếu chưa có thì logo mặc định) hoặc None (dùng khi tạo PDF)."""
    try:
        with SessionLocal() as db:
            a = db.get(AnhTrangWeb, KHOA_LOGO)
            if a is not None:
                return (bytes(a.DuLieu), a.KieuMime)
    except Exception:
        log.warning("Không đọc được logo", exc_info=True)
    mac_dinh = logo_mac_dinh_bytes()
    return (mac_dinh, "image/png") if mac_dinh else None
