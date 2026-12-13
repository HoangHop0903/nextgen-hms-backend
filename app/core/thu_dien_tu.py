"""Gửi email phiếu đặt lịch điện tử cho bệnh nhân (Gmail SMTP với mật khẩu ứng dụng).

Nguyên tắc:
- Chưa cấu hình MAIL_USER / MAIL_APP_PASSWORD thì KHÔNG gửi gì, không báo lỗi (tính năng tắt).
- Lỗi gửi thư KHÔNG BAO GIỜ làm hỏng đặt lịch, hủy lịch hay thanh toán: mọi lỗi được nuốt và ghi log (không ghi địa chỉ email).
- Thư chỉ chứa thông tin lịch hẹn và hóa đơn; KHÔNG có lý do khám, triệu chứng, bệnh án (email không an toàn như hệ thống).
- Gửi đồng bộ sau khi đã commit (trên serverless, tiến trình nền bị đóng băng sau khi trả lời nên không dùng luồng nền).
"""
import html
import logging
import os
import re
import smtplib
import ssl
import datetime
from email.message import EmailMessage

from sqlalchemy.orm import Session

from app.core.tien_ich import bay_gio_vn
from app.models.models import (BacSi, BangGiaKham, BenhNhan, ChuyenKhoa, DatLichKham, HoaDon, LichLamViec, LichPhongKham, LichSuDatLich, TaiKhoan)

log = logging.getLogger(__name__)
TOI_DA_THU_MOI_GIO = 12   # chặn lạm dụng đặt/hủy lặp để spam hộp thư; đếm theo bệnh nhân từ lịch sử đặt lịch trong CSDL (bền, không phụ thuộc tiến trình)
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$")

# loại thư -> (tiêu đề, dòng mở đầu)
LOAI = {
    "dat": ("Phiếu đặt lịch khám điện tử", "Bệnh viện đã nhận đăng ký khám của bạn. Lịch đang chờ bệnh viện xác nhận."),
    "xac_nhan": ("Lịch khám đã được xác nhận", "Bệnh viện đã xác nhận lịch khám của bạn. Vui lòng đến đúng giờ và mang theo giấy tờ tùy thân."),
    "da_thanh_toan": ("Xác nhận thanh toán phí khám", "Bệnh viện đã ghi nhận thanh toán phí khám của bạn."),
    "huy": ("Lịch khám đã được hủy", "Lịch khám dưới đây đã được hủy."),
}


def _cau_hinh():
    tai_khoan, mat_khau = os.environ.get("MAIL_USER", "").strip(), os.environ.get("MAIL_APP_PASSWORD", "").replace(" ", "")
    if not tai_khoan or not mat_khau:
        return None
    return tai_khoan, mat_khau, os.environ.get("MAIL_FROM_NAME", "NextGen HMS").strip() or "NextGen HMS"


def _tien(v) -> str:
    return "{:,.0f} đ".format(float(v or 0)).replace(",", ".")


def lay_thong_tin(db: Session, ma_dat_lich: str):
    """Gom dữ liệu phiếu từ CSDL (không nhận gì từ client). Trả None nếu thiếu email hoặc dữ liệu."""
    row = (db.query(DatLichKham, BenhNhan, LichPhongKham, BacSi, BangGiaKham, ChuyenKhoa)
           .join(BenhNhan, BenhNhan.MaBenhNhan == DatLichKham.MaBenhNhan)
           .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
           .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
           .join(BacSi, BacSi.MaBacSi == LichLamViec.MaBacSi)
           .join(BangGiaKham, BangGiaKham.MaBangGia == DatLichKham.MaBangGia)
           .join(ChuyenKhoa, ChuyenKhoa.MaChuyenKhoa == BacSi.MaChuyenKhoa)
           .filter(DatLichKham.MaDatLich == ma_dat_lich).first())
    if not row:
        return None
    dl, bn, lp, bs, bg, ck = row
    email = db.query(TaiKhoan.Email).filter(TaiKhoan.MaTaiKhoan == bn.MaTaiKhoan).scalar() if bn.MaTaiKhoan else None
    email = (email or "").strip()
    if not _EMAIL.match(email):
        return None
    gan_day = (db.query(LichSuDatLich.MaLichSu).join(DatLichKham, DatLichKham.MaDatLich == LichSuDatLich.MaDatLich)
               .filter(DatLichKham.MaBenhNhan == bn.MaBenhNhan, LichSuDatLich.ThoiGianThayDoi >= bay_gio_vn() - datetime.timedelta(hours=1)).count())
    if gan_day > TOI_DA_THU_MOI_GIO:
        log.warning("Bỏ qua email: bệnh nhân %s đổi lịch quá %d lần trong 1 giờ", bn.MaBenhNhan, TOI_DA_THU_MOI_GIO)
        return None
    hd = db.query(HoaDon).filter(HoaDon.MaDatLich == dl.MaDatLich, HoaDon.LoaiHoaDon == "Khám").first()
    return {"email": email, "ten": bn.HoTen, "ma_dat_lich": dl.MaDatLich, "trang_thai": dl.TrangThai, "bac_si": bs.HoTen, "khoa": ck.TenChuyenKhoa,
            "dich_vu": bg.TenDichVu, "ngay": lp.NgayKham.strftime("%d/%m/%Y"), "gio": dl.KhungGio.strftime("%H:%M"),
            "ma_hoa_don": hd.MaHoaDon if hd else None, "tien": hd.TongTien if hd else None, "thanh_toan": hd.TrangThai if hd else None}


