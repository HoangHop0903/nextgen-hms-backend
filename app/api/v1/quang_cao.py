"""Thư quảng cáo gửi cho khách hàng (chỉ khi KHÔNG vi phạm quy định chống thư rác: có đồng ý trước, nêu rõ người gửi, hủy nhận dễ dàng).

  benh_nhan (/patient)     : xem và bật/tắt việc nhận thư quảng cáo của chính mình
  cong_khai (/public)      : trang xác nhận hủy nhận (GET hiện nút, POST thực hiện) và hủy một chạm từ ứng dụng thư; mã hủy ký bằng SECRET_KEY, không đoán được
  quan_tri  (/admin/campaigns, chỉ ADMIN): soạn chiến dịch, gửi thử cho chính mình, chốt danh sách người nhận, gửi từng lô, dừng, xóa nháp

Quy tắc: chỉ người ĐÃ đồng ý và có email hợp lệ; kiểm lại sự đồng ý NGAY TRƯỚC khi gửi từng lô; không ai nhận trùng một chiến dịch; trần số thư mỗi ngày để không vượt hạn mức Gmail."""
import datetime
import hashlib
import hmac
import html as html_lib
import os
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from app.api.v1.patient_portal import get_current_patient
from app.core import thu_dien_tu, thuong_hieu
from app.core.config import settings
from app.core.database import get_db
from app.core.gioi_han import GioiHan, lay_ip
from app.core.tien_ich import bay_gio_vn, tao_ma
from app.core.xac_thuc import yeu_cau_vai_tro
from app.models.models import BenhNhan, TaiKhoan
from app.models.quang_cao import ChienDichQuangCao, NhatKyQuangCao

benh_nhan = APIRouter()
cong_khai = APIRouter()
quan_tri = APIRouter()

TRAN_MOI_NGAY = 400          # Gmail thường cho ~500 thư/ngày; chừa chỗ cho thư xác nhận đặt lịch
LO_TOI_DA = 10               # số thư mỗi lần gọi gửi lô (hàm serverless có giới hạn thời gian)
GIOI_HAN_HUY_IP = GioiHan(toi_da=30, cua_so_giay=10 * 60)
GIOI_HAN_BAT_TAT = GioiHan(toi_da=20, cua_so_giay=10 * 60)
GIOI_HAN_LO = GioiHan(toi_da=120, cua_so_giay=10 * 60)
GIOI_HAN_THU = GioiHan(toi_da=10, cua_so_giay=10 * 60)


# ---------------------------------------------------------------- mã hủy nhận (ký, không cần lưu)
def _ky(ma_bn: str) -> str:
    return hmac.new(settings.SECRET_KEY.encode("utf-8"), ("huy-qc:" + ma_bn).encode("utf-8"), hashlib.sha256).hexdigest()[:32]


def tao_ma_huy(ma_bn: str) -> str:
    return "%s.%s" % (ma_bn, _ky(ma_bn))


def kiem_ma_huy(t: str) -> Optional[str]:
    ma, _, ky = (t or "").partition(".")
    if not ma or len(ma) > 10 or not ky or not hmac.compare_digest(ky, _ky(ma)):
        return None
    return ma


def lien_ket_huy(request: Request, ma_bn: str) -> str:
    goc = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/") or str(request.base_url).rstrip("/")
    return "%s/api/v1/public/email/unsubscribe?t=%s" % (goc, tao_ma_huy(ma_bn))


def _email_hop_le(db: Session, ma_tk: Optional[str]) -> Optional[str]:
    """Email hợp lệ của tài khoản ĐANG HOẠT ĐỘNG (tài khoản bị khóa không nhận thư)."""
    if not ma_tk:
        return None
    row = db.query(TaiKhoan.Email, TaiKhoan.TrangThai).filter(TaiKhoan.MaTaiKhoan == ma_tk).first()
    if not row or not row[1]:
        return None
    e = (row[0] or "").strip()
    return e if thu_dien_tu._EMAIL.match(e) else None


def _che_email(e: str) -> str:
    u, _, d = e.partition("@")
    return (u[:2] + "***@" + d) if u else e


# ---------------------------------------------------------------- bệnh nhân
class DongYReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dongY: bool


