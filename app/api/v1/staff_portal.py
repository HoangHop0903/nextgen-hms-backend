"""Cổng nhân viên: duyệt lịch, tiếp nhận, thu tiền mặt, trả lời yêu cầu hỗ trợ."""
import datetime

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import OAuth2PasswordBearer
from pydantic import BaseModel, Field
from sqlalchemy import desc, func
from sqlalchemy.orm import Session

from app.core.dat_lich import doi_trang_thai, khoa_lich_phong, ma_lich_phong_cua
from app.core.database import get_db
from app.core.tien_ich import bay_gio_vn, tao_ma
from app.core.xac_thuc import tai_khoan_tu_token, yeu_cau_vai_tro
from app.models.models import (BacSi, BenhNhan, CaKham, DatLichKham, HoaDon, LichLamViec, LichPhongKham, NhanVien, PhanHoiHoTro,
                               PhieuTiepNhan, YeuCauHoTro)

router = APIRouter()
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login")


def get_current_staff(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)) -> NhanVien:
    tk = tai_khoan_tu_token(token, db)
    if (tk.VaiTro or '').upper() != 'NHANVIEN':
        raise HTTPException(status_code=403, detail='Chỉ tài khoản nhân viên mới dùng được chức năng này')
    nv = db.query(NhanVien).filter(NhanVien.MaTaiKhoan == tk.MaTaiKhoan).first()
    if not nv:
        raise HTTPException(status_code=404, detail="Không tìm thấy hồ sơ nhân viên")
    if not nv.TrangThai:
        raise HTTPException(status_code=403, detail="Hồ sơ nhân viên đã bị khóa")
    return nv


@router.get("/me")
def get_my_info(staff: NhanVien = Depends(get_current_staff)):
    return {"MaNhanVien": staff.MaNhanVien, "HoTen": staff.HoTen, "ChucVu": staff.ChucVu, "SDT": staff.SDT, "AnhDaiDien": staff.AnhDaiDien}


@router.get("/bookings")
def get_all_bookings(db: Session = Depends(get_db), staff: NhanVien = Depends(get_current_staff)):
    tu_ngay = bay_gio_vn().date() - datetime.timedelta(days=7)
    rows = (db.query(DatLichKham, BenhNhan, BacSi.HoTen, LichPhongKham.NgayKham, CaKham.TenCa)
            .join(BenhNhan, BenhNhan.MaBenhNhan == DatLichKham.MaBenhNhan)
            .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
            .join(BacSi, BacSi.MaBacSi == LichLamViec.MaBacSi)
            .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
            .join(CaKham, CaKham.MaCaKham == LichPhongKham.MaCaKham)
            .filter(LichPhongKham.NgayKham >= tu_ngay).order_by(desc(DatLichKham.NgayDat)).all())
    hd = {}
    if rows:
        for h in db.query(HoaDon).filter(HoaDon.MaDatLich.in_([r[0].MaDatLich for r in rows]), HoaDon.LoaiHoaDon == "Khám"):
            hd[h.MaDatLich] = h
    return [{"MaDatLich": b.MaDatLich, "TenBenhNhan": bn.HoTen, "SDT": bn.SDT, "BacSi": ten_bs, "NgayKham": ngay, "CaKham": ca,
             "KhungGio": b.KhungGio.strftime("%H:%M"), "LyDoKham": b.LyDoKham, "TrangThai": b.TrangThai, "NgayDat": b.NgayDat,
             "LoaiDat": b.LoaiDat, "MaHoaDonKham": hd[b.MaDatLich].MaHoaDon if b.MaDatLich in hd else None,
             "TrangThaiThanhToan": hd[b.MaDatLich].TrangThai if b.MaDatLich in hd else None,
             "TongTienKham": float(hd[b.MaDatLich].TongTien) if b.MaDatLich in hd else None}
            for b, bn, ten_bs, ngay, ca in rows]


class UpdateStatusRequest(BaseModel):
    status: str


