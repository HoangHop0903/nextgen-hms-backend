"""Khám lâm sàng (sinh hiệu, bệnh sử, khám thực thể) gắn với phiếu tiếp nhận: lược đồ nhận vào, lưu từng phần, dựng dữ liệu trả ra.
Dùng chung cho cổng bác sĩ (lưu dần, lưu cùng lúc hoàn tất khám) và các màn hình xem."""
import datetime
from decimal import Decimal
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.orm import Session

from app.models.models import KhamLamSang

_CHU = ("BenhSu", "TienSuBanThan", "TienSuGiaDinh", "KhamToanThan", "KhamBoPhan", "ChanDoanSoBo")
_SO = ("Mach", "HuyetApTamThu", "HuyetApTamTruong", "NhietDo", "NhipTho", "SpO2", "CanNang", "ChieuCao")


class KhamLamSangReq(BaseModel):
    """Mọi trường tùy chọn; chỉ trường được gửi mới được ghi (gửi null hoặc chuỗi rỗng = xóa trường đó)."""
    model_config = ConfigDict(extra="forbid")
    BenhSu: Optional[str] = Field(default=None, max_length=2000)
    TienSuBanThan: Optional[str] = Field(default=None, max_length=1000)
    TienSuGiaDinh: Optional[str] = Field(default=None, max_length=1000)
    Mach: Optional[int] = Field(default=None, ge=20, le=250)
    HuyetApTamThu: Optional[int] = Field(default=None, ge=40, le=300)
    HuyetApTamTruong: Optional[int] = Field(default=None, ge=20, le=200)
    NhietDo: Optional[float] = Field(default=None, ge=30, le=45)
    NhipTho: Optional[int] = Field(default=None, ge=4, le=80)
    SpO2: Optional[int] = Field(default=None, ge=50, le=100)
    CanNang: Optional[float] = Field(default=None, ge=0.3, le=400)
    ChieuCao: Optional[float] = Field(default=None, ge=20, le=260)
    KhamToanThan: Optional[str] = Field(default=None, max_length=1500)
    KhamBoPhan: Optional[str] = Field(default=None, max_length=2000)
    ChanDoanSoBo: Optional[str] = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def gon(self):
        for k in _CHU:
            v = getattr(self, k)
            if isinstance(v, str):
                setattr(self, k, v.strip() or None)
        if self.HuyetApTamThu is not None and self.HuyetApTamTruong is not None and self.HuyetApTamThu <= self.HuyetApTamTruong:
            raise ValueError("Huyết áp tâm thu phải lớn hơn tâm trương")
        return self


def luu_kham_lam_sang(db: Session, ma_phieu_tiep_nhan: str, req: KhamLamSangReq, ma_tai_khoan: str) -> KhamLamSang:
    """Tạo hoặc cập nhật (chỉ các trường được gửi). Chỉ flush, người gọi commit."""
    kls = db.get(KhamLamSang, ma_phieu_tiep_nhan)
    if kls is None:
        kls = KhamLamSang(MaPhieuTiepNhan=ma_phieu_tiep_nhan)
        db.add(kls)
    for k in req.model_fields_set:
        setattr(kls, k, getattr(req, k))
    if kls.HuyetApTamThu is not None and kls.HuyetApTamTruong is not None and kls.HuyetApTamThu <= kls.HuyetApTamTruong:
        raise ValueError("Huyết áp tâm thu phải lớn hơn tâm trương")
    kls.MaTaiKhoanCapNhat = ma_tai_khoan
    kls.NgayCapNhat = datetime.datetime.utcnow() + datetime.timedelta(hours=7)
    db.flush()
    return kls


def _f(v):
    return float(v) if isinstance(v, Decimal) else v


def dong_kham_lam_sang(kls: Optional[KhamLamSang]) -> dict:
    """Dữ liệu trả ra (cả khi chưa có: toàn null). BMI tự tính từ cân nặng và chiều cao."""
    r = {k: (getattr(kls, k) if kls else None) for k in _CHU}
    r.update({k: _f(getattr(kls, k)) if kls else None for k in _SO})
    bmi = None
    if kls and kls.CanNang and kls.ChieuCao and kls.ChieuCao > 0:
        bmi = round(float(kls.CanNang) / ((float(kls.ChieuCao) / 100) ** 2), 1)
    r["BMI"] = bmi
    r["PhanLoaiBMI"] = None if bmi is None else ("Gầy" if bmi < 18.5 else "Bình thường" if bmi < 23 else "Thừa cân" if bmi < 25 else "Béo phì")  # theo ngưỡng châu Á - Thái Bình Dương
    r["NgayCapNhat"] = kls.NgayCapNhat if kls else None
    return r
