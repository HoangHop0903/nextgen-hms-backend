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
from email.headerregistry import Address
from email.message import EmailMessage

from sqlalchemy.orm import Session

from app.core import thuong_hieu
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
    # Tên người gửi: tên quản trị đặt > biến MAIL_FROM_NAME > mặc định
    return tai_khoan, mat_khau, thuong_hieu.ten_tuy_chinh() or os.environ.get("MAIL_FROM_NAME", thuong_hieu.MAC_DINH).strip() or thuong_hieu.MAC_DINH


def _dau_thu() -> str:
    """Thanh tiêu đề màu của thư: logo (nếu có) và tên trang web, đã thoát ký tự HTML."""
    logo = thuong_hieu.url_logo()
    img = ('<img src="%s" alt="" height="32" style="height:32px;width:auto;vertical-align:middle;margin-right:10px;border-radius:8px;background:#ffffff;padding:3px">' % html.escape(logo, quote=True)) if logo else ""
    return '<div style="background:#2f5bff;color:#fff;padding:16px 20px;border-radius:12px 12px 0 0;font-size:18px;font-weight:700">%s%s</div>' % (img, html.escape(thuong_hieu.ten()))


def _ten_van_ban(s: str) -> str:
    """Thay tên mặc định bằng tên quản trị đặt trong văn bản thuần."""
    return s.replace(thuong_hieu.MAC_DINH, thuong_hieu.ten())


def _ten_html(s: str) -> str:
    """Thay tên mặc định (thoát HTML) rồi gắn thanh tiêu đề vào chỗ {{DAU}} (chỉ chỗ đầu tiên, nằm trước mọi nội dung người dùng)."""
    return s.replace(thuong_hieu.MAC_DINH, html.escape(thuong_hieu.ten())).replace("{{DAU}}", _dau_thu(), 1)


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
                '{{DAU}}'
                '<div style="border:1px solid #e3e7f1;border-top:0;padding:20px;border-radius:0 0 12px 12px">'
                '<h2 style="margin:0 0 8px;font-size:18px">%s</h2><p>%s</p><p>%s</p>'
                '<table style="border-collapse:collapse;width:100%%;background:#f3f6ff;border-radius:8px">%s</table>'
                '<p style="font-size:12px;color:#6b7685;margin-top:16px">%s</p></div></div>'
                % (html.escape(tieu_de), html.escape(chao), html.escape(mo_dau), hang, html.escape(chan)))
    van_ban, ban_html = _ten_van_ban(van_ban), _ten_html(ban_html)
    m = EmailMessage()
    m["Subject"] = "%s - %s" % (tieu_de, tt["ma_dat_lich"])
    m["To"] = tt["email"]
    m.set_content(van_ban)
    m.add_alternative(ban_html, subtype="html")
    return m


def dat_nguoi_gui(m: EmailMessage, ten: str, user: str) -> None:
    """Đặt tiêu đề From = "tên" <địa chỉ>. Dùng Address để tên có dấu phẩy, chấm phẩy, @, ngoặc, nháy kép... được bọc/thoát đúng,
    không làm hỏng hay đổi địa chỉ gửi thật (ghép chuỗi bằng tay làm thư không gửi được hoặc giả danh người gửi)."""
    ten = " ".join(str(ten).replace("\r", " ").replace("\n", " ").split())
    if "From" in m:
        del m["From"]
    m["From"] = Address(display_name=ten, addr_spec=user)


def _gui(m: EmailMessage) -> bool:
    cfg = _cau_hinh()
    if not cfg:
        return False
    user, pw, ten = cfg
    dat_nguoi_gui(m, ten, user)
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


# ================= Khung thư chung (thư chào mừng, thư giới thiệu) =================
def _web() -> str:
    """Địa chỉ trang web giao diện (để gắn nút/liên kết trong thư). Ưu tiên origin https đầu tiên của CORS_ORIGINS (địa chỉ web đang chạy, chủ đã cập nhật khi đổi tên miền),
    sau đó FRONTEND_URL (có thể còn là địa chỉ cũ)."""
    for o in (os.environ.get("CORS_ORIGINS") or "").split(","):
        o = o.strip().rstrip("/")
        if o.startswith("https://"):
            return o
    f = os.environ.get("FRONTEND_URL", "").strip().rstrip("/")
    return f if f.startswith("https://") else ""


