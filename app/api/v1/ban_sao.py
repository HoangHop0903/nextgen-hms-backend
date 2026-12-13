"""Xác minh email và gửi BẢN SAO phiếu khám + toa thuốc về email (PDF mã hóa, mật khẩu là ngày sinh).

  benh_nhan (/patient)  : GET /email/status, POST /email/verify-request (gửi thư xác minh), POST /records/{ma_phieu_kham}/email (gửi bản sao)
  cong_khai (/public)   : GET/POST /email/verify (GET chỉ hiện nút, POST mới xác minh: máy quét liên kết của hộp thư không xác minh hộ)

An toàn dữ liệu y tế: chỉ gửi tới email ĐÃ XÁC MINH của tài khoản đang hoạt động; chỉ lượt khám của CHÍNH bệnh nhân; thân thư không có bệnh án (nội dung nằm trong PDF mã hóa AES-256);
đổi email thì phải xác minh lại; giới hạn tần suất; nhật ký không lưu nội dung hay địa chỉ."""
import base64
import datetime
import hashlib
import hmac
import html as html_lib
import os
import time
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.api.v1.patient_portal import get_current_patient
from app.core import ban_sao_pdf, thu_dien_tu
from app.core.config import settings
from app.core.database import get_db
from app.core.gioi_han import GioiHan, lay_ip
from app.core.ho_so import lich_su_kham
from app.core.tien_ich import bay_gio_vn, tao_ma
from app.models.ban_sao import NhatKyGuiBanSao
from app.models.models import BenhNhan, TaiKhoan

benh_nhan = APIRouter()
cong_khai = APIRouter()

HAN_XAC_MINH_GIAY = 48 * 3600
TOI_DA_MOI_GIO = 5
TOI_DA_MOI_LUOT_NGAY = 3
GIOI_HAN_YEU_CAU = GioiHan(toi_da=3, cua_so_giay=60 * 60)        # thư xác minh, theo tài khoản
GIOI_HAN_GUI = GioiHan(toi_da=10, cua_so_giay=60 * 60)           # nút gửi bản sao, theo bệnh nhân (ngoài nhật ký trong CSDL)
GIOI_HAN_XM_IP = GioiHan(toi_da=30, cua_so_giay=10 * 60)         # chỉ tính khi mã sai


# ---------------------------------------------------------------- mã xác minh (ký, gắn với đúng địa chỉ email)
def _ky(chuoi: str) -> str:
    return hmac.new(settings.SECRET_KEY.encode("utf-8"), ("xm-email:" + chuoi).encode("utf-8"), hashlib.sha256).hexdigest()[:32]


def tao_ma_xac_minh(ma_tk: str, email: str, het_han: Optional[int] = None) -> str:
    het_han = het_han or int(time.time()) + HAN_XAC_MINH_GIAY
    noi_dung = "%s|%s|%d" % (ma_tk, email.strip().lower(), het_han)
    return "%s.%s" % (base64.urlsafe_b64encode(noi_dung.encode("utf-8")).decode("ascii").rstrip("="), _ky(noi_dung))


def doc_ma_xac_minh(t: str):
    """Trả (ma_tk, email, het_han) nếu mã đúng chữ ký và chưa hết hạn, ngược lại None."""
    try:
        b, _, ky = (t or "").partition(".")
        if not b or not ky or len(t) > 400:
            return None
        noi_dung = base64.urlsafe_b64decode(b + "=" * (-len(b) % 4)).decode("utf-8")
        if not hmac.compare_digest(ky, _ky(noi_dung)):
            return None
        ma_tk, email, het = noi_dung.split("|")
        if int(het) < time.time():
            return None
        return ma_tk, email, int(het)
    except Exception:  # noqa: BLE001
        return None


def _che_email(e: str) -> str:
    u, _, d = e.partition("@")
    return (u[:2] + "***@" + d) if u else e


def _tk(db: Session, patient: BenhNhan) -> TaiKhoan:
    tk = db.query(TaiKhoan).filter(TaiKhoan.MaTaiKhoan == patient.MaTaiKhoan).first() if patient.MaTaiKhoan else None
    if not tk or not tk.TrangThai:
        raise HTTPException(status_code=403, detail="Tài khoản không hoạt động")
    return tk


def _email_hop_le(tk: TaiKhoan) -> Optional[str]:
    e = (tk.Email or "").strip()
    return e if thu_dien_tu._EMAIL.match(e) else None


