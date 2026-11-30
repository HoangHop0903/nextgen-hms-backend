"""Băm và kiểm tra mật khẩu bằng bcrypt. Mật khẩu cũ lưu dạng văn bản thô (không bắt đầu bằng "$2") vẫn được chấp nhận
một lần rồi được băm lại ngay sau khi đăng nhập đúng."""
import hmac
from typing import Tuple

import bcrypt

# Giá trị đánh dấu "tài khoản không có mật khẩu dùng được" (admin mẫu, tài khoản Google cũ): không bao giờ khớp.
MAT_KHAU_KHOA = {"", "!", "google_oauth"}
GIOI_HAN_BYTE = 72  # giới hạn của bcrypt


def mat_khau_hop_le(mat_khau: str) -> bool:
    return 8 <= len(mat_khau) and len(mat_khau.encode("utf-8")) <= GIOI_HAN_BYTE


def get_password_hash(password: str) -> str:
    b = password.encode("utf-8")
    if len(b) > GIOI_HAN_BYTE:
        raise ValueError("Mật khẩu quá dài (tối đa 72 byte)")
    return bcrypt.hashpw(b, bcrypt.gensalt()).decode("ascii")


def da_bam(gia_tri: str) -> bool:
    return isinstance(gia_tri, str) and gia_tri.startswith("$2")


def kiem_tra_mat_khau(mat_khau: str, da_luu: str) -> Tuple[bool, bool]:
    """Trả (đúng?, cần băm lại?). Mật khẩu thô cũ đúng thì cần băm lại."""
    if da_luu is None or da_luu in MAT_KHAU_KHOA:
        return False, False
    if da_bam(da_luu):
        try:
            return bcrypt.checkpw(mat_khau.encode("utf-8"), da_luu.encode("ascii")), False
        except ValueError:
            return False, False
    return hmac.compare_digest(mat_khau.encode("utf-8"), da_luu.encode("utf-8")), True


_gia = None


def lam_cham_gia() -> None:
    """Chạy một phép băm giả để thời gian trả lời không tiết lộ tên đăng nhập có tồn tại hay không."""
    global _gia
    if _gia is None:
        _gia = bcrypt.hashpw(b"khong-dung", bcrypt.gensalt())
    bcrypt.checkpw(b"khong-dung-2", _gia)
