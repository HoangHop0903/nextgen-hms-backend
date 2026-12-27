"""Ai là bác sĩ đang trực cấp cứu và báo cho họ. Dùng chung cho cap_cuu, giam_sat và cổng bác sĩ."""
import datetime
from typing import Optional

from sqlalchemy.orm import Session

from app.core import thong_bao_day
from app.core.tien_ich import bay_gio_vn
from app.models.cap_cuu import BacSiTruc, YeuCauCapCuu
from app.models.models import BacSi, TaiKhoan

HAN_TRUC_GIO = 12   # quên tắt công tắc thì tự hết trực sau ngần này giờ (bác sĩ trực được xem hồ sơ bệnh nhân)


def _hoat_dong(db: Session):
    return db.query(BacSi).join(TaiKhoan, TaiKhoan.MaTaiKhoan == BacSi.MaTaiKhoan).filter(BacSi.TrangThai.is_(True), TaiKhoan.TrangThai.is_(True))


def dang_truc(db: Session) -> list:
    moc = bay_gio_vn() - datetime.timedelta(hours=HAN_TRUC_GIO)
    return (_hoat_dong(db).join(BacSiTruc, BacSiTruc.MaBacSi == BacSi.MaBacSi)
            .filter(BacSiTruc.DangTruc.is_(True), BacSiTruc.CapNhat >= moc).all())


def bac_si_nhan(db: Session, yc: YeuCauCapCuu) -> Optional[BacSi]:
    """Bác sĩ đang tư vấn ca này; bác sĩ đã bị khóa thì coi như chưa ai nhận."""
    if not yc.MaBacSiTuVan:
        return None
    return _hoat_dong(db).filter(BacSi.MaBacSi == yc.MaBacSiTuVan).first()


def bao_bac_si(db: Session, yc: YeuCauCapCuu, tieu_de: str, noi_dung: str, chi_nguoi_nhan: bool = False) -> None:
    """Đã có người nhận thì chỉ báo người đó, chưa thì báo mọi bác sĩ đang trực. Gửi sau commit.
    Chữ hiện trên màn hình khóa: TUYỆT ĐỐI không đưa tên, bệnh, số đo hay vị trí bệnh nhân vào đây."""
    bs = bac_si_nhan(db, yc)
    # tin tiến trình chỉ gửi người đã nhận: cùng nhãn nên nếu gửi cả ca chưa ai nhận sẽ đè mất tin mời nhận tư vấn
    for b in ([bs] if bs else [] if chi_nguoi_nhan else dang_truc(db)):
        thong_bao_day.xep_hang(db, b.MaTaiKhoan, {"t": tieu_de, "n": noi_dung, "u": "/bac-si/cap-cuu.html", "g": "bs-" + yc.MaYeuCau, "r": True})
