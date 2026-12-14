"""Xác thực bằng token JWT có chữ ký (khóa SECRET_KEY trong biến môi trường).
Mỗi lời gọi kiểm tra lại tài khoản trong CSDL: tài khoản phải tồn tại và còn hoạt động.
Vai trò lấy từ CSDL, không tin vai trò ghi trong token."""
import datetime
import hashlib
import hmac
from typing import Callable

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.models.models import TaiKhoan

oauth2_scheme = OAuth2PasswordBearer(tokenUrl=f"{settings.API_V1_STR}/auth/login")


def phien_mat_khau(mat_khau_luu: str) -> str:
    """Dấu vân tay của mật khẩu đang lưu (12 ký tự đầu sha256). Đổi mật khẩu thì dấu vân tay đổi, token cũ mất hiệu lực."""
    return hashlib.sha256((mat_khau_luu or "").encode("utf-8")).hexdigest()[:12]


VAI_TRO_GHI_NHO = ("BENHNHAN", "CUUHO")  # chỉ hai vai trò này được giữ đăng nhập dài; ADMIN/BACSI/NHANVIEN luôn 24 giờ


def tao_token(ma_tai_khoan: str, vai_tro: str, mat_khau_luu: str, ghi_nho: bool = False) -> str:
    """ghi_nho chỉ có hiệu lực với VAI_TRO_GHI_NHO (do máy chủ quyết theo vai trò trong CSDL, không do client)."""
    dai = bool(ghi_nho) and (vai_tro or "").strip().upper() in VAI_TRO_GHI_NHO
    phut = settings.GHI_NHO_DANG_NHAP_NGAY * 24 * 60 if dai else settings.ACCESS_TOKEN_EXPIRE_MINUTES
    het_han = datetime.datetime.utcnow() + datetime.timedelta(minutes=phut)
    noi_dung = {"sub": ma_tai_khoan, "role": vai_tro, "pv": phien_mat_khau(mat_khau_luu), "exp": het_han}
    if dai:
        noi_dung["gn"] = True  # dấu "ghi nhớ": cấp lại token (đổi mật khẩu) thì giữ nguyên thời hạn dài
    return jwt.encode(noi_dung, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def _loi_401() -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Xác thực thất bại", headers={"WWW-Authenticate": "Bearer"})


def giai_ma_token(token: str) -> dict:
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM], options={"require": ["exp", "sub"]})
    except jwt.PyJWTError:
        raise _loi_401()
    if not isinstance(payload.get("sub"), str) or not payload["sub"]:
        raise _loi_401()
    return payload


def tai_khoan_tu_token(token: str, db: Session) -> TaiKhoan:
    """Trả về tài khoản còn hoạt động ứng với token, nếu không thì lỗi 401."""
    payload = giai_ma_token(token)
    tk = db.get(TaiKhoan, payload["sub"])
    if tk is None or not tk.TrangThai:
        raise _loi_401()
    pv = payload.get("pv")
    if not isinstance(pv, str) or not hmac.compare_digest(pv.encode("utf-8"), phien_mat_khau(tk.MatKhau).encode("utf-8")):
        raise _loi_401()  # mật khẩu đã đổi sau khi cấp token (hoặc token cũ không có dấu vân tay)
    return tk


def lay_tai_khoan_hien_tai(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)) -> TaiKhoan:
    return tai_khoan_tu_token(token, db)


def yeu_cau_vai_tro(*vai_tro_cho_phep: str) -> Callable:
    """Dependency: chỉ cho phép các vai trò nêu tên (ví dụ yeu_cau_vai_tro("ADMIN"))."""
    cho_phep = {v.upper() for v in vai_tro_cho_phep}

    def kiem_tra(tk: TaiKhoan = Depends(lay_tai_khoan_hien_tai)) -> TaiKhoan:
        if (tk.VaiTro or "").strip().upper() not in cho_phep:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Bạn không có quyền thực hiện thao tác này")
        return tk

    return kiem_tra
