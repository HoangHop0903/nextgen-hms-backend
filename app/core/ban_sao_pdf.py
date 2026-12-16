"""Tạo PDF bản sao phiếu khám + toa thuốc, MÃ HÓA bằng mật khẩu (ngày sinh ddmmyyyy). Chỉ chứa thông tin phiếu khám và đơn thuốc của chính bệnh nhân,
KHÔNG có ghi chú nội bộ, mã nội bộ hay thông tin của bệnh nhân khác. Font DejaVu (app/assets/fonts, giấy phép tự do) để có đủ dấu tiếng Việt."""
import datetime
import io
import os
import secrets

from fpdf import FPDF
from fpdf.enums import AccessPermission, EncryptionMethod, XPos, YPos

from app.core import thuong_hieu

FONT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "fonts")
XANH = (47, 91, 255)
XAM = (96, 108, 130)
DEN = (15, 31, 51)


def mat_khau_tu_ngay_sinh(ngay_sinh: datetime.date) -> str:
    return ngay_sinh.strftime("%d%m%Y")


def _ngay(d) -> str:
    if d is None:
        return "—"
    try:
        return d.strftime("%d/%m/%Y")
    except Exception:  # noqa: BLE001
        return str(d)[:10]


def _chu(v) -> str:
    v = (str(v).strip() if v is not None else "")
    return v if v else "—"


class _PDF(FPDF):
    ten_he_thong = thuong_hieu.MAC_DINH

    def footer(self):
        self.set_y(-14)
        self.set_font("DV", "", 7.5)
        self.set_text_color(*XAM)
        self.multi_cell(0, 3.6, "Bản sao in từ hệ thống %s, chỉ có giá trị tham khảo, không thay thế hồ sơ gốc của bệnh viện. Trang %d" % (self.ten_he_thong, self.page_no()),
                        align="C", new_x=XPos.LMARGIN, new_y=YPos.NEXT)


