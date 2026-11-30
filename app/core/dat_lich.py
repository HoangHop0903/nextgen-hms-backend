"""Đổi trạng thái lượt đặt lịch dùng chung cho nhân viên và quản trị. Chỉ cho phép:
Chờ xác nhận -> Đã xác nhận, và (Chờ xác nhận | Đã xác nhận) -> Đã hủy. 'Đã tiếp nhận' chỉ do phiếu tiếp nhận,
'Hoàn thành' chỉ do phiếu khám (trigger RB-42), nên không đặt tay được."""
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.tien_ich import bay_gio_vn, tao_ma
from app.models.models import DatLichKham, HoaDon, LichLamViec, LichSuDatLich

TRANG_THAI_DAT_LICH = ("Chờ xác nhận", "Đã xác nhận", "Đã tiếp nhận", "Hoàn thành", "Đã hủy")
_CHO_PHEP = {"Đã xác nhận": ("Chờ xác nhận",), "Đã hủy": ("Chờ xác nhận", "Đã xác nhận")}


def khoa_lich_phong(db: Session, ma_lich_phong: str):
    if db.bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": ma_lich_phong})


def ma_lich_phong_cua(db: Session, booking: DatLichKham) -> str:
    return db.query(LichLamViec.MaLichPhong).filter(LichLamViec.MaLichLamViec == booking.MaLichLamViec).scalar()


def doi_trang_thai(db: Session, booking: DatLichKham, moi: str, noi_dung: str) -> None:
    if moi not in TRANG_THAI_DAT_LICH:
        raise HTTPException(status_code=422, detail="Trạng thái không hợp lệ")
    khoa_lich_phong(db, ma_lich_phong_cua(db, booking))
    db.refresh(booking, with_for_update=True)  # khóa DatLichKham trước HoaDon, cùng thứ tự với xử lý thanh toán
    if booking.TrangThai == moi:
        return
    if moi not in _CHO_PHEP or booking.TrangThai not in _CHO_PHEP[moi]:
        raise HTTPException(status_code=409, detail="Không thể chuyển lịch từ '%s' sang '%s'" % (booking.TrangThai, moi))
    if moi == "Đã hủy" and db.query(HoaDon.MaHoaDon).filter(HoaDon.MaDatLich == booking.MaDatLich, HoaDon.TrangThai == "Đã thanh toán").first():
        raise HTTPException(status_code=409, detail="Lịch đã thanh toán, cần hoàn tiền cho bệnh nhân trước khi hủy")
    booking.TrangThai = moi
    db.add(LichSuDatLich(MaLichSu=tao_ma("LS"), MaDatLich=booking.MaDatLich, ThoiGianThayDoi=bay_gio_vn(), NoiDung=noi_dung[:255], TrangThai=moi))
