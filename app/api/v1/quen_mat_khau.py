"""Quên mật khẩu, CHỈ dành cho bệnh nhân (bác sĩ, nhân viên, quản trị nhờ quản trị đặt lại).
Liên kết đặt lại là một token ký bằng khóa RIÊNG (không dùng được để đăng nhập), hết hạn sau 30 phút, mang dấu vân tay mật khẩu
hiện tại nên đổi mật khẩu xong là hết hiệu lực (dùng một lần) và mọi phiên đăng nhập cũ bị thoát."""
import datetime
import hashlib
import hmac
import html
import logging
import os
import re
import time
from email.message import EmailMessage

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.api.v1.auth import GIOI_HAN_IP_TEN, MAT_KHAU_GOOGLE, _mat_khau_moi
from app.core import thu_dien_tu
from app.core.config import settings
from app.core.database import get_db
from app.core.gioi_han import GioiHan, lay_ip
from app.core.xac_thuc import phien_mat_khau
from app.models.models import BenhNhan, TaiKhoan

log = logging.getLogger(__name__)
router = APIRouter()

PHUT_HIEU_LUC = 30
CHO_TOI_THIEU = 3.0   # giây: trả lời lâu như nhau dù email có tài khoản hay không (gửi thư mất 1-2 giây)
TRA_LOI = "Nếu email này thuộc một tài khoản bệnh nhân, thư hướng dẫn đã được gửi. Hãy kiểm tra cả mục thư rác."
HET_HAN = "Liên kết đặt lại mật khẩu không còn hiệu lực. Hãy yêu cầu liên kết mới."
GIOI_HAN_GUI_IP = GioiHan(toi_da=5, cua_so_giay=15 * 60)
GIOI_HAN_GUI_EMAIL = GioiHan(toi_da=3, cua_so_giay=60 * 60)
GIOI_HAN_DAT_LAI = GioiHan(toi_da=10, cua_so_giay=15 * 60)
_TEN_AN_TOAN = re.compile(r"^[A-Za-z0-9._-]{3,50}$")


def _khoa() -> str:
    return hmac.new(settings.SECRET_KEY.encode("utf-8"), b"dat-lai-mat-khau", hashlib.sha256).hexdigest()


def _dau(tk: TaiKhoan) -> str:
    """Gắn mã với cả mật khẩu lẫn email hiện tại: đổi một trong hai là mã cũ hết hiệu lực."""
    return phien_mat_khau("%s|%s" % (tk.MatKhau, (tk.Email or "").lower()))


def _duoc_dat_lai(db: Session, tk: TaiKhoan) -> bool:
    if tk is None or not tk.TrangThai or (tk.VaiTro or "").strip().upper() != "BENHNHAN" or tk.MatKhau == "!":   # "!" = mật khẩu bị khóa chủ ý
        return False
    bn = db.query(BenhNhan).filter(BenhNhan.MaTaiKhoan == tk.MaTaiKhoan).first()
    return bn is not None and bool(bn.TrangThai)


def _dung_thu(tk: TaiKhoan, lien_ket: str) -> EmailMessage:
    """lien_ket rỗng = tài khoản đăng nhập bằng Google, không có mật khẩu để đặt lại."""
    tieu = "Đặt lại mật khẩu" if lien_ket else "Tài khoản của bạn đăng nhập bằng Google"
    if lien_ket:
        doan = ["Chúng tôi nhận được yêu cầu đặt lại mật khẩu cho tài khoản dùng email này.",
                "Liên kết dưới đây dùng được một lần và hết hạn sau %d phút." % PHUT_HIEU_LUC]
        if _TEN_AN_TOAN.match(tk.TenDangNhap or ""):
            doan.append("Tên đăng nhập của bạn: %s" % tk.TenDangNhap)
    else:
        doan = ['Tài khoản này không dùng mật khẩu. Hãy bấm "Đăng nhập bằng Google" ở trang đăng nhập.']
    chan = "Nếu bạn không yêu cầu, hãy bỏ qua thư này. Mật khẩu của bạn không thay đổi."
    nut = ("Đặt lại mật khẩu", lien_ket[lien_ket.index("/dat-lai-mat-khau.html"):]) if lien_ket else None
    m = EmailMessage()
    m["Subject"], m["To"] = thu_dien_tu._ten_van_ban(tieu), tk.Email
    m.set_content(thu_dien_tu._ten_van_ban("\n\n".join(doan + ([lien_ket] if lien_ket else []) + [chan])))
    than = [html.escape(d) for d in doan]
    if lien_ket:
        than.append('<a href="%s">Mở trang đặt lại mật khẩu</a>' % html.escape(lien_ket, quote=True))
    m.add_alternative(thu_dien_tu._ten_html(thu_dien_tu._khung(tieu, than, nut=nut, chan_html=html.escape(chan))), subtype="html")
    return m