# ---------------------------------------------------------------- bệnh nhân
@benh_nhan.get("/email/status")
def trang_thai_email(patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    tk = _tk(db, patient)
    e = _email_hop_le(tk)
    return {"coEmail": bool(e), "email": _che_email(e) if e else None, "daXacMinh": bool(e and tk.EmailDaXacMinh)}


@benh_nhan.post("/email/verify-request")
def yeu_cau_xac_minh(request: Request, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    tk = _tk(db, patient)
    GIOI_HAN_YEU_CAU.chan_neu_vuot(tk.MaTaiKhoan)
    GIOI_HAN_YEU_CAU.ghi(tk.MaTaiKhoan)
    e = _email_hop_le(tk)
    if not e:
        raise HTTPException(status_code=422, detail="Tài khoản chưa có email hợp lệ. Vui lòng cập nhật email trong mục Tài khoản trước.")
    if tk.EmailDaXacMinh:
        return {"message": "Email đã được xác minh", "daXacMinh": True}
    if thu_dien_tu._cau_hinh() is None:
        raise HTTPException(status_code=503, detail="Hệ thống chưa cấu hình gửi email")
    goc = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/") or str(request.base_url).rstrip("/")
    lk = "%s/api/v1/public/email/verify?t=%s" % (goc, tao_ma_xac_minh(tk.MaTaiKhoan, e))
    if not thu_dien_tu.gui_mot(thu_dien_tu.dung_thu_xac_minh(e, patient.HoTen, lk)):
        raise HTTPException(status_code=502, detail="Không gửi được thư xác minh, vui lòng thử lại sau")
    return {"message": "Đã gửi thư xác minh tới " + _che_email(e), "daXacMinh": False}


@benh_nhan.post("/records/{ma_phieu_kham}/email")
def gui_ban_sao(ma_phieu_kham: str, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    tk = _tk(db, patient)
    GIOI_HAN_GUI.chan_neu_vuot(patient.MaBenhNhan)
    GIOI_HAN_GUI.ghi(patient.MaBenhNhan)
    e = _email_hop_le(tk)
    if not e:
        raise HTTPException(status_code=422, detail="Tài khoản chưa có email hợp lệ")
    if not tk.EmailDaXacMinh:
        raise HTTPException(status_code=403, detail="Cần xác minh email trước khi nhận bản sao bệnh án. Vào Hồ sơ y tế, mục Email, bấm Gửi thư xác minh.")
    if thu_dien_tu._cau_hinh() is None:
        raise HTTPException(status_code=503, detail="Hệ thống chưa cấu hình gửi email")
    # tần suất theo nhật ký trong CSDL (bền, không phụ thuộc tiến trình)
    now = bay_gio_vn()
    gan = db.query(func.count()).select_from(NhatKyGuiBanSao).filter(NhatKyGuiBanSao.MaBenhNhan == patient.MaBenhNhan, NhatKyGuiBanSao.NgayGui >= now - datetime.timedelta(hours=1)).scalar() or 0
    if gan >= TOI_DA_MOI_GIO:
        raise HTTPException(status_code=429, detail="Bạn đã gửi quá nhiều bản sao trong 1 giờ, vui lòng thử lại sau")
    ma = (ma_phieu_kham or "").strip()
    # chỉ lượt khám của CHÍNH bệnh nhân này (lich_su_kham lọc theo mã bệnh nhân)
    pk = next((p for p in lich_su_kham(db, patient.MaBenhNhan) if p["MaPhieuKham"] == ma), None)
    if pk is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy phiếu khám")
    cung = db.query(func.count()).select_from(NhatKyGuiBanSao).filter(NhatKyGuiBanSao.MaBenhNhan == patient.MaBenhNhan, NhatKyGuiBanSao.MaPhieuKham == ma,
                                                                      NhatKyGuiBanSao.NgayGui >= now - datetime.timedelta(days=1)).scalar() or 0
    if cung >= TOI_DA_MOI_LUOT_NGAY:
        raise HTTPException(status_code=429, detail="Phiếu khám này đã được gửi nhiều lần hôm nay, vui lòng thử lại vào ngày mai")
    if not patient.NgaySinh:
        raise HTTPException(status_code=422, detail="Hồ sơ chưa có ngày sinh để đặt mật khẩu cho tệp")
    pdf = ban_sao_pdf.tao_pdf(patient, pk, pk.get("DonThuoc") or [], pk.get("BacSiKham") or "", ban_sao_pdf.mat_khau_tu_ngay_sinh(patient.NgaySinh))
    ngay = pk["NgayKham"].strftime("%d/%m/%Y") if pk.get("NgayKham") else "—"
    ok = thu_dien_tu.gui_mot(thu_dien_tu.dung_thu_ban_sao(e, ngay, pdf, "ban-sao-phieu-kham-%s.pdf" % (pk["NgayKham"].strftime("%Y%m%d") if pk.get("NgayKham") else ma)))
    db.add(NhatKyGuiBanSao(MaNhatKy=tao_ma("BS"), MaBenhNhan=patient.MaBenhNhan, MaPhieuKham=ma, NgayGui=now, TrangThai="DaGui" if ok else "Loi"))
    db.commit()
    if not ok:
        raise HTTPException(status_code=502, detail="Không gửi được email, vui lòng thử lại sau")
    return {"message": "Đã gửi bản sao tới " + _che_email(e) + ". Mật khẩu mở tệp là ngày sinh của bạn (ngày-tháng-năm, 8 chữ số)."}


# ---------------------------------------------------------------- công khai: xác minh
def _trang(tieu: str, than: str) -> HTMLResponse:
    h = ('<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">'
         '<title>%s</title><body style="font-family:Arial,sans-serif;background:#f3f5fb;margin:0;display:grid;place-items:center;min-height:100vh">'
         '<main style="background:#fff;max-width:420px;margin:1rem;padding:2rem;border-radius:16px;box-shadow:0 8px 30px rgba(17,28,63,.12);color:#0a1a2c">'
         '<h1 style="font-size:1.25rem;margin:0 0 1rem">%s</h1>%s</main></body></html>' % (html_lib.escape(tieu), html_lib.escape(tieu), than))
    return HTMLResponse(h, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@cong_khai.get("/email/verify")
def xac_minh_hien(request: Request, t: str = Query("", max_length=400)):
    if not doc_ma_xac_minh(t):
        GIOI_HAN_XM_IP.chan_neu_vuot(lay_ip(request))
        GIOI_HAN_XM_IP.ghi(lay_ip(request))
        return _trang("Liên kết không hợp lệ hoặc đã hết hạn", "<p>Vui lòng đăng nhập, vào Hồ sơ y tế và bấm gửi lại thư xác minh.</p>")
    return _trang("Xác minh địa chỉ email", '<p>Bấm nút dưới đây để xác nhận địa chỉ email này thuộc về bạn.</p>'
                  '<form method="post" action=""><button style="background:#2f5bff;color:#fff;border:0;border-radius:10px;padding:.7rem 1.3rem;font-size:1rem;font-weight:700;cursor:pointer">Xác nhận</button></form>')


@cong_khai.post("/email/verify")
def xac_minh_lam(request: Request, t: str = Query("", max_length=400), db: Session = Depends(get_db)):
    d = doc_ma_xac_minh(t)
    if not d:
        GIOI_HAN_XM_IP.chan_neu_vuot(lay_ip(request))
        GIOI_HAN_XM_IP.ghi(lay_ip(request))
        return _trang("Liên kết không hợp lệ hoặc đã hết hạn", "<p>Vui lòng đăng nhập, vào Hồ sơ y tế và bấm gửi lại thư xác minh.</p>")
    ma_tk, email, _ = d
    tk = db.query(TaiKhoan).filter(TaiKhoan.MaTaiKhoan == ma_tk).with_for_update().first()
    # chỉ xác minh nếu email hiện tại của tài khoản CÒN ĐÚNG là địa chỉ trong mã (đổi email sau khi gửi thư thì mã vô hiệu)
    if not tk or not tk.TrangThai or (tk.Email or "").strip().lower() != email:
        return _trang("Liên kết không còn hiệu lực", "<p>Địa chỉ email của tài khoản đã thay đổi. Vui lòng yêu cầu thư xác minh mới.</p>")
    if not tk.EmailDaXacMinh:
        tk.EmailDaXacMinh, tk.NgayXacMinhEmail = True, bay_gio_vn()
        db.commit()
    return _trang("Đã xác minh email", "<p>Cảm ơn bạn. Bây giờ bạn có thể nhận bản sao phiếu khám và toa thuốc qua email này.</p>")