def _dong(tt: dict):
    d = [("Mã lịch hẹn", tt["ma_dat_lich"]), ("Trạng thái lịch", tt["trang_thai"]), ("Bác sĩ", tt["bac_si"]), ("Chuyên khoa", tt["khoa"]),
         ("Dịch vụ", tt["dich_vu"]), ("Ngày khám", tt["ngay"]), ("Giờ khám", tt["gio"])]
    if tt["ma_hoa_don"]:
        d += [("Mã hóa đơn", tt["ma_hoa_don"]), ("Phí khám", _tien(tt["tien"])), ("Thanh toán", tt["thanh_toan"])]
    return d


def dung_thu(loai: str, tt: dict) -> EmailMessage:
    tieu_de, mo_dau = LOAI[loai]
    dong = _dong(tt)
    chao = "Xin chào quý khách,"   # không đưa họ tên (do người dùng tự nhập) vào thư để không bị lợi dụng soạn nội dung
    chan = "Đây là thư tự động của NextGen HMS, vui lòng không trả lời. Thư không chứa thông tin bệnh án. Nếu không phải bạn đăng ký, hãy bỏ qua thư này."
    van_ban = "\n".join([chao, "", mo_dau, ""] + ["%s: %s" % (k, v) for k, v in dong] + ["", chan])
    hang = "".join('<tr><td style="padding:6px 12px;color:#6b7685">%s</td><td style="padding:6px 12px;font-weight:600">%s</td></tr>' % (html.escape(k), html.escape(str(v))) for k, v in dong)
    ban_html = ('<div style="font-family:Arial,sans-serif;max-width:520px;margin:auto;color:#0a1a2c">'
                '<div style="background:#2f5bff;color:#fff;padding:16px 20px;border-radius:12px 12px 0 0;font-size:18px;font-weight:700">NextGen HMS</div>'
                '<div style="border:1px solid #e3e7f1;border-top:0;padding:20px;border-radius:0 0 12px 12px">'
                '<h2 style="margin:0 0 8px;font-size:18px">%s</h2><p>%s</p><p>%s</p>'
                '<table style="border-collapse:collapse;width:100%%;background:#f3f6ff;border-radius:8px">%s</table>'
                '<p style="font-size:12px;color:#6b7685;margin-top:16px">%s</p></div></div>'
                % (html.escape(tieu_de), html.escape(chao), html.escape(mo_dau), hang, html.escape(chan)))
    m = EmailMessage()
    m["Subject"] = "%s - %s" % (tieu_de, tt["ma_dat_lich"])
    m["To"] = tt["email"]
    m.set_content(van_ban)
    m.add_alternative(ban_html, subtype="html")
    return m


def _gui(m: EmailMessage) -> bool:
    cfg = _cau_hinh()
    if not cfg:
        return False
    user, pw, ten = cfg
    m["From"] = "%s <%s>" % (ten.replace("\r", " ").replace("\n", " "), user)
    host, cong = os.environ.get("MAIL_SMTP_HOST", "smtp.gmail.com").strip(), int(os.environ.get("MAIL_SMTP_PORT", "465") or 465)
    if cong == 465:
        with smtplib.SMTP_SSL(host, cong, timeout=8, context=ssl.create_default_context()) as s:
            s.login(user, pw)
            s.send_message(m)
    else:  # cổng khác 465: máy chủ thư thử nghiệm không mã hóa (chỉ dùng khi chạy kiểm thử cục bộ)
        with smtplib.SMTP(host, cong, timeout=8) as s:
            s.send_message(m)
    return True


