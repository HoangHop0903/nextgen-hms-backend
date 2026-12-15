"""Thanh toán SePay (chuyển khoản ngân hàng, mã QR). Luồng: bệnh nhân bấm "Thanh toán" -> POST /patient/payment/sepay_qr trả thông tin chuyển khoản + địa chỉ ảnh QR ->
bệnh nhân chuyển khoản với nội dung <tiền tố><mã hóa đơn> -> SePay gọi POST /public/sepay/webhook (header Authorization: Apikey <khóa>) -> máy chủ đối chiếu rồi ghi nhận.
CHỈ ghi nhận "Đã thanh toán" khi đủ cả: khóa đúng, là tiền VÀO, đúng tài khoản nhận, nội dung khớp ĐÚNG MỘT hóa đơn có thật, số tiền BẰNG TongTien trong CSDL, hóa đơn chưa thanh toán.
Mọi trường hợp lệch (thiếu/thừa tiền, đã thanh toán rồi, không thấy hóa đơn...) đều ghi vào GiaoDichSePay để đối soát, không bao giờ âm thầm bỏ qua.
Mỗi giao dịch SePay chỉ xử lý MỘT lần (khóa chính là mã giao dịch SePay): SePay gửi lặp/phát lại đều trả success mà không tính tiền thêm.
Quản trị: GET /admin/sepay/giao-dich (giao dịch cần đối soát)."""
import logging
import secrets
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.api.v1.patient_portal import (DA_HUY, DA_TT, PaymentReq, _ghi_lich_su, _hoa_don_cua_benh_nhan, get_current_patient)
from app.core import sepay as cong_sepay
from app.core.database import get_db
from app.core.gioi_han import GioiHan, lay_ip
from app.core.thu_dien_tu import gui_phieu
from app.core.tien_ich import bay_gio_vn
from app.core.xac_thuc import lay_tai_khoan_hien_tai
from app.models.models import BenhNhan, DatLichKham, HoaDon, TaiKhoan
from app.models.sepay import GiaoDichSePay

log = logging.getLogger(__name__)
benh_nhan = APIRouter()
cong_khai = APIRouter()
quan_tri = APIRouter()
GIOI_HAN_SAI_KHOA = GioiHan(toi_da=20, cua_so_giay=10 * 60)   # đoán khóa webhook: quá 20 lần sai/10 phút từ một địa chỉ thì chặn
CAN_DOI_SOAT = ("ThuTrung", "ThieuTien", "ThuaTien", "KhongTimThay", "KhongKhop")


# ------------------------------------------------------------------ Bệnh nhân: lấy thông tin chuyển khoản
def _kiem_hoa_don_thanh_toan(db: Session, ma_hoa_don: str, patient: BenhNhan) -> HoaDon:
    """Hóa đơn của chính bệnh nhân này, còn thanh toán trực tuyến được (chưa trả, không phải cận lâm sàng, có tiền, lịch chưa hủy)."""
    hd = _hoa_don_cua_benh_nhan(db, ma_hoa_don.strip(), patient.MaBenhNhan)
    if not hd:
        raise HTTPException(status_code=404, detail="Không tìm thấy hoá đơn")
    if hd.TrangThai == DA_TT:
        raise HTTPException(status_code=400, detail="Hoá đơn đã được thanh toán")
    if hd.LoaiHoaDon == "CLS":   # hóa đơn cận lâm sàng có thể đổi số tiền/bị xóa khi bác sĩ hủy chỉ định: thu tại quầy, không thu trực tuyến
        raise HTTPException(status_code=400, detail="Hóa đơn cận lâm sàng thanh toán tại quầy (tiền mặt). Hãy đến quầy thu ngân.")
    if Decimal(hd.TongTien) <= 0:
        raise HTTPException(status_code=400, detail="Hoá đơn không có số tiền cần thanh toán")
    dl = db.query(DatLichKham).filter(DatLichKham.MaDatLich == hd.MaDatLich).first()
    if dl.TrangThai == DA_HUY:
        raise HTTPException(status_code=409, detail="Lịch hẹn đã hủy, không thể thanh toán")
    return hd


