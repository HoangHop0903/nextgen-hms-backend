"""SePay: thanh toán hóa đơn bằng chuyển khoản ngân hàng (mã QR), SePay báo về bằng webhook. Phần này KHÔNG chạm CSDL ghi và không phụ thuộc cổng bệnh nhân.
Biến môi trường (đặt trên Vercel, KHÔNG nằm trong mã): SEPAY_API_KEY (khóa webhook, bí mật), SEPAY_BANK (tên ngân hàng theo VietQR, ví dụ Vietcombank),
SEPAY_ACCOUNT_NO (số tài khoản nhận), SEPAY_ACCOUNT_NAME (tên chủ tài khoản, tùy chọn, chỉ để hiển thị), SEPAY_PREFIX (tiền tố mã thanh toán, mặc định HMS;
phải trùng cấu hình "Cấu trúc mã thanh toán" trên my.sepay.vn), SEPAY_QR_URL (mặc định https://qr.sepay.vn/img).
Nội dung chuyển khoản = <tiền tố><mã hóa đơn> (ví dụ HMSHD7K2M9QX1). Số tiền, hóa đơn LUÔN lấy từ CSDL; không tin gì từ phía khách."""
import hmac
import logging
import os
import re
from decimal import Decimal
from typing import Optional
from urllib.parse import quote

from fastapi import HTTPException

TIEN_TO_MAC_DINH = "HMS"
_KY_TU_TK = re.compile(r"[A-Za-z0-9]{4,30}")
_NGAN_HANG = re.compile(r"[A-Za-z0-9 ._-]{2,40}")


def _env(k: str, mac: str = "") -> str:
    return os.environ.get(k, mac).strip()


def tien_to() -> str:
    t = re.sub(r"[^A-Z0-9]", "", _env("SEPAY_PREFIX", TIEN_TO_MAC_DINH).upper())
    return t if 2 <= len(t) <= 5 else TIEN_TO_MAC_DINH


KHOA_TOI_THIEU = 24   # khóa ngắn dễ đoán: coi như CHƯA cấu hình (webhook trả 503), buộc đặt khóa dài ngẫu nhiên


def khoa_api() -> str:
    k = _env("SEPAY_API_KEY")
    return k if len(k) >= KHOA_TOI_THIEU else ""


def chuan_tai_khoan(v) -> str:
    """So sánh số tài khoản: bỏ khoảng trắng, gạch, chấm...; GIỮ số 0 ở đầu; không phân biệt hoa thường."""
    return re.sub(r"[^A-Za-z0-9]", "", str(v or "")).upper()


def la_tai_khoan_nhan(*so_tk) -> bool:
    """Một trong các số (accountNumber, subAccount: tài khoản ảo VA) trùng số tài khoản đã cấu hình."""
    cau = chuan_tai_khoan(tai_khoan_nhan())
    return bool(cau) and any(chuan_tai_khoan(x) == cau for x in so_tk if x)


def tai_khoan_nhan() -> str:
    return _env("SEPAY_ACCOUNT_NO")


def cau_hinh() -> dict:
    """Cấu hình để tạo mã QR; thiếu hoặc sai dạng thì 503 TRƯỚC khi tạo bất cứ dữ liệu nào."""
    ngan_hang, so_tk, khoa = _env("SEPAY_BANK"), tai_khoan_nhan(), khoa_api()
    if not ngan_hang or not so_tk or not khoa or not _NGAN_HANG.fullmatch(ngan_hang) or not _KY_TU_TK.fullmatch(so_tk):
        raise HTTPException(status_code=503, detail="Chưa cấu hình cổng thanh toán SePay")
    qr = _env("SEPAY_QR_URL", "https://qr.sepay.vn/img").rstrip("/")
    if not qr.startswith("https://"):
        raise HTTPException(status_code=503, detail="Chưa cấu hình cổng thanh toán SePay")
    return {"ngan_hang": ngan_hang, "so_tk": so_tk, "ten_tk": _env("SEPAY_ACCOUNT_NAME")[:60] or None, "qr": qr, "tien_to": tien_to()}


def da_cau_hinh_that() -> bool:
    """Đã đặt đủ khóa, ngân hàng, số tài khoản hợp lệ: dùng SePay THẬT (khi đó chế độ mô phỏng tự tắt)."""
    try:
        cau_hinh()
        return True
    except HTTPException:
        return False