def gui_phieu(db: Session, ma_dat_lich: str, loai: str) -> bool:
    """Gửi thư cho bệnh nhân của lịch này. Gọi SAU khi đã commit. Không bao giờ ném lỗi."""
    try:
        if _cau_hinh() is None:
            return False
        tt = lay_thong_tin(db, ma_dat_lich)
        if tt is None:
            return False
        return _gui(dung_thu(loai, tt))
    except Exception as e:  # noqa: BLE001 - lỗi thư không được ảnh hưởng nghiệp vụ
        log.warning("Không gửi được email loại %s cho lịch %s (%s)", loai, str(ma_dat_lich)[:12], type(e).__name__)
        return False


# ================= Thư quảng cáo =================
def dung_thu_quang_cao(den: str, tieu_de: str, noi_dung: str, ten_nguoi_nhan: str, lien_ket_huy: str, thu_thu: bool = False) -> EmailMessage:
    """Thư quảng cáo theo quy định chống thư rác: tiêu đề bắt đầu bằng [QC], nêu rõ người gửi, lý do nhận thư và cách hủy nhận (liên kết trong thân thư và tiêu đề List-Unsubscribe một chạm).
    Nội dung do quản trị soạn dạng văn bản thường: được thoát ký tự HTML và chỉ ngắt đoạn theo dòng trống, không chèn được mã, liên kết ẩn hay hình."""
    dau = "[QC] " + ("[Thử] " if thu_thu else "")
    tieu = " ".join((dau + tieu_de).split())[:150]
    chao = "Xin chào quý khách,"
    doan = [d.strip() for d in noi_dung.replace("\r", "").split("\n\n") if d.strip()]
    chan = ("Đây là thư quảng cáo của NextGen HMS gửi tới bạn vì bạn đã đồng ý nhận thông tin ưu đãi. "
            "Nếu không muốn nhận nữa, bạn có thể hủy bất cứ lúc nào: ")
    van_ban = "\n\n".join([chao] + doan + [chan + lien_ket_huy])
    ban_html = ('<div style="font-family:Arial,sans-serif;max-width:560px;margin:auto;color:#0a1a2c">'
                '<div style="background:#2f5bff;color:#fff;padding:16px 20px;border-radius:12px 12px 0 0;font-size:18px;font-weight:700">NextGen HMS</div>'
                '<div style="border:1px solid #e3e7f1;border-top:0;padding:20px;border-radius:0 0 12px 12px">'
                '<p>%s</p>%s'
                '<hr style="border:0;border-top:1px solid #e3e7f1;margin:20px 0">'
                '<p style="font-size:12px;color:#6b7685">%s <a href="%s" style="color:#2f5bff">Hủy nhận thư quảng cáo</a></p></div></div>'
                % (html.escape(chao), "".join("<p>%s</p>" % html.escape(d).replace("\n", "<br>") for d in doan), html.escape(chan), html.escape(lien_ket_huy, quote=True)))
    m = EmailMessage()
    m["Subject"] = tieu
    m["To"] = den
    m["List-Unsubscribe"] = "<%s>" % lien_ket_huy
    m["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    m["Precedence"] = "bulk"
    m.set_content(van_ban)
    m.add_alternative(ban_html, subtype="html")
    return m


def gui_nhieu(thu_ds: list) -> list:
    """Gửi nhiều thư trong MỘT phiên SMTP (nhanh hơn, ít bị Gmail chặn đăng nhập lặp). Trả danh sách True/False theo thứ tự; không bao giờ ném lỗi."""
    kq = [False] * len(thu_ds)
    cfg = _cau_hinh()
    if not cfg or not thu_ds:
        return kq
    user, pw, ten = cfg
    host, cong = os.environ.get("MAIL_SMTP_HOST", "smtp.gmail.com").strip(), int(os.environ.get("MAIL_SMTP_PORT", "465") or 465)
    try:
        s = smtplib.SMTP_SSL(host, cong, timeout=8, context=ssl.create_default_context()) if cong == 465 else smtplib.SMTP(host, cong, timeout=8)
        try:
            if cong == 465:
                s.login(user, pw)
            for i, m in enumerate(thu_ds):
                try:
                    m["From"] = "%s <%s>" % (ten.replace("\r", " ").replace("\n", " "), user)
                    s.send_message(m)
                    kq[i] = True
                except Exception as e:  # noqa: BLE001
                    log.warning("Không gửi được một thư quảng cáo (%s)", type(e).__name__)
        finally:
            try:
                s.quit()
            except Exception:  # noqa: BLE001
                pass
    except Exception as e:  # noqa: BLE001
        log.warning("Không mở được phiên SMTP cho thư quảng cáo (%s)", type(e).__name__)
    return kq