@router.put("/bookings/{ma_dat_lich}/status")
def update_booking_status(ma_dat_lich: str, req: UpdateStatusRequest, db: Session = Depends(get_db), staff: NhanVien = Depends(get_current_staff)):
    booking = db.query(DatLichKham).filter(DatLichKham.MaDatLich == ma_dat_lich).first()
    if not booking:
        raise HTTPException(status_code=404, detail="Không tìm thấy mã đặt lịch")
    doi_trang_thai(db, booking, req.status, "Nhân viên %s đổi trạng thái" % staff.MaNhanVien)
    db.commit()
    return {"message": "Đã chuyển trạng thái thành %s" % req.status}


class ReceptionRequest(BaseModel):
    MaDatLich: str


@router.post("/reception")
def create_reception(req: ReceptionRequest, staff: NhanVien = Depends(get_current_staff), db: Session = Depends(get_db)):
    booking = db.query(DatLichKham).filter(DatLichKham.MaDatLich == req.MaDatLich).first()
    if not booking:
        raise HTTPException(status_code=404, detail="Không tìm thấy lịch")
    ma_lp = ma_lich_phong_cua(db, booking)
    khoa_lich_phong(db, ma_lp)  # cùng khóa với trigger: số thứ tự không trùng khi nhiều nhân viên tiếp nhận cùng lúc
    db.refresh(booking)
    if booking.TrangThai != "Đã xác nhận":
        raise HTTPException(status_code=400, detail="Chỉ có thể tiếp nhận lịch đã xác nhận")
    bay_gio = bay_gio_vn()
    ngay_kham = db.query(LichPhongKham.NgayKham).filter(LichPhongKham.MaLichPhong == ma_lp).scalar()
    if ngay_kham != bay_gio.date():
        raise HTTPException(status_code=409, detail="Chỉ tiếp nhận trong đúng ngày khám (%s)" % ngay_kham.strftime("%d/%m/%Y"))
    if booking.LoaiDat == "Online" and not db.query(HoaDon.MaHoaDon).filter(
            HoaDon.MaDatLich == booking.MaDatLich, HoaDon.LoaiHoaDon == "Khám", HoaDon.TrangThai == "Đã thanh toán").first():
        raise HTTPException(status_code=409, detail="Lịch đặt online phải thanh toán phí khám trước khi tiếp nhận")
    so_thu_tu = (db.query(func.coalesce(func.max(PhieuTiepNhan.SoThuTu), 0))
                 .join(DatLichKham, DatLichKham.MaDatLich == PhieuTiepNhan.MaDatLich)
                 .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
                 .filter(LichLamViec.MaLichPhong == ma_lp).scalar()) + 1
    ptn = PhieuTiepNhan(MaPhieuTiepNhan=tao_ma("TN"), MaDatLich=booking.MaDatLich, MaNhanVien=staff.MaNhanVien, NgayTiepNhan=bay_gio,
                        SoThuTu=so_thu_tu, TrangThai="Chờ khám")
    db.add(ptn)
    db.commit()  # trigger CSDL chuyển lượt đặt sang 'Đã tiếp nhận' (RB-42)
    return {"message": "Tiếp nhận thành công", "SoThuTu": so_thu_tu, "MaPhieuTiepNhan": ptn.MaPhieuTiepNhan}


@router.put("/invoices/{ma_hoa_don}/cash")
def thu_tien_mat(ma_hoa_don: str, db: Session = Depends(get_db), staff: NhanVien = Depends(get_current_staff)):
    """Ghi nhận bệnh nhân đã trả tiền mặt tại quầy. Khóa dòng hóa đơn: bấm hai lần không ghi hai lần."""
    # Thứ tự khóa thống nhất: DatLichKham rồi HoaDon (cùng thứ tự với hủy lịch và thanh toán VNPay) để không bế tắc.
    ma_dl = db.query(HoaDon.MaDatLich).filter(HoaDon.MaHoaDon == ma_hoa_don).scalar()
    dl = db.query(DatLichKham).filter(DatLichKham.MaDatLich == ma_dl).with_for_update().first() if ma_dl else None
    hd = db.query(HoaDon).filter(HoaDon.MaHoaDon == ma_hoa_don).with_for_update().first()
    if not hd or dl is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy hóa đơn")
    if hd.TrangThai == "Đã thanh toán":
        raise HTTPException(status_code=409, detail="Hóa đơn đã được thanh toán")
    if dl.TrangThai == "Đã hủy":
        raise HTTPException(status_code=409, detail="Lịch hẹn đã hủy, không thu tiền")
    hd.TrangThai = "Đã thanh toán"
    hd.PhuongThucThanhToan = "TienMat"
    hd.NgayThanhToan = max(bay_gio_vn(), hd.NgayLap)
    db.commit()
    return {"message": "Đã ghi nhận thanh toán tiền mặt", "MaHoaDon": hd.MaHoaDon, "TongTien": float(hd.TongTien)}