@benh_nhan.get("/marketing")
def xem_dong_y(patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    e = _email_hop_le(db, patient.MaTaiKhoan)
    return {"dongY": bool(patient.NhanQuangCao), "coEmail": bool(e), "email": _che_email(e) if e else None,
            "ngayDongY": patient.NgayDongYQuangCao}


@benh_nhan.put("/marketing")
def doi_dong_y(req: DongYReq, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    GIOI_HAN_BAT_TAT.chan_neu_vuot(patient.MaBenhNhan)
    GIOI_HAN_BAT_TAT.ghi(patient.MaBenhNhan)
    if req.dongY and not _email_hop_le(db, patient.MaTaiKhoan):
        raise HTTPException(status_code=422, detail="Tài khoản chưa có email hợp lệ. Vui lòng cập nhật email trong mục Tài khoản trước.")
    patient.NhanQuangCao = req.dongY
    patient.NgayDongYQuangCao = bay_gio_vn() if req.dongY else None
    db.commit()
    return {"dongY": req.dongY}


# ---------------------------------------------------------------- công khai: hủy nhận
def _trang(tieu: str, than: str) -> HTMLResponse:
    h = ('<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">'
         '<title>%s</title><body style="font-family:Arial,sans-serif;background:#f3f5fb;margin:0;display:grid;place-items:center;min-height:100vh">'
         '<main style="background:#fff;max-width:420px;margin:1rem;padding:2rem;border-radius:16px;box-shadow:0 8px 30px rgba(17,28,63,.12);color:#0a1a2c">'
         '<h1 style="font-size:1.25rem;margin:0 0 1rem">%s</h1>%s</main></body></html>' % (html_lib.escape(tieu), html_lib.escape(tieu), than))
    return HTMLResponse(h, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@cong_khai.get("/email/unsubscribe")
def huy_nhan_hien(request: Request, t: str = Query("", max_length=60)):
    if not kiem_ma_huy(t):
        GIOI_HAN_HUY_IP.chan_neu_vuot(lay_ip(request))   # chỉ giới hạn khi mã SAI (dò mã); hủy hợp lệ không bị chặn vì ứng dụng thư gọi từ vài IP dùng chung
        GIOI_HAN_HUY_IP.ghi(lay_ip(request))
        return _trang("Liên kết không hợp lệ", "<p>Liên kết hủy nhận không đúng hoặc đã bị cắt bớt. Bạn có thể tắt việc nhận thư trong mục Hồ sơ y tế khi đăng nhập.</p>")
    return _trang("Hủy nhận thư quảng cáo",
                  ('<p>Bạn sẽ không nhận thư quảng cáo của NextGen HMS nữa. Thư xác nhận lịch khám và hóa đơn vẫn được gửi bình thường.</p>'
                   '<form method="post" action=""><button style="background:#2f5bff;color:#fff;border:0;border-radius:10px;padding:.7rem 1.3rem;font-size:1rem;font-weight:700;cursor:pointer">Xác nhận hủy nhận</button></form>'
                   ).replace("NextGen HMS", html_lib.escape(thuong_hieu.ten())))


@cong_khai.post("/email/unsubscribe")
def huy_nhan_lam(request: Request, t: str = Query("", max_length=60), db: Session = Depends(get_db)):
    ma = kiem_ma_huy(t)
    if not ma:
        GIOI_HAN_HUY_IP.chan_neu_vuot(lay_ip(request))
        GIOI_HAN_HUY_IP.ghi(lay_ip(request))
        return _trang("Liên kết không hợp lệ", "<p>Liên kết hủy nhận không đúng.</p>")
    bn = db.query(BenhNhan).filter(BenhNhan.MaBenhNhan == ma).first()
    if bn and bn.NhanQuangCao:
        bn.NhanQuangCao = False
        bn.NgayDongYQuangCao = None
        db.commit()
    return _trang("Đã hủy nhận thư quảng cáo", "<p>Bạn sẽ không nhận thêm thư quảng cáo. Nếu đổi ý, hãy bật lại trong mục Hồ sơ y tế khi đăng nhập.</p>")


# ---------------------------------------------------------------- quản trị
class SoanReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    TieuDe: str = Field(min_length=5, max_length=120)
    NoiDung: str = Field(min_length=20, max_length=5000)


def _dong(c: ChienDichQuangCao, dem: dict) -> dict:
    return {"ma": c.MaChienDich, "tieuDe": c.TieuDe, "noiDung": c.NoiDung, "trangThai": c.TrangThai, "ngayTao": c.NgayTao, "ngayBatDau": c.NgayBatDauGui,
            "tong": sum(dem.values()), "choGui": dem.get("ChoGui", 0), "daGui": dem.get("DaGui", 0), "loi": dem.get("Loi", 0), "boQua": dem.get("BoQua", 0)}


def _dem(db: Session, ma: str) -> dict:
    return dict(db.query(NhatKyQuangCao.TrangThai, func.count()).filter(NhatKyQuangCao.MaChienDich == ma).group_by(NhatKyQuangCao.TrangThai).all())


def _lay(db: Session, ma: str) -> ChienDichQuangCao:
    c = db.query(ChienDichQuangCao).filter(ChienDichQuangCao.MaChienDich == ma.strip()).first() if ma.strip().isalnum() and len(ma) <= 10 else None
    if not c:
        raise HTTPException(status_code=404, detail="Không tìm thấy chiến dịch")
    return c


def _da_gui_hom_nay(db: Session) -> int:
    """Số thư đã gửi (và đang gửi) hôm nay: thư quảng cáo + thư nhắc hẹn. Cùng một hạn mức Gmail nên tính chung."""
    dau = bay_gio_vn().replace(hour=0, minute=0, second=0, microsecond=0)
    qc = db.query(func.count()).select_from(NhatKyQuangCao).filter(NhatKyQuangCao.TrangThai == "DaGui", NhatKyQuangCao.NgayGui >= dau).scalar() or 0
    nh = db.execute(text('SELECT count(*) FROM "NhatKyNhacHen" WHERE "TrangThai" IN (\'DaGui\',\'DangGui\') AND "NgayGui" >= :d'), {"d": dau}).scalar() or 0
    return qc + nh


@quan_tri.get("/audience")
def khan_gia(db: Session = Depends(get_db)):
    """Số người sẽ nhận nếu gửi ngay bây giờ (đã đồng ý + có email hợp lệ)."""
    ds = db.query(BenhNhan.MaTaiKhoan).filter(BenhNhan.NhanQuangCao.is_(True), BenhNhan.TrangThai.is_(True)).all()
    hop_le = sum(1 for (tk,) in ds if _email_hop_le(db, tk))
    return {"dongY": len(ds), "hopLe": hop_le, "tranMoiNgay": TRAN_MOI_NGAY, "daGuiHomNay": _da_gui_hom_nay(db),
            "guiThuDuoc": thu_dien_tu._cau_hinh() is not None}


@quan_tri.get("")
def danh_sach(db: Session = Depends(get_db)):
    ds = db.query(ChienDichQuangCao).order_by(ChienDichQuangCao.NgayTao.desc()).limit(100).all()
    return [_dong(c, _dem(db, c.MaChienDich)) for c in ds]


@quan_tri.post("")
def soan(req: SoanReq, db: Session = Depends(get_db), tk: TaiKhoan = Depends(yeu_cau_vai_tro("ADMIN"))):
    if "\n" in req.TieuDe or "\r" in req.TieuDe:
        raise HTTPException(status_code=422, detail="Tiêu đề chỉ được một dòng")
    c = ChienDichQuangCao(MaChienDich=tao_ma("QC"), TieuDe=req.TieuDe.strip(), NoiDung=req.NoiDung.strip(), TrangThai="Nhap", NgayTao=bay_gio_vn(), MaTaiKhoanTao=tk.MaTaiKhoan)
    db.add(c)
    db.commit()
    return _dong(c, {})


class XemTruocReq(BaseModel):
    TieuDe: str = Field(min_length=1, max_length=120)
    NoiDung: str = Field(min_length=1, max_length=5000)


@quan_tri.post("/preview")
def xem_truoc(req: XemTruocReq, request: Request):
    """Bản xem trước thư (HTML) đúng như khách sẽ thấy. Không gửi gì, không ghi gì."""
    m = thu_dien_tu.dung_thu_quang_cao("xem-truoc@example.com", req.TieuDe.replace("\n", " ").strip(), req.NoiDung.strip(), "quý khách",
                                       "%s/api/v1/public/email/unsubscribe?t=xem-truoc" % (os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/") or str(request.base_url).rstrip("/")))
    return {"tieuDe": m["Subject"], "html": m.get_body(preferencelist=("html",)).get_content()}


@quan_tri.post("/{ma}/test")
def gui_thu(ma: str, request: Request, db: Session = Depends(get_db), tk: TaiKhoan = Depends(yeu_cau_vai_tro("ADMIN"))):
    """Gửi bản thử tới email của chính tài khoản quản trị (không đụng danh sách khách)."""
    GIOI_HAN_THU.chan_neu_vuot(tk.MaTaiKhoan)
    GIOI_HAN_THU.ghi(tk.MaTaiKhoan)
    c = _lay(db, ma)
    e = (tk.Email or "").strip()
    if not thu_dien_tu._EMAIL.match(e):
        raise HTTPException(status_code=422, detail="Tài khoản quản trị chưa có email hợp lệ để nhận thư thử")
    if thu_dien_tu._cau_hinh() is None:
        raise HTTPException(status_code=503, detail="Chưa cấu hình email gửi thư (MAIL_USER, MAIL_APP_PASSWORD)")
    m = thu_dien_tu.dung_thu_quang_cao(e, c.TieuDe, c.NoiDung, "quản trị viên", "%s/api/v1/public/email/unsubscribe?t=thu-nghiem" % (os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/") or str(request.base_url).rstrip("/")), thu_thu=True)
    if not thu_dien_tu.gui_nhieu([m])[0]:
        raise HTTPException(status_code=502, detail="Không gửi được thư thử, vui lòng kiểm tra cấu hình email")
    return {"message": "Đã gửi thư thử tới " + _che_email(e)}


@quan_tri.post("/{ma}/start")
def bat_dau(ma: str, db: Session = Depends(get_db)):
    """Chốt danh sách người nhận (những người đang đồng ý và có email hợp lệ) rồi chuyển sang DangGui. Chỉ làm được với bản nháp."""
    c = db.query(ChienDichQuangCao).filter(ChienDichQuangCao.MaChienDich == ma.strip()).with_for_update().first() if ma.strip().isalnum() and len(ma) <= 10 else None
    if not c:
        raise HTTPException(status_code=404, detail="Không tìm thấy chiến dịch")
    if c.TrangThai != "Nhap":
        raise HTTPException(status_code=409, detail="Chiến dịch này đã bắt đầu gửi")
    if thu_dien_tu._cau_hinh() is None:
        raise HTTPException(status_code=503, detail="Chưa cấu hình email gửi thư (MAIL_USER, MAIL_APP_PASSWORD)")
    ds = [b.MaBenhNhan for b in db.query(BenhNhan).filter(BenhNhan.NhanQuangCao.is_(True), BenhNhan.TrangThai.is_(True)).all() if _email_hop_le(db, b.MaTaiKhoan)]
    if not ds:
        raise HTTPException(status_code=409, detail="Chưa có bệnh nhân nào đồng ý nhận thư và có email hợp lệ")
    for m in ds:
        db.add(NhatKyQuangCao(MaChienDich=c.MaChienDich, MaBenhNhan=m, TrangThai="ChoGui"))
    c.TrangThai, c.NgayBatDauGui = "DangGui", bay_gio_vn()
    db.commit()
    return _dong(c, _dem(db, c.MaChienDich))


@quan_tri.post("/{ma}/send-batch")
def gui_lo(ma: str, request: Request, db: Session = Depends(get_db), tk: TaiKhoan = Depends(yeu_cau_vai_tro("ADMIN"))):
    GIOI_HAN_LO.chan_neu_vuot(tk.MaTaiKhoan)
    GIOI_HAN_LO.ghi(tk.MaTaiKhoan)
    c = db.query(ChienDichQuangCao).filter(ChienDichQuangCao.MaChienDich == ma.strip()).with_for_update().first() if ma.strip().isalnum() and len(ma) <= 10 else None
    if not c:
        raise HTTPException(status_code=404, detail="Không tìm thấy chiến dịch")
    if c.TrangThai != "DangGui":
        return {**_dong(c, _dem(db, c.MaChienDich)), "tamDung": None}
    # Khóa chung toàn hệ thống quanh bước "đếm trần + giành chỗ" để hai chiến dịch/hai lô cùng lúc không vượt trần và không chọn trùng người.
    if db.bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext('quang-cao-gui'))"))
    con_tran = TRAN_MOI_NGAY - _da_gui_hom_nay(db)
    if con_tran <= 0:
        return {**_dong(c, _dem(db, c.MaChienDich)), "tamDung": "Đã chạm trần %d thư trong ngày. Tiếp tục vào ngày mai." % TRAN_MOI_NGAY}
    cho = (db.query(NhatKyQuangCao).filter(NhatKyQuangCao.MaChienDich == c.MaChienDich, NhatKyQuangCao.TrangThai == "ChoGui")
           .order_by(NhatKyQuangCao.MaBenhNhan).limit(min(LO_TOI_DA, con_tran)).with_for_update().all())
    thu, dong, now = [], [], bay_gio_vn()
    for nk in cho:
        bn = db.query(BenhNhan).filter(BenhNhan.MaBenhNhan == nk.MaBenhNhan).first()
        e = _email_hop_le(db, bn.MaTaiKhoan) if bn else None
        if not bn or not bn.NhanQuangCao or not bn.TrangThai or not e:   # đã hủy nhận / bị khóa / mất email kể từ lúc chốt danh sách
            nk.TrangThai = "BoQua"
            continue
        # GIÀNH CHỖ TRƯỚC khi gửi: đánh dấu DaGui ngay trong giao dịch này. Nếu tiến trình chết giữa chừng thì tệ nhất là SÓT một thư (không bao giờ gửi trùng),
        # và thư đang gửi dở đã được tính vào trần ngày.
        nk.TrangThai, nk.NgayGui = "DaGui", now
        thu.append(thu_dien_tu.dung_thu_quang_cao(e, c.TieuDe, c.NoiDung, bn.HoTen, lien_ket_huy(request, bn.MaBenhNhan)))
        dong.append(nk.MaBenhNhan)
    db.commit()   # nhả khóa trước khi nói chuyện với máy chủ thư
    kq = thu_dien_tu.gui_nhieu(thu) if thu else []
    for ma_bn, ok in zip(dong, kq):
        if not ok:   # gửi thất bại: ghi Loi (không gửi lại tự động để tránh trùng; quản trị thấy số lỗi)
            row = db.query(NhatKyQuangCao).filter(NhatKyQuangCao.MaChienDich == c.MaChienDich, NhatKyQuangCao.MaBenhNhan == ma_bn).first()
            if row:
                row.TrangThai, row.NgayGui = "Loi", None
    db.flush()
    if not db.query(NhatKyQuangCao.MaBenhNhan).filter(NhatKyQuangCao.MaChienDich == c.MaChienDich, NhatKyQuangCao.TrangThai == "ChoGui").first():
        c.TrangThai = "Xong"
    db.commit()
    return {**_dong(c, _dem(db, c.MaChienDich)), "tamDung": None}


@quan_tri.put("/{ma}/stop")
def dung(ma: str, db: Session = Depends(get_db)):
    c = _lay(db, ma)
    if c.TrangThai == "DangGui":
        c.TrangThai = "Dung"
        db.commit()
    return _dong(c, _dem(db, c.MaChienDich))


@quan_tri.put("/{ma}/resume")
def tiep_tuc(ma: str, db: Session = Depends(get_db)):
    c = _lay(db, ma)
    if c.TrangThai == "Dung":
        c.TrangThai = "DangGui"
        db.commit()
    return _dong(c, _dem(db, c.MaChienDich))


@quan_tri.delete("/{ma}")
def xoa(ma: str, db: Session = Depends(get_db)):
    c = _lay(db, ma)
    if c.TrangThai != "Nhap":
        raise HTTPException(status_code=409, detail="Chỉ xóa được bản nháp chưa gửi")
    db.delete(c)
    db.commit()
    return {"message": "Đã xóa"}
