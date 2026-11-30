"""Cổng bác sĩ: lịch khám, phiếu khám, kê đơn (kèm hóa đơn thuốc), tra cứu bệnh nhân của mình."""
import datetime
from decimal import Decimal
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import OAuth2PasswordBearer
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.ho_so import chi_tiet_benh_nhan
from app.core.tien_ich import bay_gio_vn, tao_ma
from app.core.xac_thuc import tai_khoan_tu_token
from app.models.models import (BacSi, BenhNhan, CaKham, ChiTietDonThuoc, ChiTietHoaDon, DatLichKham, DonThuoc, HoaDon,
                               LichLamViec, LichPhongKham, PhieuKham, PhieuTiepNhan, Thuoc)

router = APIRouter()
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login")

DA_TIEP_NHAN = "Đã tiếp nhận"


def get_current_doctor(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)) -> BacSi:
    tk = tai_khoan_tu_token(token, db)
    if (tk.VaiTro or '').upper() != 'BACSI':
        raise HTTPException(status_code=403, detail='Chỉ tài khoản bác sĩ mới dùng được chức năng này')
    bs = db.query(BacSi).filter(BacSi.MaTaiKhoan == tk.MaTaiKhoan).first()
    if not bs:
        raise HTTPException(status_code=404, detail="Không tìm thấy hồ sơ bác sĩ")
    if not bs.TrangThai:
        raise HTTPException(status_code=403, detail="Hồ sơ bác sĩ đã bị khóa")
    return bs


@router.get("/me")
def get_my_info(doctor: BacSi = Depends(get_current_doctor)):
    return {"MaBacSi": doctor.MaBacSi, "HoTen": doctor.HoTen, "HocVi": doctor.HocVi, "SDT": doctor.SDT, "AnhDaiDien": doctor.AnhDaiDien}


