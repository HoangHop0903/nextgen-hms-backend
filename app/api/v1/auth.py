"""Đăng ký, đăng nhập, hồ sơ cá nhân, tải ảnh đại diện."""
import datetime
import os
import re
import secrets
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from google.auth import exceptions as google_loi
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core import thu_dien_tu
from app.core.database import get_db
from app.core.gioi_han import GioiHan, lay_ip
from starlette.concurrency import run_in_threadpool
from app.api.v1.anh_ho_so import VAI_TRO_LOAI, luu_anh
from app.core.security import get_password_hash, kiem_tra_mat_khau, lam_cham_gia, mat_khau_hop_le
MAT_KHAU_GOOGLE = "google_oauth"  # giá trị đánh dấu tài khoản do Google tạo, chưa tự đặt mật khẩu
from app.core.tien_ich import bay_gio_vn, tao_ma
from app.core.xac_thuc import giai_ma_token, tai_khoan_tu_token, tao_token
from app.models.cap_cuu import DoiCuuHo
from app.models.models import BacSi, BenhNhan, NhanVien, TaiKhoan
from app.schemas.schemas import GIOI_TINH, LoginRequest, LoginResponse, SDT as KieuSDT

from fastapi.security import OAuth2PasswordBearer

def _thu_hoi_dong_y_quang_cao(db, ma_tk):
    """Email của tài khoản bị đổi: sự đồng ý nhận thư quảng cáo gắn với ĐỊA CHỈ cũ nên bị thu hồi (chủ địa chỉ mới chưa từng đồng ý). Không commit."""
    db.query(BenhNhan).filter(BenhNhan.MaTaiKhoan == ma_tk).update({"NhanQuangCao": False, "NgayDongYQuangCao": None})
    db.query(TaiKhoan).filter(TaiKhoan.MaTaiKhoan == ma_tk).update({"EmailDaXacMinh": False, "NgayXacMinhEmail": None})   # email mới phải xác minh lại


router = APIRouter()
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login")

_DANG_SDT = re.compile(r"^[0-9]{10,11}$")  # dạng tên đăng nhập dành riêng cho tài khoản tạo khi khách đặt lịch bằng SĐT
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_DUONG_DAN_ANH = re.compile(r"^(https?://[^\s\"'<>\\]+|/uploads/[A-Za-z0-9._-]+)$")

# Đăng nhập sai: tối đa 5 lần / 15 phút theo (IP, tên đăng nhập) và 30 lần / 15 phút theo IP.
# KHÔNG đặt trần theo riêng tên đăng nhập: kẻ xấu sẽ khóa được tài khoản của người khác (từ chối dịch vụ).
GIOI_HAN_IP_TEN = GioiHan(toi_da=5, cua_so_giay=15 * 60)
GIOI_HAN_IP = GioiHan(toi_da=30, cua_so_giay=15 * 60)
GIOI_HAN_DANG_KY = GioiHan(toi_da=10, cua_so_giay=15 * 60)


def _ip(request: Request) -> str:
    return lay_ip(request)


def get_current_user_account(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)) -> TaiKhoan:
    return tai_khoan_tu_token(token, db)


def _mat_khau_moi(mat_khau: str) -> str:
    if not mat_khau_hop_le(mat_khau):
        raise HTTPException(status_code=422, detail="Mật khẩu phải từ 8 ký tự và không quá 72 byte")
    return get_password_hash(mat_khau)


def _kiem_tra_email(email: Optional[str]) -> Optional[str]:
    if email is None or not email.strip():
        return None
    email = email.strip().lower()
    if len(email) > 100 or not _EMAIL.match(email):
        raise HTTPException(status_code=422, detail="Email không hợp lệ")
    return email


def _email_da_dung(db: Session, email: str, tru_ma_tk: Optional[str] = None) -> bool:
    q = db.query(TaiKhoan.MaTaiKhoan).filter(func.lower(TaiKhoan.Email) == email.lower())
    if tru_ma_tk:
        q = q.filter(TaiKhoan.MaTaiKhoan != tru_ma_tk)
    return q.first() is not None


# ------------------------------------------------------------------ Ảnh đại diện
GIOI_HAN_ANH = 2 * 1024 * 1024  # 2MB
THU_MUC_ANH = os.environ.get("UPLOAD_DIR") or ("/tmp/uploads" if os.environ.get("VERCEL") else "uploads")  # Vercel chỉ cho ghi vào /tmp (mất khi hàm khởi động lại)