def tao_pdf(bn, pk: dict, don: list, ten_bac_si: str, mat_khau: str) -> bytes:
    """bn: BenhNhan (HoTen, NgaySinh, GioiTinh); pk: dict phiếu khám từ lich_su_kham; don: danh sách thuốc [{TenThuoc, SoLuong, LieuDung, SoNgayDung}]; trả về bytes PDF đã mã hóa AES-256."""
    ten = thuong_hieu.ten()
    pdf = _PDF(format="A4")
    pdf.ten_he_thong = ten
    pdf.add_font("DV", "", os.path.join(FONT_DIR, "DejaVuSans.ttf"))
    pdf.add_font("DV", "B", os.path.join(FONT_DIR, "DejaVuSans-Bold.ttf"))
    pdf.set_auto_page_break(auto=True, margin=18)
    pdf.set_margins(16, 14, 16)
    pdf.set_title("Bản sao phiếu khám")
    pdf.set_author(ten)
    pdf.add_page()
    # tiêu đề
    pdf.set_fill_color(*XANH)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("DV", "B", 15)
    x0, y0 = pdf.get_x(), pdf.get_y()
    logo = thuong_hieu.logo_bytes()
    da_logo = False
    if logo:   # logo lỗi/định dạng lạ thì bỏ qua, chỉ in tên
        try:
            pdf.cell(0, 12, "", fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.set_fill_color(255, 255, 255)
            pdf.rect(x0 + 1.5, y0 + 1, 10, 10, style="F")   # nền trắng để logo nhiều màu nổi trên dải xanh
            pdf.set_fill_color(*XANH)
            pdf.image(io.BytesIO(logo[0]), x=x0 + 2, y=y0 + 1.5, h=9)
            da_logo = True
        except Exception:
            pdf.set_xy(x0, y0)
    if da_logo:
        pdf.set_xy(x0 + 14, y0)
        pdf.cell(0, 12, ten, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    else:
        pdf.cell(0, 12, "  " + ten, fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(3)
    pdf.set_text_color(*DEN)
    pdf.set_font("DV", "B", 14)
    pdf.cell(0, 8, "BẢN SAO PHIẾU KHÁM BỆNH", new_x=XPos.LMARGIN, new_y=YPos.NEXT, align="C")
    pdf.set_font("DV", "", 9)
    pdf.set_text_color(*XAM)
    pdf.cell(0, 5, "Mã phiếu khám: %s    Ngày lập bản sao: %s" % (pk.get("MaPhieuKham", ""), _ngay(datetime.date.today())), new_x=XPos.LMARGIN, new_y=YPos.NEXT, align="C")
    pdf.ln(4)

    def muc(tieu_de):
        pdf.set_font("DV", "B", 10.5)
        pdf.set_text_color(*XANH)
        pdf.cell(0, 7, tieu_de.upper(), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_draw_color(*XANH)
        pdf.line(pdf.get_x(), pdf.get_y(), pdf.get_x() + 178, pdf.get_y())
        pdf.ln(2)
        pdf.set_text_color(*DEN)

    def dong(nhan, gia_tri):
        pdf.set_font("DV", "B", 9.5)
        pdf.cell(42, 6, nhan, new_x=XPos.RIGHT, new_y=YPos.TOP)
        pdf.set_font("DV", "", 9.5)
        pdf.multi_cell(0, 6, _chu(gia_tri), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    muc("Thông tin người khám")
    dong("Họ và tên", bn.HoTen)
    dong("Ngày sinh", _ngay(bn.NgaySinh))
    dong("Giới tính", bn.GioiTinh)
    pdf.ln(3)
    muc("Thông tin lượt khám")
    dong("Ngày khám", _ngay(pk.get("NgayKham")))
    dong("Bác sĩ khám", ten_bac_si)
    dong("Triệu chứng", pk.get("TrieuChung"))
    dong("Chẩn đoán", pk.get("ChanDoan"))
    dong("Mã bệnh ICD-10", pk.get("MaICD"))
    dong("Kết luận", pk.get("KetLuan"))
    dong("Hướng xử trí", pk.get("HuongXuTri"))
    dong("Lời dặn của bác sĩ", pk.get("LoiDan"))
    dong("Ngày tái khám", _ngay(pk.get("NgayTaiKham")) if pk.get("NgayTaiKham") else "Không hẹn")
    pdf.ln(3)
    muc("Toa thuốc")
    if not don:
        pdf.set_font("DV", "", 9.5)
        pdf.cell(0, 6, "Lượt khám này không kê thuốc.", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    else:
        rong = (66, 22, 66, 24)
        pdf.set_font("DV", "B", 9)
        pdf.set_fill_color(235, 239, 255)
        for t, w in zip(("Thuốc", "Số lượng", "Liều dùng", "Số ngày"), rong):
            pdf.cell(w, 7, " " + t, border=1, fill=True, new_x=XPos.RIGHT, new_y=YPos.TOP)
        pdf.ln(7)
        pdf.set_font("DV", "", 9)
        for t in don:
            vals = (_chu(t.get("TenThuoc")), str(t.get("SoLuong") if t.get("SoLuong") is not None else "—"), _chu(t.get("LieuDung")), str(t.get("SoNgayDung") if t.get("SoNgayDung") is not None else "—"))
            # chiều cao dòng theo ô dài nhất
            dong_cao = max(6, max(pdf.multi_cell(w - 2, 5, v, dry_run=True, output="LINES") and len(pdf.multi_cell(w - 2, 5, v, dry_run=True, output="LINES")) * 5 + 1 for v, w in zip(vals, rong)))
            if pdf.get_y() + dong_cao > 275:
                pdf.add_page()
            y0, x0 = pdf.get_y(), pdf.get_x()
            for v, w in zip(vals, rong):
                pdf.set_xy(x0, y0)
                pdf.multi_cell(w, 5, " " + v, border=0, new_x=XPos.RIGHT, new_y=YPos.TOP, max_line_height=5)
                pdf.rect(x0, y0, w, dong_cao)
                x0 += w
            pdf.set_xy(16, y0 + dong_cao)
    pdf.ln(4)
    pdf.set_font("DV", "", 8.5)
    pdf.set_text_color(*XAM)
    pdf.multi_cell(0, 4.5, "Hãy dùng thuốc đúng chỉ định của bác sĩ. Nếu có dấu hiệu bất thường, liên hệ bệnh viện hoặc đến cơ sở y tế gần nhất.", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_encryption(owner_password=secrets.token_hex(16), user_password=mat_khau, encryption_method=EncryptionMethod.AES_256,
                       permissions=AccessPermission.PRINT_LOW_RES | AccessPermission.PRINT_HIGH_RES, encrypt_metadata=True)
    return bytes(pdf.output())