def mo_phong_bat() -> bool:
    """Thanh toán MÔ PHỎNG (không có tiền thật) chỉ bật khi CHƯA cấu hình SePay thật và biến THANH_TOAN_MO_PHONG khác "0". Cấu hình SePay thật là mô phỏng tự tắt."""
    if _env("THANH_TOAN_MO_PHONG", "1") == "0":
        return False
    co_bien = [k for k in ("SEPAY_API_KEY", "SEPAY_BANK", "SEPAY_ACCOUNT_NO") if _env(k)]
    if co_bien:   # ĐÃ đặt (dù chỉ một) biến SePay thật: coi như đang dùng SePay thật, mô phỏng TẮT (cấu hình sai thì thanh toán báo 503, không mở lối trả giả)
        if not da_cau_hinh_that():
            logging.getLogger(__name__).warning("SePay cấu hình chưa đúng hoặc chưa đủ (%s): thanh toán SePay báo lỗi 503, thanh toán mô phỏng đã TẮT", ", ".join(co_bien))
        return False
    return True


def thong_tin_mo_phong(ma_hoa_don: str, tong_tien) -> dict:
    """Thông tin hiển thị trong hộp thoại thanh toán MÔ PHỎNG: không có QR thật, tài khoản giả. Số tiền và nội dung vẫn do máy chủ quyết."""
    so = Decimal(tong_tien)
    if so <= 0 or so != so.to_integral_value():
        raise HTTPException(status_code=400, detail="Số tiền hóa đơn không hợp lệ để thanh toán")
    return {"moPhong": True, "maHoaDon": ma_hoa_don, "soTien": int(so), "noiDung": noi_dung_chuyen_khoan(ma_hoa_don), "nganHang": "Ngân hàng MÔ PHỎNG", "soTaiKhoan": "0000000000",
            "tenChuTaiKhoan": "NEXTGEN HMS (MÔ PHỎNG)", "qrUrl": None}


def noi_dung_chuyen_khoan(ma_hoa_don: str) -> str:
    return tien_to() + re.sub(r"[^A-Za-z0-9]", "", ma_hoa_don).upper()


def thong_tin_qr(ma_hoa_don: str, tong_tien) -> dict:
    """Thông tin để bệnh nhân chuyển khoản. tong_tien phải là số nguyên đồng dương."""
    so = Decimal(tong_tien)
    if so <= 0 or so != so.to_integral_value():
        raise HTTPException(status_code=400, detail="Số tiền hóa đơn không hợp lệ để thanh toán chuyển khoản")
    c, nd = cau_hinh(), noi_dung_chuyen_khoan(ma_hoa_don)
    url = "%s?acc=%s&bank=%s&amount=%d&des=%s" % (c["qr"], quote(c["so_tk"], safe=""), quote(c["ngan_hang"], safe=""), int(so), quote(nd, safe=""))
    return {"moPhong": False, "maHoaDon": ma_hoa_don, "soTien": int(so), "noiDung": nd, "nganHang": c["ngan_hang"], "soTaiKhoan": c["so_tk"], "tenChuTaiKhoan": c["ten_tk"], "qrUrl": url}


def khoa_dung(header_authorization: Optional[str]) -> bool:
    """Header SePay gửi: 'Authorization: Apikey <khóa>'. So sánh thời gian cố định; chưa cấu hình khóa thì luôn sai."""
    khoa = khoa_api()
    if not khoa or not header_authorization:
        return False
    phan = header_authorization.strip().split(None, 1)
    if len(phan) != 2 or phan[0].lower() != "apikey":
        return False
    return hmac.compare_digest(phan[1].strip().encode("utf-8"), khoa.encode("utf-8"))


def ung_vien_ma_hoa_don(noi_dung: Optional[str], code: Optional[str]) -> tuple:
    """Từ nội dung chuyển khoản (và trường code SePay nhận diện) rút ra các MÃ HÓA ĐƠN có thể. Trả (chinh_xac, lien_chuoi):
    chinh_xac = phần ngay sau tiền tố của một 'từ' (khách giữ nguyên khoảng trắng); lien_chuoi = khi ngân hàng nối hết chữ lại thì cắt 4..10 ký tự sau tiền tố.
    Người gọi chỉ giữ những mã CÓ THẬT trong bảng hóa đơn; ưu tiên chinh_xac."""
    tt = tien_to()
    chinh_xac, lien_chuoi = set(), set()
    for nguon in (noi_dung or "", code or ""):
        up = nguon.upper()
        for tu in re.findall(r"[A-Z0-9]+", up):
            if tu.startswith(tt) and len(tu) > len(tt):
                chinh_xac.add(tu[len(tt):][:10])
        chuoi = re.sub(r"[^A-Z0-9]", "", up)
        for m in re.finditer(re.escape(tt), chuoi):
            duoi = chuoi[m.end():m.end() + 10]
            for k in range(4, len(duoi) + 1):
                lien_chuoi.add(duoi[:k])
    return chinh_xac, lien_chuoi