def _chan_lien_he() -> str:
    """Dòng liên hệ ở chân thư: chỉ hiện mục nào đã cấu hình (CONTACT_HOTLINE, CONTACT_ADDRESS) và email hỗ trợ."""
    muc = []
    hl, dc = os.environ.get("CONTACT_HOTLINE", "").strip()[:30], os.environ.get("CONTACT_ADDRESS", "").strip()[:160]
    if hl:
        muc.append("Hotline: <b>%s</b>" % html.escape(hl))
    cfg = _cau_hinh()
    if cfg:
        muc.append("Email: %s" % html.escape(cfg[0]))
    if dc:
        muc.append("Địa chỉ: %s" % html.escape(dc))
    return " &nbsp;·&nbsp; ".join(muc)


def _khung(tieu_de: str, doan_html: list, nut=None, banner: bool = False, chan_html: str = "", the_phu_html: str = "") -> str:
    """Khung thư HTML dùng chung: thanh logo, (ảnh banner), tiêu đề, nội dung, nút hành động, chân thư. Mọi đoạn truyền vào PHẢI đã thoát HTML.
    nut = (chữ, đường dẫn bắt đầu bằng /) gắn vào địa chỉ trang web; không có địa chỉ web thì bỏ nút."""
    web, goc = _web(), os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
    anh = ('<img src="%s/api/v1/public/trang-anh/banner" alt="" width="600" style="display:block;width:100%%;max-width:600px;height:auto;border:0">' % html.escape(goc, quote=True)) if (banner and goc) else ""
    bn = ""
    if nut and web:
        bn = ('<p style="margin:24px 0 8px"><a href="%s%s" style="display:inline-block;background:#2f5bff;color:#ffffff;padding:13px 28px;border-radius:10px;text-decoration:none;font-weight:700;font-size:15px">%s</a></p>'
              % (html.escape(web, quote=True), html.escape(nut[1], quote=True), html.escape(nut[0])))
    lh = _chan_lien_he()
    return ('<div style="background:#f3f5fb;padding:24px 8px;font-family:Arial,Helvetica,sans-serif">'
            '<div style="max-width:600px;margin:auto;background:#ffffff;border-radius:14px;overflow:hidden;border:1px solid #e3e7f1;color:#0a1a2c">'
            '{{DAU}}%s'
            '<div style="padding:28px 28px 8px"><h1 style="margin:0 0 16px;font-size:22px;line-height:1.3;color:#0a1a2c">%s</h1>%s%s%s</div>'
            '<div style="padding:16px 28px 24px;border-top:1px solid #e3e7f1;margin-top:16px;font-size:12px;line-height:1.6;color:#6b7685">'
            '%s%s<p style="margin:8px 0 0">Thư không chứa thông tin bệnh án. Dịch vụ không thay thế cấp cứu: khi nguy kịch hãy gọi <b>115</b>.</p></div>'
            '</div></div>'
            % (anh, html.escape(tieu_de), "".join('<p style="margin:0 0 14px;font-size:15px;line-height:1.65">%s</p>' % d for d in doan_html), the_phu_html, bn,
               ("<p style=\"margin:0 0 8px\">%s</p>" % lh) if lh else "", ("<p style=\"margin:0 0 4px\">%s</p>" % chan_html) if chan_html else ""))