def _loai_anh(du_lieu: bytes) -> Optional[str]:
    """Nhận dạng theo nội dung (không tin tên tệp hay Content-Type): trả phần mở rộng hoặc None."""
    if du_lieu[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if du_lieu[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if du_lieu[:4] == b"RIFF" and du_lieu[8:12] == b"WEBP":
        return ".webp"
    return None


@router.post("/upload-avatar")
async def upload_avatar(request: Request, file: UploadFile = File(...), tk: TaiKhoan = Depends(get_current_user_account), db: Session = Depends(get_db)):
    du_lieu = await file.read(GIOI_HAN_ANH + 1)
    if len(du_lieu) > GIOI_HAN_ANH:
        raise HTTPException(status_code=413, detail="Ảnh quá lớn (tối đa 2MB)")
    duoi = _loai_anh(du_lieu)
    if not duoi:
        raise HTTPException(status_code=415, detail="Chỉ nhận ảnh JPG, PNG hoặc WEBP")
    if (tk.VaiTro or "").strip().upper() == "CUUHO":
        raise HTTPException(status_code=403, detail="Tài khoản đội cứu hộ không có ảnh đại diện")
    # bác sĩ, nhân viên, bệnh nhân: lưu bền trong CSDL (tối đa 400 KB; trình duyệt tự thu nhỏ); quản trị giữ cách cũ (tệp)
    loai = VAI_TRO_LOAI.get((tk.VaiTro or "").strip().upper())
    ho_so = _ho_so_theo_vai_tro(db, tk) if loai else None
    if ho_so is not None:
        ma = ho_so.MaBacSi if loai == "doctor" else ho_so.MaNhanVien if loai == "staff" else ho_so.MaBenhNhan
        return {"url": await run_in_threadpool(luu_anh, db, loai, ma, du_lieu)}
    os.makedirs(THU_MUC_ANH, exist_ok=True)
    ten = uuid.uuid4().hex + duoi
    with open(os.path.join(THU_MUC_ANH, ten), "wb") as f:
        f.write(du_lieu)
    goc = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/") or str(request.base_url).rstrip("/")
    return {"url": "%s/uploads/%s" % (goc, ten)}


# ------------------------------------------------------------------ Hồ sơ
class UpdateProfileRequest(BaseModel):
    mat_khau: Optional[str] = None
    mat_khau_cu: Optional[str] = None
    email: Optional[str] = None
    ho_ten: Optional[str] = Field(default=None, max_length=100)
    sdt: Optional[KieuSDT] = None
    anh_dai_dien: Optional[str] = Field(default=None, max_length=255)

    @field_validator("anh_dai_dien")
    @classmethod
    def anh_hop_le(cls, v):
        if v and not _DUONG_DAN_ANH.match(v):
            raise ValueError("Đường dẫn ảnh phải bắt đầu bằng http://, https:// hoặc /uploads/")
        return v


class _HoSoDoi:
    """Đội cứu hộ dùng chung trang tài khoản: họ tên = tên đội, SĐT = SĐT đội; không có ảnh đại diện."""
    def __init__(self, d):
        self._d = d
    def _dat_ten(self, v):
        v = " ".join((v or "").split())[:100]
        if v and all(ord(c) >= 32 and not 0xD800 <= ord(c) <= 0xDFFF for c in v):   # tên rỗng / ký tự điều khiển: bỏ qua, không làm hỏng ràng buộc CSDL
            self._d.TenDoi = v
    HoTen = property(lambda s: s._d.TenDoi, _dat_ten)
    SDT = property(lambda s: s._d.SDT, lambda s, v: setattr(s._d, "SDT", v))
    AnhDaiDien = property(lambda s: None, lambda s, v: None)


def _ho_so_theo_vai_tro(db: Session, tk: TaiKhoan):
    vai = (tk.VaiTro or "").upper()
    if vai == "CUUHO":
        d = db.query(DoiCuuHo).filter(DoiCuuHo.MaTaiKhoan == tk.MaTaiKhoan).first()
        return _HoSoDoi(d) if d else None
    if vai == "BENHNHAN":
        return db.query(BenhNhan).filter(BenhNhan.MaTaiKhoan == tk.MaTaiKhoan).first()
    if vai == "BACSI":
        return db.query(BacSi).filter(BacSi.MaTaiKhoan == tk.MaTaiKhoan).first()
    if vai == "NHANVIEN":
        return db.query(NhanVien).filter(NhanVien.MaTaiKhoan == tk.MaTaiKhoan).first()
    return None


@router.put("/profile")
def update_profile(req: UpdateProfileRequest, request: Request, db: Session = Depends(get_db), current_user: TaiKhoan = Depends(get_current_user_account),
                   token_hien_tai: str = Depends(oauth2_scheme)):
    token_moi, email = None, None
    if req.email:
        email = _kiem_tra_email(req.email)
    doi_email = bool(email) and (current_user.Email or "").lower() != email
    if req.mat_khau or doi_email:
        # Tài khoản Google: không đặt mật khẩu, không đổi email (email là thứ Google dùng để nhận ra hồ sơ).
        if current_user.MatKhau == MAT_KHAU_GOOGLE:
            raise HTTPException(status_code=400, detail="Tài khoản đăng nhập bằng Google không đổi được email hay đặt mật khẩu")
        # Đổi email cũng phải có mật khẩu: email nhận được liên kết "quên mật khẩu", ai đổi được email là chiếm được tài khoản.
        khoa = (_ip(request), "doi-mk:" + current_user.MaTaiKhoan)
        GIOI_HAN_IP_TEN.chan_neu_vuot(khoa)
        dung, _ = kiem_tra_mat_khau(req.mat_khau_cu or "", current_user.MatKhau)
        if not dung:
            GIOI_HAN_IP_TEN.ghi(khoa)
            raise HTTPException(status_code=400, detail="Mật khẩu hiện tại không đúng")
        GIOI_HAN_IP_TEN.xoa(khoa)
    if doi_email and _email_da_dung(db, email, current_user.MaTaiKhoan):
        raise HTTPException(status_code=400, detail="Email đã được sử dụng bởi người khác")
    if req.mat_khau:
        current_user.MatKhau = _mat_khau_moi(req.mat_khau)
        ghi_nho = giai_ma_token(token_hien_tai).get("gn") is True  # phiên đang "ghi nhớ" thì token mới cũng vậy
        token_moi = tao_token(current_user.MaTaiKhoan, current_user.VaiTro, current_user.MatKhau, ghi_nho)  # token cũ hết hiệu lực
    if doi_email:
        _thu_hoi_dong_y_quang_cao(db, current_user.MaTaiKhoan)   # đổi địa chỉ thì sự đồng ý nhận thư quảng cáo của địa chỉ cũ không còn hiệu lực
        current_user.Email = email
    if req.ho_ten or req.sdt or req.anh_dai_dien:
        ho_so = _ho_so_theo_vai_tro(db, current_user)
        if ho_so is not None:
            if req.ho_ten:
                ho_so.HoTen = req.ho_ten.strip()
            if req.sdt:
                ho_so.SDT = req.sdt
            if req.anh_dai_dien:
                ho_so.AnhDaiDien = req.anh_dai_dien
    db.commit()
    kq = {"message": "Cập nhật hồ sơ thành công"}
    if token_moi:
        kq["access_token"] = token_moi  # phiên hiện tại tiếp tục bằng token này; mọi token cũ bị thu hồi
    return kq


@router.get("/me")
def get_my_info(db: Session = Depends(get_db), current_user: TaiKhoan = Depends(get_current_user_account)):
    info = {"MaTaiKhoan": current_user.MaTaiKhoan, "TenDangNhap": current_user.TenDangNhap,
            "Email": current_user.Email, "VaiTro": current_user.VaiTro, "HoTen": ""}
    ho_so = _ho_so_theo_vai_tro(db, current_user)
    if ho_so is not None:
        info["HoTen"] = ho_so.HoTen
    elif (current_user.VaiTro or "").upper() == "ADMIN":
        info["HoTen"] = "Admin"
    return info


# ------------------------------------------------------------------ Đăng nhập
@router.post("/login", response_model=LoginResponse)
def login(login_data: LoginRequest, request: Request, db: Session = Depends(get_db)):
    ten = (login_data.username or "").strip()
    khoa_ip = (_ip(request), ten.lower()[:100])
    GIOI_HAN_IP_TEN.chan_neu_vuot(khoa_ip)
    GIOI_HAN_IP.chan_neu_vuot(_ip(request))

    user = db.query(TaiKhoan).filter(TaiKhoan.TenDangNhap == ten).first()
    dung, can_bam_lai = (False, False)
    if user is not None:
        dung, can_bam_lai = kiem_tra_mat_khau(login_data.password or "", user.MatKhau)
    else:
        lam_cham_gia()
    if not dung:
        GIOI_HAN_IP_TEN.ghi(khoa_ip)
        GIOI_HAN_IP.ghi(_ip(request))
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Tên đăng nhập hoặc mật khẩu không đúng")
    if not user.TrangThai:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Tài khoản đã bị khoá")

    GIOI_HAN_IP_TEN.xoa(khoa_ip)
    if can_bam_lai:  # mật khẩu cũ dạng văn bản thô: băm ngay sau khi đăng nhập đúng
        try:
            user.MatKhau = get_password_hash(login_data.password)
            db.commit()
        except ValueError:
            db.rollback()  # mật khẩu cũ quá dài để băm: vẫn cho đăng nhập, giữ nguyên
    return LoginResponse(access_token=tao_token(user.MaTaiKhoan, user.VaiTro, user.MatKhau, login_data.remember), token_type="bearer",
                         role=user.VaiTro, ma_tai_khoan=user.MaTaiKhoan)


# ------------------------------------------------------------------ Đăng ký
class RegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=50)
    password: str
    email: str
    full_name: str = Field(min_length=1, max_length=100)
    phone: KieuSDT
    gender: str
    dob: datetime.date

    @field_validator("username")
    @classmethod
    def ten_dang_nhap(cls, v):
        if _DANG_SDT.match(v.strip()):
            raise ValueError("Tên đăng nhập không được chỉ gồm 10-11 chữ số (dành cho tài khoản đặt lịch bằng số điện thoại)")
        return v

    @field_validator("gender")
    @classmethod
    def gioi_tinh(cls, v):
        if v not in GIOI_TINH:
            raise ValueError("Giới tính phải là Nam, Nữ hoặc Khác")
        return v

    @field_validator("dob")
    @classmethod
    def ngay_sinh(cls, v):
        if v > bay_gio_vn().date():
            raise ValueError("Ngày sinh không được ở tương lai")
        return v


@router.post("/register")
def register(req: RegisterRequest, request: Request, db: Session = Depends(get_db)):
    GIOI_HAN_DANG_KY.chan_neu_vuot(_ip(request))
    GIOI_HAN_DANG_KY.ghi(_ip(request))
    ten = req.username.strip()
    email = _kiem_tra_email(req.email)
    if not email:
        raise HTTPException(status_code=422, detail="Vui lòng nhập email để nhận thư xác nhận và thông báo")
    if db.query(TaiKhoan).filter(TaiKhoan.TenDangNhap == ten).first():
        raise HTTPException(status_code=400, detail="Tên đăng nhập đã tồn tại")
    if email and _email_da_dung(db, email):
        raise HTTPException(status_code=400, detail="Email đã được sử dụng")
    mat_khau_bam = _mat_khau_moi(req.password)

    ma_tk, ma_bn = tao_ma("TK"), tao_ma("BN")
    db.add(TaiKhoan(MaTaiKhoan=ma_tk, TenDangNhap=ten, MatKhau=mat_khau_bam, Email=email, VaiTro="BENHNHAN", TrangThai=True))
    db.flush()
    db.add(BenhNhan(MaBenhNhan=ma_bn, MaTaiKhoan=ma_tk, HoTen=req.full_name.strip(), NgaySinh=req.dob,
                    GioiTinh=req.gender, SDT=req.phone, TrangThai=True))
    db.commit()
    thu_dien_tu.gui_chao_mung(email)   # sau commit; lỗi gửi thư không ảnh hưởng đăng ký
    return {"message": "Đăng ký thành công", "username": ten}


# ------------------------------------------------------------------ Google
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "")