@router.get("/schedule")
def get_schedule(doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    rows = (db.query(DatLichKham, BenhNhan, LichPhongKham, CaKham, PhieuKham.MaPhieuKham)
            .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
            .join(BenhNhan, BenhNhan.MaBenhNhan == DatLichKham.MaBenhNhan)
            .join(LichPhongKham, LichPhongKham.MaLichPhong == LichLamViec.MaLichPhong)
            .join(CaKham, CaKham.MaCaKham == LichPhongKham.MaCaKham)
            .outerjoin(PhieuTiepNhan, PhieuTiepNhan.MaDatLich == DatLichKham.MaDatLich)
            .outerjoin(PhieuKham, PhieuKham.MaPhieuTiepNhan == PhieuTiepNhan.MaPhieuTiepNhan)
            .filter(LichLamViec.MaBacSi == doctor.MaBacSi, DatLichKham.TrangThai.in_(["Đã xác nhận", DA_TIEP_NHAN, "Hoàn thành"]))
            .order_by(LichPhongKham.NgayKham, DatLichKham.KhungGio).all())
    return [{"MaDatLich": b.MaDatLich, "MaBenhNhan": b.MaBenhNhan, "TenBenhNhan": bn.HoTen, "GioiTinh": bn.GioiTinh, "NgayKham": lp.NgayKham,
             "CaKham": ca.TenCa, "KhungGio": b.KhungGio.strftime("%H:%M"), "LyDoKham": b.LyDoKham, "TrangThai": b.TrangThai,
             "MaPhieuKham": ma_pk} for b, bn, lp, ca, ma_pk in rows]


# Bác sĩ chỉ chọn thuốc có sẵn đang hoạt động; thêm thuốc và đặt giá là việc của quản trị (admin_portal).
@router.get("/medicines")
def get_medicines(doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    return [{"MaThuoc": t.MaThuoc, "TenThuoc": t.TenThuoc, "DonViTinh": t.DonViTinh} for t in db.query(Thuoc).filter(Thuoc.TrangThai.is_(True)).all()]


class ConsultationRequest(BaseModel):
    MaDatLich: str
    TrieuChung: Optional[str] = Field(default=None, max_length=255)
    ChanDoan: Optional[str] = Field(default=None, max_length=255)
    KetLuan: Optional[str] = Field(default=None, max_length=255)

    @model_validator(mode="after")
    def co_chan_doan_hoac_ket_luan(self):
        self.ChanDoan = (self.ChanDoan or "").strip() or None
        self.KetLuan = (self.KetLuan or "").strip() or None
        if not self.ChanDoan and not self.KetLuan:
            raise ValueError("Phiếu khám phải có chẩn đoán hoặc kết luận")
        return self


@router.post("/consultation")
def create_consultation(req: ConsultationRequest, doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Lập phiếu khám cho lượt đã được tiếp nhận. Trạng thái lượt đặt và phiếu tiếp nhận do trigger CSDL chuyển sang 'Hoàn thành' (RB-42)."""
    row = (db.query(DatLichKham, PhieuTiepNhan)
           .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
           .outerjoin(PhieuTiepNhan, PhieuTiepNhan.MaDatLich == DatLichKham.MaDatLich)
           .filter(DatLichKham.MaDatLich == req.MaDatLich, LichLamViec.MaBacSi == doctor.MaBacSi).first())
    if not row:
        raise HTTPException(status_code=404, detail="Lịch khám không tồn tại hoặc không thuộc bác sĩ này")
    booking, ptn = row
    if ptn is None or booking.TrangThai != DA_TIEP_NHAN:
        raise HTTPException(status_code=409, detail="Lượt khám chưa được tiếp nhận hoặc đã hoàn thành")
    if db.query(PhieuKham.MaPhieuKham).filter(PhieuKham.MaPhieuTiepNhan == ptn.MaPhieuTiepNhan).first():
        raise HTTPException(status_code=409, detail="Lượt khám này đã có phiếu khám")
    pk = PhieuKham(MaPhieuKham=tao_ma("PK"), MaPhieuTiepNhan=ptn.MaPhieuTiepNhan, NgayKham=max(bay_gio_vn(), ptn.NgayTiepNhan),
                   TrieuChung=(req.TrieuChung or "").strip() or None, ChanDoan=req.ChanDoan, KetLuan=req.KetLuan, GhiChu="Được tạo từ cổng bác sĩ")
    db.add(pk)
    db.commit()
    return {"message": "Lưu phiếu khám thành công", "MaPhieuKham": pk.MaPhieuKham}


class PrescriptionDetailReq(BaseModel):
    MaThuoc: str
    SoLuong: int = Field(gt=0)
    LieuDung: str = Field(default="", max_length=255)
    SoNgayDung: int = Field(gt=0)


class PrescriptionRequest(BaseModel):
    MaPhieuKham: str
    GhiChu: Optional[str] = Field(default=None, max_length=255)
    ChiTiet: List[PrescriptionDetailReq] = Field(min_length=1)


@router.post("/prescription")
def create_prescription(req: PrescriptionRequest, doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Kê đơn và lập hóa đơn 'Thuốc' (một dòng mỗi thuốc, đơn giá chụp từ giá thuốc hiện hành). Tiền khám đã có hóa đơn 'Khám' riêng từ lúc đặt lịch."""
    row = (db.query(PhieuKham, PhieuTiepNhan.MaDatLich)
           .join(PhieuTiepNhan, PhieuTiepNhan.MaPhieuTiepNhan == PhieuKham.MaPhieuTiepNhan)
           .join(DatLichKham, DatLichKham.MaDatLich == PhieuTiepNhan.MaDatLich)
           .join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec)
           .filter(PhieuKham.MaPhieuKham == req.MaPhieuKham, LichLamViec.MaBacSi == doctor.MaBacSi).first())
    if not row:
        raise HTTPException(status_code=403, detail="Phiếu khám không hợp lệ hoặc không thuộc về bác sĩ này")
    pk, ma_dat_lich = row
    if db.query(DonThuoc.MaDonThuoc).filter(DonThuoc.MaPhieuKham == pk.MaPhieuKham).first():
        raise HTTPException(status_code=409, detail="Phiếu khám này đã có đơn thuốc")
    ma_thuoc = [c.MaThuoc for c in req.ChiTiet]
    if len(set(ma_thuoc)) != len(ma_thuoc):
        raise HTTPException(status_code=422, detail="Mỗi thuốc chỉ xuất hiện một lần trong đơn")
    thuoc = {t.MaThuoc: t for t in db.query(Thuoc).filter(Thuoc.MaThuoc.in_(ma_thuoc)).all()}
    for m in ma_thuoc:
        if m not in thuoc or not thuoc[m].TrangThai:
            raise HTTPException(status_code=400, detail="Thuốc %s không tồn tại hoặc đã ngừng sử dụng" % m)

    bay_gio = bay_gio_vn()
    dt = DonThuoc(MaDonThuoc=tao_ma("DT"), MaPhieuKham=pk.MaPhieuKham, NgayKe=max(bay_gio, pk.NgayKham), GhiChu=req.GhiChu)
    db.add(dt)
    db.flush()  # thứ tự chèn tường minh: trigger CSDL kiểm tra đơn thuốc đã có trước khi lập hóa đơn thuốc
    dong = []
    for c in req.ChiTiet:
        ct = ChiTietDonThuoc(MaCTDT=tao_ma("CD"), MaDonThuoc=dt.MaDonThuoc, MaThuoc=c.MaThuoc, SoLuong=c.SoLuong, LieuDung=c.LieuDung or None, SoNgayDung=c.SoNgayDung)
        db.add(ct)
        dong.append(ct)
    db.flush()
    hd = HoaDon(MaHoaDon=tao_ma("HD"), MaDatLich=ma_dat_lich, LoaiHoaDon="Thuốc", TongTien=Decimal(0), NgayLap=max(bay_gio, dt.NgayKe), TrangThai="Chưa thanh toán")
    db.add(hd)
    db.flush()
    for ct in dong:
        db.add(ChiTietHoaDon(MaCTHD=tao_ma("CT"), MaHoaDon=hd.MaHoaDon, MaCTDT=ct.MaCTDT, SoLuong=ct.SoLuong, DonGia=thuoc[ct.MaThuoc].GiaThuoc))
    db.commit()
    db.refresh(hd)
    return {"message": "Kê đơn thuốc thành công", "MaDonThuoc": dt.MaDonThuoc, "MaHoaDon": hd.MaHoaDon, "TongTien": float(hd.TongTien)}


@router.get("/patient/{ma_benh_nhan}")
def get_patient_details(ma_benh_nhan: str, doctor: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    bn = db.query(BenhNhan).filter(BenhNhan.MaBenhNhan == ma_benh_nhan).first()
    # chỉ xem bệnh nhân đã/đang đặt lịch với chính bác sĩ này (che luôn việc bệnh nhân có tồn tại hay không)
    co_lich = bn is not None and db.query(DatLichKham.MaDatLich).join(LichLamViec, LichLamViec.MaLichLamViec == DatLichKham.MaLichLamViec) \
        .filter(DatLichKham.MaBenhNhan == ma_benh_nhan, LichLamViec.MaBacSi == doctor.MaBacSi).first() is not None
    if not co_lich:
        raise HTTPException(status_code=404, detail="Không tìm thấy bệnh nhân")
    return chi_tiet_benh_nhan(db, bn)