def dung_thu_chao_mung(den: str) -> EmailMessage:
    """Thư chào mừng sau khi đăng ký tài khoản. Không đưa họ tên/tên đăng nhập (người dùng tự nhập) vào thư để không bị lợi dụng soạn nội dung."""
    tieu = "Chào mừng bạn đến với %s" % thuong_hieu.ten()
    mo = "Tài khoản của bạn đã được tạo thành công. Từ bây giờ bạn có thể chủ động chăm sóc sức khỏe ngay trên điện thoại hoặc máy tính."
    viec = [("Đặt lịch khám", "chọn chuyên khoa, bác sĩ, ngày giờ phù hợp và nhận phiếu khám điện tử qua email."),
            ("Theo dõi hồ sơ", "xem lịch hẹn, hóa đơn, kết quả khám và đơn thuốc ở một nơi."),
            ("Tập luyện tại nhà", "bài tập phục hồi có camera hướng dẫn tư thế theo thời gian thực."),
            ("Cấp cứu khẩn cấp", "gửi yêu cầu cấp cứu kèm vị trí, và bật thông báo để nhận cập nhật từ đội cứu hộ.")]
    the = ('<table role="presentation" style="border-collapse:collapse;width:100%;background:#f3f6ff;border-radius:10px;margin:4px 0 8px">'
           + "".join('<tr><td style="padding:12px 16px;font-size:14px;line-height:1.55"><b style="color:#2f5bff">%s</b><br>%s</td></tr>' % (html.escape(a), html.escape(b)) for a, b in viec) + '</table>')
    chan = "Bạn nhận thư này vì địa chỉ email này vừa được dùng để đăng ký tài khoản. Nếu không phải bạn, hãy bỏ qua thư này."
    van_ban = "\n".join(["Xin chào quý khách,", "", mo, ""] + ["- %s: %s" % (a, b) for a, b in viec] + ["", chan, "Khi nguy kịch hãy gọi 115. Thư không chứa thông tin bệnh án."])
    ban_html = _khung("Chào mừng bạn đến với %s" % "NextGen HMS", [html.escape("Xin chào quý khách,"), html.escape(mo), "Bạn có thể bắt đầu với những việc sau:"],
                      nut=("Đặt lịch khám đầu tiên", "/benh-nhan/dat-lich.html"), banner=True, chan_html=html.escape(chan), the_phu_html=the)
    van_ban, ban_html = _ten_van_ban(van_ban), _ten_html(ban_html)
    m = EmailMessage()
    m["Subject"], m["To"] = _ten_van_ban(tieu), den
    m.set_content(van_ban)
    m.add_alternative(ban_html, subtype="html")
    return m


def gui_chao_mung(den: str) -> bool:
    """Gửi thư chào mừng; không bao giờ ném lỗi (đăng ký đã xong, lỗi thư không được ảnh hưởng)."""
    try:
        if not den or not _EMAIL.match(den) or _cau_hinh() is None:
            return False
        return gui_mot(dung_thu_chao_mung(den))
    except Exception as e:  # noqa: BLE001
        log.warning("Không gửi được thư chào mừng (%s)", type(e).__name__)
        return False


# ================= Thư nhắc hẹn =================
def dung_thu_nhac_tai_kham(den: str, ngay: datetime.date) -> EmailMessage:
    """Nhắc lịch tái khám theo ngày hẹn bác sĩ đã ghi. KHÔNG nêu tên bệnh, chuyên khoa hay bác sĩ (hộp thư có thể bị người khác đọc)."""
    ngay_vn = "%02d/%02d/%d" % (ngay.day, ngay.month, ngay.year)
    tieu = "Nhắc lịch tái khám - NextGen HMS"
    mo = "Bác sĩ đã hẹn bạn tái khám vào ngày %s. Tái khám đúng hẹn giúp bác sĩ theo dõi tiến triển và điều chỉnh điều trị kịp thời." % ngay_vn
    them = "Bạn có thể đặt lịch ngay trên website, chọn khung giờ thuận tiện. Nếu đã đặt lịch hoặc đã đến khám, vui lòng bỏ qua thư này."
    chan = "Đây là thư nhắc dịch vụ gửi cho người đã khám tại bệnh viện, không phải thư quảng cáo."
    van_ban = "\n".join(["Xin chào quý khách,", "", mo, "", them, "", chan, "Khi nguy kịch hãy gọi 115. Thư không chứa thông tin bệnh án."])
    ban_html = _khung("Nhắc lịch tái khám", [html.escape("Xin chào quý khách,"), html.escape(mo), html.escape(them)],
                      nut=("Đặt lịch tái khám", "/benh-nhan/dat-lich.html"), banner=False, chan_html=html.escape(chan))
    van_ban, ban_html = _ten_van_ban(van_ban), _ten_html(ban_html)
    m = EmailMessage()
    m["Subject"], m["To"] = _ten_van_ban(tieu), den
    m.set_content(van_ban)
    m.add_alternative(ban_html, subtype="html")
    return m