class GoogleLoginRequest(BaseModel):
    token: str
    # Chỉ cần khi email Google chưa có tài khoản: hồ sơ bệnh nhân v2 bắt buộc có ngày sinh và số điện thoại thật.
    phone: Optional[KieuSDT] = None
    dob: Optional[datetime.date] = None
    gender: Optional[str] = None


@router.get("/google-config")
def google_config():
    """Mã ứng dụng Google (công khai, không phải bí mật) để trang đăng nhập dựng nút; rỗng thì trang không hiện nút."""
    return {"client_id": os.environ.get("GOOGLE_CLIENT_ID", "").strip()}


@router.post("/google-login")
def google_login(req: GoogleLoginRequest, db: Session = Depends(get_db)):
    client_id = (os.environ.get("GOOGLE_CLIENT_ID", "") or GOOGLE_CLIENT_ID).strip()
    if not client_id:
        raise HTTPException(status_code=503, detail="Chức năng đăng nhập Google chưa được cấu hình. Vui lòng liên hệ quản trị viên.")
    try:
        idinfo = id_token.verify_oauth2_token(req.token, google_requests.Request(), client_id, clock_skew_in_seconds=10)
    except google_loi.TransportError:
        raise HTTPException(status_code=503, detail="Chưa liên lạc được với Google, vui lòng thử lại")
    except (ValueError, google_loi.GoogleAuthError):
        raise HTTPException(status_code=401, detail="Token Google không hợp lệ")
    if idinfo.get("email_verified") is not True or not idinfo.get("email"):
        raise HTTPException(status_code=401, detail="Email Google chưa được xác minh")
    email = idinfo["email"].strip().lower()
    name = (idinfo.get("name") or "Google User")[:100]

    user = db.query(TaiKhoan).filter(func.lower(TaiKhoan.Email) == email).first()
    if not user:
        if not (req.phone and req.dob and req.gender in GIOI_TINH):
            raise HTTPException(status_code=428, detail="Cần bổ sung số điện thoại, ngày sinh và giới tính để tạo hồ sơ bệnh nhân (gửi kèm phone, dob, gender)")
        if req.dob > bay_gio_vn().date():
            raise HTTPException(status_code=422, detail="Ngày sinh không được ở tương lai")
        ten = re.sub(r"[^A-Za-z0-9._-]", "", email.split("@")[0])[:40] or "user"
        if _DANG_SDT.match(ten) or db.query(TaiKhoan.MaTaiKhoan).filter(TaiKhoan.TenDangNhap == ten).first():
            ten = "%s.%s" % (ten[:40], secrets.token_hex(3))
        ma_tk, ma_bn = tao_ma("TK"), tao_ma("BN")
        # MatKhau = 'google_oauth': không đăng nhập bằng mật khẩu được; chỉ vào bằng Google (hoặc sau khi tự đặt mật khẩu qua hồ sơ).
        user = TaiKhoan(MaTaiKhoan=ma_tk, TenDangNhap=ten, MatKhau=MAT_KHAU_GOOGLE,
                        Email=email, VaiTro="BENHNHAN", TrangThai=True, EmailDaXacMinh=True, NgayXacMinhEmail=bay_gio_vn())   # Google đã xác minh email này
        db.add(user)
        db.flush()
        pic = idinfo.get("picture") or None
        db.add(BenhNhan(MaBenhNhan=ma_bn, MaTaiKhoan=ma_tk, HoTen=name, NgaySinh=req.dob, GioiTinh=req.gender, SDT=req.phone,
                        AnhDaiDien=pic if pic and len(pic) <= 255 else None, TrangThai=True))
        db.commit()
        thu_dien_tu.gui_chao_mung(email)   # tài khoản mới tạo bằng Google

    if user.MatKhau != MAT_KHAU_GOOGLE:
        # Email Google trùng tài khoản đăng ký bằng mật khẩu: không tự gộp, tránh chiếm tài khoản qua email.
        raise HTTPException(status_code=409, detail="Email này đã có tài khoản đăng ký bằng mật khẩu, hãy đăng nhập bằng mật khẩu")
    if not user.EmailDaXacMinh:   # email bị đổi sau khi tạo (ví dụ quản trị sửa): chưa chắc còn là người này
        raise HTTPException(status_code=409, detail="Email của tài khoản này chưa được xác nhận, vui lòng liên hệ bệnh viện")
    if not user.TrangThai:
        raise HTTPException(status_code=403, detail="Tài khoản đã bị khoá")
    if (user.VaiTro or "").strip().upper() != "BENHNHAN":
        raise HTTPException(status_code=403, detail="Tài khoản này không được đăng nhập bằng Google")
    return LoginResponse(access_token=tao_token(user.MaTaiKhoan, user.VaiTro, user.MatKhau), token_type="bearer",
                         role=user.VaiTro, ma_tai_khoan=user.MaTaiKhoan)
