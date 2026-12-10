"""Hỗ trợ passkey (WebAuthn): kiểm tra origin, mã thử thách (challenge) và mã xác thực ngắn hạn. Không dùng bảng lưu challenge:
challenge nằm trong một JWT ký bằng SECRET_KEY (hạn 5 phút, gắn với tài khoản, mục đích và origin), nên máy chủ không giữ trạng thái."""
import base64
import datetime
import os
import secrets
from urllib.parse import urlparse

import jwt
from fastapi import HTTPException, Request

from app.core.config import settings

# Giữ đồng bộ với main.DEV_ORIGINS (không import main để tránh vòng lặp import)
DEV_ORIGINS = "http://localhost:3000,http://127.0.0.1:3000,http://localhost:8080,http://127.0.0.1:8080,http://localhost:5500,http://127.0.0.1:5500"
HAN_CHALLENGE_GIAY = 300
HAN_XAC_THUC_PHUT = 30
TOI_DA_KHOA_MOI_TAI_KHOAN = 5
AUD = "hms-passkey"


def origin_hop_le(request: Request) -> tuple:
    """(origin, rp_id) của trang gọi. Origin phải nằm trong CORS_ORIGINS (chính danh sách giao diện được phép): kẻ tấn công ở trang khác
    không dùng được API này. rp_id = tên miền của origin (bắt buộc đúng với tên miền trang đang dùng passkey)."""
    cho_phep = [o.strip().rstrip("/") for o in (os.environ.get("CORS_ORIGINS") or DEV_ORIGINS).split(",")]
    cho_phep = [o for o in cho_phep if o and o != "*"]
    origin = (request.headers.get("origin") or "").rstrip("/")
    if not origin or origin not in cho_phep:
        raise HTTPException(status_code=403, detail="Trang này không được phép dùng xác thực bằng thiết bị")
    host = urlparse(origin).hostname
    if not host:
        raise HTTPException(status_code=403, detail="Địa chỉ trang không hợp lệ")
    return origin, host


def tao_challenge() -> bytes:
    return secrets.token_bytes(32)


def b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def tu_b64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def ky_challenge(ma_tai_khoan: str, muc: str, challenge: bytes, origin: str, rp_id: str) -> str:
    bay_gio = datetime.datetime.now(datetime.timezone.utc)
    return jwt.encode({"aud": AUD, "sub": ma_tai_khoan, "muc": muc, "ch": b64(challenge), "org": origin, "rp": rp_id,
                       "iat": bay_gio, "exp": bay_gio + datetime.timedelta(seconds=HAN_CHALLENGE_GIAY)}, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def doc_challenge(token: str, ma_tai_khoan: str, muc: str, origin: str) -> tuple:
    """Trả (challenge, rp_id) nếu token hợp lệ, đúng tài khoản, đúng mục đích (reg/auth) và đúng origin; ngược lại 400."""
    try:
        d = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM], audience=AUD)
    except jwt.PyJWTError:
        raise HTTPException(status_code=400, detail="Yêu cầu xác thực đã hết hạn hoặc không hợp lệ, vui lòng thử lại")
    if d.get("sub") != ma_tai_khoan or d.get("muc") != muc or d.get("org") != origin:
        raise HTTPException(status_code=400, detail="Yêu cầu xác thực không hợp lệ")
    return tu_b64(d["ch"]), d["rp"]


def ky_xac_thuc(ma_tai_khoan: str) -> str:
    """Mã ngắn hạn chứng minh 'tài khoản này vừa xác thực bằng thiết bị'. Dùng khi bắt đầu buổi tập."""
    bay_gio = datetime.datetime.now(datetime.timezone.utc)
    return jwt.encode({"aud": AUD, "sub": ma_tai_khoan, "muc": "xt", "iat": bay_gio, "exp": bay_gio + datetime.timedelta(minutes=HAN_XAC_THUC_PHUT)},
                      settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def kiem_tra_xac_thuc(token: str, ma_tai_khoan: str) -> bool:
    try:
        d = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM], audience=AUD)
    except jwt.PyJWTError:
        return False
    return d.get("muc") == "xt" and d.get("sub") == ma_tai_khoan