def dung_thu_nhac_dinh_ky(den: str, lien_ket_huy: str, thu_thu: bool = False) -> EmailMessage:
    """Gợi ý khám sức khỏe định kỳ (thư quảng cáo: chỉ gửi người đồng ý nhận; có liên kết hủy và List-Unsubscribe). Không nêu bệnh hay chuyên khoa."""
    tieu = "[QC] " + ("[Thử] " if thu_thu else "") + "Đã đến lúc khám sức khỏe định kỳ"
    mo = "Đã lâu bạn chưa quay lại bệnh viện. Khám sức khỏe định kỳ giúp phát hiện sớm các vấn đề thầm lặng và yên tâm hơn về sức khỏe của bạn và gia đình."
    them = "Bạn có thể chọn chuyên khoa, bác sĩ và khung giờ phù hợp ngay trên website chỉ trong vài bước."
    chan = ("Đây là thư quảng cáo của NextGen HMS gửi tới bạn vì bạn đã đồng ý nhận thông tin ưu đãi. "
            "Nếu không muốn nhận nữa, bạn có thể hủy bất cứ lúc nào: ")
    van_ban = "\n".join(["Xin chào quý khách,", "", mo, "", them, "", chan + lien_ket_huy])
    ban_html = _khung("Đã đến lúc khám sức khỏe định kỳ", [html.escape("Xin chào quý khách,"), html.escape(mo), html.escape(them)],
                      nut=("Đặt lịch khám", "/benh-nhan/dat-lich.html"), banner=True,
                      chan_html=html.escape(chan) + ' <a href="%s" style="color:#2f5bff">Hủy nhận thư quảng cáo</a>' % html.escape(lien_ket_huy, quote=True))
    van_ban, ban_html = _ten_van_ban(van_ban), _ten_html(ban_html)
    m = EmailMessage()
    m["Subject"], m["To"] = _ten_van_ban(tieu), den
    m["List-Unsubscribe"] = "<%s>" % lien_ket_huy
    m["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    m["Precedence"] = "bulk"
    m.set_content(van_ban)
    m.add_alternative(ban_html, subtype="html")
    return m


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
    ban_html = _khung(tieu_de, [html.escape(chao)] + [html.escape(d).replace("\n", "<br>") for d in doan],
                      nut=("Đặt lịch khám ngay", "/benh-nhan/dat-lich.html"), banner=True,
                      chan_html=html.escape(chan) + ' <a href="%s" style="color:#2f5bff">Hủy nhận thư quảng cáo</a>' % html.escape(lien_ket_huy, quote=True))
    van_ban, ban_html = _ten_van_ban(van_ban), _ten_html(ban_html)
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
                    dat_nguoi_gui(m, ten, user)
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


# ================= Xác minh email và bản sao phiếu khám =================
def dung_thu_xac_minh(den: str, ten: str, lien_ket: str) -> EmailMessage:
    tieu = "Xác minh địa chỉ email - NextGen HMS"
    van_ban = ("Xin chào quý khách,\n\nBạn (hoặc ai đó) vừa yêu cầu xác minh địa chỉ email này cho tài khoản NextGen HMS. Mở liên kết dưới đây rồi bấm \"Xác nhận\" "
               "để hoàn tất. Liên kết có hiệu lực 48 giờ.\n\n%s\n\nSau khi xác minh, bạn có thể nhận bản sao phiếu khám và toa thuốc qua email này. "
               "Nếu không phải bạn yêu cầu, hãy bỏ qua thư này, không có gì thay đổi." % lien_ket)
    ban_html = ('<div style="font-family:Arial,sans-serif;max-width:520px;margin:auto;color:#0a1a2c">'
                '{{DAU}}'
                '<div style="border:1px solid #e3e7f1;border-top:0;padding:20px;border-radius:0 0 12px 12px"><h2 style="margin:0 0 8px;font-size:18px">Xác minh địa chỉ email</h2>'
                '<p>Bạn vừa yêu cầu xác minh email này cho tài khoản NextGen HMS. Liên kết có hiệu lực 48 giờ.</p>'
                '<p><a href="%s" style="display:inline-block;background:#2f5bff;color:#fff;padding:10px 20px;border-radius:10px;text-decoration:none;font-weight:700">Mở trang xác nhận</a></p>'
                '<p style="font-size:12px;color:#6b7685">Sau khi xác minh, bạn có thể nhận bản sao phiếu khám và toa thuốc qua email này. Nếu không phải bạn yêu cầu, hãy bỏ qua thư này.</p></div></div>'
                % html.escape(lien_ket, quote=True))
    tieu, van_ban, ban_html = _ten_van_ban(tieu), _ten_van_ban(van_ban), _ten_html(ban_html)
    m = EmailMessage()
    m["Subject"], m["To"] = tieu, den
    m.set_content(van_ban)
    m.add_alternative(ban_html, subtype="html")
    return m


def dung_thu_ban_sao(den: str, ngay_kham: str, pdf: bytes, ten_tep: str) -> EmailMessage:
    """Thân thư KHÔNG chứa thông tin bệnh án; mọi nội dung nằm trong tệp PDF mã hóa."""
    tieu = "Bản sao phiếu khám và toa thuốc ngày %s - NextGen HMS" % ngay_kham
    van_ban = ("Xin chào quý khách,\n\nĐính kèm là bản sao phiếu khám và toa thuốc ngày %s theo yêu cầu của bạn.\n\n"
               "Tệp PDF được bảo vệ bằng mật khẩu: mật khẩu là NGÀY SINH của người khám, gồm 8 chữ số theo dạng ngày-tháng-năm (ví dụ sinh ngày 05/03/1990 thì mật khẩu là 05031990).\n\n"
               "Vì tệp chứa thông tin sức khỏe, vui lòng không chuyển tiếp cho người khác. Nếu không phải bạn yêu cầu, hãy xóa thư này và báo cho bệnh viện." % ngay_kham)
    ban_html = ('<div style="font-family:Arial,sans-serif;max-width:520px;margin:auto;color:#0a1a2c">'
                '{{DAU}}'
                '<div style="border:1px solid #e3e7f1;border-top:0;padding:20px;border-radius:0 0 12px 12px"><h2 style="margin:0 0 8px;font-size:18px">Bản sao phiếu khám và toa thuốc</h2>'
                '<p>Đính kèm là bản sao phiếu khám và toa thuốc ngày <b>%s</b> theo yêu cầu của bạn.</p>'
                '<p>Tệp PDF được bảo vệ bằng mật khẩu: mật khẩu là <b>ngày sinh</b> của người khám, gồm 8 chữ số dạng ngày-tháng-năm (ví dụ sinh ngày 05/03/1990 thì mật khẩu là 05031990).</p>'
                '<p style="font-size:12px;color:#6b7685">Tệp chứa thông tin sức khỏe, vui lòng không chuyển tiếp cho người khác. Nếu không phải bạn yêu cầu, hãy xóa thư này và báo cho bệnh viện.</p></div></div>'
                % html.escape(ngay_kham))
    tieu, van_ban, ban_html = _ten_van_ban(tieu), _ten_van_ban(van_ban), _ten_html(ban_html)
    m = EmailMessage()
    m["Subject"], m["To"] = tieu, den
    m.set_content(van_ban)
    m.add_alternative(ban_html, subtype="html")
    m.add_attachment(pdf, maintype="application", subtype="pdf", filename=ten_tep)
    return m


def gui_mot(m: EmailMessage) -> bool:
    """Gửi một thư, không ném lỗi."""
    try:
        return _gui(m)
    except Exception as e:  # noqa: BLE001
        log.warning("Không gửi được thư (%s)", type(e).__name__)
        return False