def _gui(db: Session, email: str) -> None:
    tk = (db.query(TaiKhoan).filter(func.lower(TaiKhoan.Email) == email, func.upper(TaiKhoan.VaiTro) == "BENHNHAN")
          .order_by(TaiKhoan.MaTaiKhoan).first())
    # địa chỉ web lấy từ cấu hình máy chủ, KHÔNG lấy từ yêu cầu (tránh bị lừa gửi liên kết tới trang giả)
    web = thu_dien_tu._web() or os.environ.get("FRONTEND_URL", "").strip().rstrip("/")
    if not web or thu_dien_tu._cau_hinh() is None or not _duoc_dat_lai(db, tk):
        return
    lien_ket = ""
    if tk.MatKhau != MAT_KHAU_GOOGLE:
        het = datetime.datetime.utcnow() + datetime.timedelta(minutes=PHUT_HIEU_LUC)
        token = jwt.encode({"sub": tk.MaTaiKhoan, "loai": "dat-lai", "pv": _dau(tk), "exp": het}, _khoa(), algorithm=settings.ALGORITHM)
        lien_ket = "%s/dat-lai-mat-khau.html#ma=%s" % (web, token)   # sau dấu # nên không lọt vào nhật ký máy chủ web
    thu = _dung_thu(tk, lien_ket)
    db.close()   # trả kết nối CSDL trước khi gửi thư (mất vài giây)
    thu_dien_tu.gui_mot(thu)


class QuenReq(BaseModel):
    email: str = Field(min_length=3, max_length=100)


class DatLaiReq(BaseModel):
    token: str = Field(min_length=10, max_length=2000)
    password: str = Field(max_length=200)


@router.post("/forgot-password")
def forgot_password(req: QuenReq, request: Request, db: Session = Depends(get_db)):
    ip = lay_ip(request)
    GIOI_HAN_GUI_IP.chan_neu_vuot(ip)
    GIOI_HAN_GUI_IP.ghi(ip)
    bat_dau, email = time.monotonic(), req.email.strip().lower()
    if not GIOI_HAN_GUI_EMAIL.con_cho(email):
        GIOI_HAN_GUI_EMAIL.ghi(email)
        try:
            _gui(db, email)
        except Exception as e:  # noqa: BLE001 - lỗi gửi thư không được làm lộ email có tài khoản hay không
            log.warning("Không gửi được thư đặt lại mật khẩu (%s)", type(e).__name__)
    db.close()   # không giữ kết nối CSDL trong lúc chờ
    time.sleep(max(0.0, CHO_TOI_THIEU - (time.monotonic() - bat_dau)))
    return {"message": TRA_LOI}


@router.post("/reset-password")
def reset_password(req: DatLaiReq, request: Request, db: Session = Depends(get_db)):
    ip = lay_ip(request)
    GIOI_HAN_DAT_LAI.chan_neu_vuot(ip)
    GIOI_HAN_DAT_LAI.ghi(ip)
    try:
        noi_dung = jwt.decode(req.token, _khoa(), algorithms=[settings.ALGORITHM], options={"require": ["exp", "sub"]})
    except jwt.PyJWTError:
        raise HTTPException(status_code=400, detail=HET_HAN)
    tk = db.query(TaiKhoan).filter(TaiKhoan.MaTaiKhoan == str(noi_dung["sub"])).with_for_update().first()   # khóa dòng: hai lần gửi cùng lúc chỉ một lần được
    if (noi_dung.get("loai") != "dat-lai" or not _duoc_dat_lai(db, tk) or tk.MatKhau == MAT_KHAU_GOOGLE
            or not hmac.compare_digest(str(noi_dung.get("pv", "")).encode("utf-8"), _dau(tk).encode("utf-8"))):
        raise HTTPException(status_code=400, detail=HET_HAN)
    tk.MatKhau = _mat_khau_moi(req.password)
    ten = tk.TenDangNhap
    db.commit()
    GIOI_HAN_IP_TEN.xoa((ip, ten.lower()[:100]))   # vừa gõ sai nhiều lần thì vẫn đăng nhập được ngay
    return {"message": "Đã đổi mật khẩu. Hãy đăng nhập bằng mật khẩu mới.", "username": ten}