@benh_nhan.post("/payment/sepay_qr")
def tao_qr(req: PaymentReq, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    """Thông tin chuyển khoản. SePay đã cấu hình thật -> QR thật; chưa cấu hình và chế độ MÔ PHỎNG bật -> thông tin giả (moPhong=true); còn lại 503."""
    hd = _kiem_hoa_don_thanh_toan(db, req.MaHoaDon, patient)
    if cong_sepay.da_cau_hinh_that():
        return cong_sepay.thong_tin_qr(hd.MaHoaDon, hd.TongTien)
    if cong_sepay.mo_phong_bat():
        return cong_sepay.thong_tin_mo_phong(hd.MaHoaDon, hd.TongTien)
    return cong_sepay.thong_tin_qr(hd.MaHoaDon, hd.TongTien)   # ném 503 "Chưa cấu hình cổng thanh toán SePay"


@benh_nhan.post("/payment/mo_phong_xac_nhan")
def mo_phong_xac_nhan(req: PaymentReq, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    """Giả lập "đã chuyển khoản": ghi hóa đơn Đã thanh toán với hình thức 'MoPhong' (KHÔNG có tiền thật). Chỉ khi chế độ mô phỏng đang bật (chưa cấu hình SePay thật);
    chỉ hóa đơn CỦA CHÍNH bệnh nhân; số tiền luôn là TongTien trong CSDL. Mỗi hóa đơn chỉ thanh toán một lần (lần hai 409)."""
    if not cong_sepay.mo_phong_bat():
        raise HTTPException(status_code=403, detail="Thanh toán mô phỏng không bật")
    hd = _kiem_hoa_don_thanh_toan(db, req.MaHoaDon, patient)
    # Thứ tự khóa thống nhất: DatLichKham rồi HoaDon; kiểm lại SAU khi khóa (hai lần bấm đồng thời, hủy lịch xen giữa)
    dl = db.query(DatLichKham).filter(DatLichKham.MaDatLich == hd.MaDatLich).with_for_update().first()
    hd = db.query(HoaDon).filter(HoaDon.MaHoaDon == hd.MaHoaDon).with_for_update().first()
    if hd is None or dl is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy hoá đơn")
    if hd.TrangThai == DA_TT:
        raise HTTPException(status_code=409, detail="Hoá đơn đã được thanh toán")
    if dl.TrangThai == DA_HUY:
        raise HTTPException(status_code=409, detail="Lịch hẹn đã hủy, không thể thanh toán")
    tt = cong_sepay.thong_tin_mo_phong(hd.MaHoaDon, hd.TongTien)   # kiểm số tiền hợp lệ (nguyên, dương)
    hd.TrangThai = DA_TT
    hd.PhuongThucThanhToan = "MoPhong"
    hd.NgayThanhToan = max(bay_gio_vn(), hd.NgayLap)
    # dấu vết kiểm toán: mã giao dịch ÂM (không đụng mã thật của SePay), ngân hàng ghi rõ MÔ PHỎNG
    db.add(GiaoDichSePay(MaSePay=-(secrets.randbelow(10 ** 15) + 1), MaHoaDon=hd.MaHoaDon, SoTien=tt["soTien"], NoiDung=tt["noiDung"], NganHang="MÔ PHỎNG", SoTaiKhoan=tt["soTaiKhoan"],
                         KetQua="DaThanhToan", GhiChu="Thanh toán mô phỏng, không có tiền thật", NgayNhan=bay_gio_vn()))
    db.commit()
    if hd.LoaiHoaDon == "Khám":
        gui_phieu(db, dl.MaDatLich, "da_thanh_toan")   # thư xác nhận; lỗi gửi thư được nuốt
    return {"message": "Thanh toán mô phỏng thành công", "maHoaDon": hd.MaHoaDon, "trangThai": DA_TT, "moPhong": True}


# ------------------------------------------------------------------ SePay gọi về
def _xac_thuc(request: Request):
    """Chưa cấu hình khóa hoặc số tài khoản nhận -> 503 (không nhận gì). Khóa ĐÚNG luôn được qua (kẻ dò khóa không chặn được SePay thật);
    khóa SAI -> đếm theo địa chỉ, quá giới hạn thì 429, còn lại 401."""
    if not cong_sepay.khoa_api() or not cong_sepay.tai_khoan_nhan():
        raise HTTPException(status_code=503, detail="Chưa cấu hình cổng thanh toán SePay")
    if cong_sepay.khoa_dung(request.headers.get("authorization")):
        return
    ip = lay_ip(request)
    GIOI_HAN_SAI_KHOA.chan_neu_vuot(ip)
    GIOI_HAN_SAI_KHOA.ghi(ip)
    raise HTTPException(status_code=401, detail="Sai khóa xác thực")


class WebhookReq(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: int = Field(ge=0, le=9_000_000_000_000_000_000)
    gateway: Optional[str] = None
    transactionDate: Optional[str] = None
    accountNumber: Optional[str] = None
    subAccount: Optional[str] = None   # tài khoản ảo (VA) nếu có
    code: Optional[str] = None
    content: Optional[str] = None
    transferType: str
    transferAmount: int = Field(gt=0, le=1_000_000_000_000)
    referenceCode: Optional[str] = None


def _chuoi(v, n: int) -> str:
    return " ".join(str(v or "").split())[:n]


def xu_ly_giao_dich(db: Session, p: WebhookReq) -> str:
    """Xử lý MỘT giao dịch SePay trong MỘT giao dịch CSDL; trả KetQua. Lỗi bất ngờ -> ném ra (SePay sẽ gửi lại, vẫn không tính trùng vì chưa commit)."""
    ghi = (pg_insert(GiaoDichSePay).values(MaSePay=p.id, SoTien=p.transferAmount, NoiDung=_chuoi(p.content, 300), NganHang=_chuoi(p.gateway, 60), SoTaiKhoan=_chuoi(p.accountNumber, 40),
                                           ThoiGianGD=_chuoi(p.transactionDate, 30), MaThamChieu=_chuoi(p.referenceCode, 80), KetQua="BoQua", NgayNhan=bay_gio_vn())
           .on_conflict_do_nothing(index_elements=[GiaoDichSePay.MaSePay]).returning(GiaoDichSePay.MaSePay))
    if db.execute(ghi).first() is None:   # mã giao dịch này đã xử lý (SePay gửi lại): không làm gì thêm
        db.rollback()
        return "TrungLap"
    gd = db.get(GiaoDichSePay, p.id)

    def xong(ket_qua: str, ghi_chu: str = "", ma_hd: Optional[str] = None) -> str:
        gd.KetQua, gd.GhiChu, gd.MaHoaDon = ket_qua, ghi_chu[:300] or None, ma_hd
        db.commit()
        if ket_qua in CAN_DOI_SOAT:
            log.warning("CẦN ĐỐI SOÁT SePay: giao dịch %s, %d đồng, kết quả %s, hóa đơn %s. %s", p.id, p.transferAmount, ket_qua, ma_hd, ghi_chu)
        return ket_qua

    if (p.transferType or "").strip().lower() != "in":
        return xong("BoQua", "Không phải tiền vào")
    if not cong_sepay.la_tai_khoan_nhan(p.accountNumber, p.subAccount):   # tiền vào một tài khoản khác (hoặc số cấu hình lệch): KHÔNG bỏ qua im lặng, đưa vào danh sách đối soát
        return xong("KhongKhop", "Tiền vào tài khoản khác tài khoản đã cấu hình (%s)" % _chuoi(p.accountNumber, 40))

    chinh_xac, lien_chuoi = cong_sepay.ung_vien_ma_hoa_don(p.content, p.code)
    tim = lambda ds: sorted(m for (m,) in db.query(HoaDon.MaHoaDon).filter(HoaDon.MaHoaDon.in_(list(ds))).all()) if ds else []
    khop = tim(chinh_xac) or tim(lien_chuoi)
    if not khop:
        return xong("KhongTimThay", "Nội dung chuyển khoản không có mã hóa đơn nào còn tồn tại")
    if len(khop) > 1:
        return xong("KhongKhop", "Nội dung khớp nhiều hóa đơn: " + ", ".join(khop))
    ma_hd = khop[0]

    # Thứ tự khóa thống nhất toàn hệ thống: DatLichKham rồi HoaDon (hủy lịch, thu tiền mặt, VNPay cũng vậy) để không bế tắc.
    ma_dl = db.query(HoaDon.MaDatLich).filter(HoaDon.MaHoaDon == ma_hd).scalar()
    dl = db.query(DatLichKham).filter(DatLichKham.MaDatLich == ma_dl).with_for_update().first() if ma_dl else None
    hd = db.query(HoaDon).filter(HoaDon.MaHoaDon == ma_hd).with_for_update().first()
    if hd is None or dl is None:
        return xong("KhongTimThay", "Hóa đơn không còn tồn tại", ma_hd)
    tong = Decimal(hd.TongTien)

    if hd.TrangThai == DA_TT:
        # Đã thanh toán từ trước (tiền mặt, VNPay hoặc một giao dịch SePay khác): lần chuyển này là THỪA. KHÔNG gắn dấu vào danh sách hoàn tiền của nhân viên
        # (danh sách đó là theo hóa đơn, một lần, đúng TongTien: sai khi bị chuyển trùng nhiều lần hoặc lệch số tiền). Mỗi khoản là MỘT dòng GiaoDichSePay
        # với số tiền thật, quản trị hoàn ở ngân hàng rồi bấm "đã xử lý" từng dòng.
        _ghi_lich_su(db, dl.MaDatLich, "CẦN ĐỐI SOÁT: SePay nhận thêm %d đồng cho hóa đơn %s đã thanh toán (hóa đơn %d đồng), giao dịch %d; quản trị hoàn tiền ở trang Đối soát SePay" % (p.transferAmount, hd.MaHoaDon, int(tong), p.id), dl.TrangThai)
        return xong("ThuTrung", "Hóa đơn đã thanh toán bằng %s; nhận thêm %d đồng (hóa đơn %d đồng)" % (hd.PhuongThucThanhToan, p.transferAmount, int(tong)), ma_hd)
    if hd.LoaiHoaDon == "CLS":
        _ghi_lich_su(db, dl.MaDatLich, "CẦN ĐỐI SOÁT: SePay nhận %d đồng cho hóa đơn cận lâm sàng %s (chỉ thu tại quầy), chưa ghi nhận thanh toán" % (p.transferAmount, hd.MaHoaDon), dl.TrangThai)
        return xong("KhongKhop", "Hóa đơn cận lâm sàng chỉ thu tại quầy", ma_hd)
    if Decimal(p.transferAmount) != tong:
        kq = "ThieuTien" if Decimal(p.transferAmount) < tong else "ThuaTien"
        _ghi_lich_su(db, dl.MaDatLich, "CẦN ĐỐI SOÁT: SePay nhận %d đồng nhưng hóa đơn %s cần %d đồng, chưa ghi nhận thanh toán" % (p.transferAmount, hd.MaHoaDon, int(tong)), dl.TrangThai)
        return xong(kq, "Nhận %d đồng, hóa đơn cần %d đồng" % (p.transferAmount, int(tong)), ma_hd)

    hd.TrangThai = DA_TT
    hd.PhuongThucThanhToan = "SePay"
    hd.NgayThanhToan = max(bay_gio_vn(), hd.NgayLap)
    can_hoan_tien = dl.TrangThai == DA_HUY
    if can_hoan_tien:   # tiền đã thật sự chuyển nên vẫn ghi nhận; ghi dấu để nhân viên hoàn tiền (GET /staff/refunds-needed)
        _ghi_lich_su(db, dl.MaDatLich, "CẦN HOÀN TIỀN: thanh toán đến sau khi hủy lịch", DA_HUY)
    ket = xong("DaThanhToan", "", ma_hd)
    if not can_hoan_tien and hd.LoaiHoaDon == "Khám":
        gui_phieu(db, dl.MaDatLich, "da_thanh_toan")   # thư xác nhận; mọi lỗi gửi thư đều được nuốt, không ảnh hưởng thanh toán
    return ket


@cong_khai.post("/sepay/webhook", dependencies=[Depends(_xac_thuc)])
def webhook(req: WebhookReq, db: Session = Depends(get_db)):
    xu_ly_giao_dich(db, req)
    return {"success": True}   # SePay chỉ coi là thành công khi nhận đúng {"success": true} (HTTP 200/201)


# ------------------------------------------------------------------ Quản trị: giao dịch cần đối soát
def _dong(r: GiaoDichSePay) -> dict:
    return {"maSePay": r.MaSePay, "maHoaDon": r.MaHoaDon, "soTien": r.SoTien, "noiDung": r.NoiDung, "nganHang": r.NganHang, "ketQua": r.KetQua, "ghiChu": r.GhiChu,
            "thoiGian": r.ThoiGianGD, "ngayNhan": r.NgayNhan.isoformat() if r.NgayNhan else None, "canXuLy": r.KetQua in CAN_DOI_SOAT and not r.DaXuLy,
            "daXuLy": bool(r.DaXuLy), "ngayXuLy": r.NgayXuLy.isoformat() if r.NgayXuLy else None, "ghiChuXuLy": r.GhiChuXuLy}


@quan_tri.get("/sepay/giao-dich")
def ds_giao_dich(chi_can_xu_ly: bool = Query(True, alias="chiCanXuLy"), trang: int = Query(1, ge=1), so_dong: int = Query(100, ge=1, le=200, alias="soDong"), db: Session = Depends(get_db)):
    """Giao dịch SePay đã nhận. Mặc định chỉ các giao dịch CẦN XỬ LÝ (thu trùng, sai số tiền, không thấy hóa đơn, không khớp) mà quản trị CHƯA đánh dấu đã xử lý."""
    q = db.query(GiaoDichSePay)
    if chi_can_xu_ly:
        q = q.filter(GiaoDichSePay.KetQua.in_(CAN_DOI_SOAT), GiaoDichSePay.DaXuLy.is_(False))
    rows = q.order_by(GiaoDichSePay.NgayNhan.desc(), GiaoDichSePay.MaSePay.desc()).offset((trang - 1) * so_dong).limit(so_dong).all()
    return [_dong(r) for r in rows]


class XuLyReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    GhiChu: Optional[str] = Field(default=None, max_length=200)


@quan_tri.put("/sepay/giao-dich/{ma_sepay}/da-xu-ly")
def da_xu_ly(ma_sepay: int, req: Optional[XuLyReq] = None, db: Session = Depends(get_db), tk: TaiKhoan = Depends(lay_tai_khoan_hien_tai)):
    """Quản trị ghi nhận ĐÃ đối soát/hoàn tiền xong cho MỘT giao dịch (việc chuyển tiền làm ngoài hệ thống). Mỗi giao dịch chỉ đánh dấu một lần (lần hai 409)."""
    if not 0 <= ma_sepay <= 9_000_000_000_000_000_000:
        raise HTTPException(status_code=404, detail="Không tìm thấy giao dịch")
    r = db.query(GiaoDichSePay).filter(GiaoDichSePay.MaSePay == ma_sepay).with_for_update().first()
    if r is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy giao dịch")
    if r.KetQua not in CAN_DOI_SOAT:
        raise HTTPException(status_code=409, detail="Giao dịch này không cần xử lý")
    if r.DaXuLy:
        raise HTTPException(status_code=409, detail="Giao dịch này đã được đánh dấu xử lý trước đó")
    r.DaXuLy, r.NgayXuLy, r.NguoiXuLy = True, bay_gio_vn(), tk.MaTaiKhoan
    r.GhiChuXuLy = " ".join(((req.GhiChu if req else None) or "").split())[:200] or None
    db.commit()
    return _dong(r)