@router.get("/refunds-needed")
def refunds_needed(db: Session = Depends(get_db), tk=Depends(yeu_cau_vai_tro("NHANVIEN", "ADMIN"))):
    """Hóa đơn đã thu tiền nhưng lượt đặt đã hủy (tiền VNPay về sau khi hủy): cần hoàn tiền cho bệnh nhân."""
    rows = (db.query(HoaDon, DatLichKham, BenhNhan)
            .join(DatLichKham, DatLichKham.MaDatLich == HoaDon.MaDatLich)
            .join(BenhNhan, BenhNhan.MaBenhNhan == DatLichKham.MaBenhNhan)
            .filter(HoaDon.TrangThai == "Đã thanh toán", DatLichKham.TrangThai == "Đã hủy")
            .order_by(HoaDon.NgayThanhToan).all())
    return [{"MaHoaDon": h.MaHoaDon, "MaDatLich": h.MaDatLich, "LoaiHoaDon": h.LoaiHoaDon, "TongTien": float(h.TongTien or 0),
             "PhuongThucThanhToan": h.PhuongThucThanhToan, "NgayThanhToan": h.NgayThanhToan, "MaBenhNhan": bn.MaBenhNhan,
             "TenBenhNhan": bn.HoTen, "SDT": bn.SDT} for h, dl, bn in rows]


# --- QUẢN LÝ YÊU CẦU HỖ TRỢ ---
@router.get("/support-requests")
def get_support_requests(db: Session = Depends(get_db), staff: NhanVien = Depends(get_current_staff)):
    rows = db.query(YeuCauHoTro, BenhNhan).join(BenhNhan, BenhNhan.MaBenhNhan == YeuCauHoTro.MaBenhNhan).order_by(desc(YeuCauHoTro.NgayGui)).all()
    phan_hoi = {}
    for ph in db.query(PhanHoiHoTro).order_by(PhanHoiHoTro.NgayPhanHoi):
        phan_hoi[ph.MaYeuCau] = ph  # lấy phản hồi mới nhất
    return [{"MaYeuCau": r.MaYeuCau, "TenBenhNhan": bn.HoTen, "SDT": bn.SDT, "NoiDung": r.NoiDung, "NgayGui": r.NgayGui,
             "TrangThai": r.TrangThai, "PhanHoi": phan_hoi[r.MaYeuCau].NoiDung if r.MaYeuCau in phan_hoi else None} for r, bn in rows]


class ReplySupportReq(BaseModel):
    NoiDung: str = Field(min_length=1, max_length=500)


@router.post("/support-requests/{ma_yeu_cau}/reply")
def reply_support_request(ma_yeu_cau: str, req: ReplySupportReq, db: Session = Depends(get_db), staff: NhanVien = Depends(get_current_staff)):
    yc = db.query(YeuCauHoTro).filter(YeuCauHoTro.MaYeuCau == ma_yeu_cau).first()
    if not yc:
        raise HTTPException(status_code=404, detail="Không tìm thấy yêu cầu")
    db.add(PhanHoiHoTro(MaPhanHoi=tao_ma("PH"), MaYeuCau=ma_yeu_cau, MaNhanVien=staff.MaNhanVien, NoiDung=req.NoiDung.strip(),
                        NgayPhanHoi=max(bay_gio_vn(), yc.NgayGui)))
    yc.TrangThai = "DaPhanHoi"
    db.commit()
    return {"message": "Đã phản hồi thành công"}
