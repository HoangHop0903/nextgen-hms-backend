"""Đánh giá lượt khám của bệnh nhân, hiện công khai trên trang chủ sau khi admin duyệt.

  benh_nhan (/patient) : danh sách lượt đã khám + đánh giá của mình, gửi, sửa, rút lại
  cong_khai (/public)  : các đánh giá ĐÃ DUYỆT (chỉ tên rút gọn, số sao, nội dung, tháng/năm), cho slide trang chủ
  quan_tri  (/admin)   : xem tất cả, duyệt / ẩn / xóa

Riêng tư: trang công khai KHÔNG trả mã bệnh nhân, bác sĩ, chuyên khoa, ngày khám, chẩn đoán. Bệnh nhân phải đồng ý hiển thị công khai khi gửi."""
import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.v1.patient_portal import get_current_patient
from app.api.v1.staff_portal import _co, _mau_tim
from app.core.database import get_db
from app.core.gioi_han import GioiHan
from app.core.tien_ich import bay_gio_vn, tao_ma
from app.models.danh_gia import DanhGiaKham
from app.models.models import BenhNhan, DatLichKham

benh_nhan = APIRouter()
cong_khai = APIRouter()
quan_tri = APIRouter()

HOAN_THANH = "Hoàn thành"
CACHE_CONG_KHAI = "public, max-age=30, s-maxage=60, stale-while-revalidate=300"
GIOI_HAN_GUI = GioiHan(toi_da=8, cua_so_giay=10 * 60)   # theo bệnh nhân: chống gửi dồn dập


def ten_rut_gon(ho_ten: str) -> str:
    """"Nguyễn Thị Lan" -> "Nguyễn T. L."; một chữ thì giữ nguyên. Không bao giờ hiện đủ họ tên."""
    p = (ho_ten or "").split()
    if len(p) <= 1:
        return p[0] if p else "Bệnh nhân"
    return p[0] + " " + " ".join(x[0].upper() + "." for x in p[1:])


def _lam_sach(chu: str) -> str:
    if any(ord(c) < 32 and c not in "\t\n\r" for c in (chu or "")) or any(0xD800 <= ord(c) <= 0xDFFF for c in (chu or "")):
        raise ValueError("Nội dung chứa ký tự không hợp lệ")
    return " ".join((chu or "").split())


class GuiReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    MaDatLich: str = Field(min_length=1, max_length=10, pattern=r"^[A-Za-z0-9]+$")
    SoSao: int = Field(ge=1, le=5)
    NoiDung: str = Field(min_length=1, max_length=600)
    DongYCongKhai: bool

    @field_validator("NoiDung")
    @classmethod
    def noi_dung(cls, v):
        v = _lam_sach(v)
        if len(v) < 5 or len(v) > 300:
            raise ValueError("Nội dung đánh giá cần từ 5 đến 300 ký tự")
        return v


class SuaReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    SoSao: int = Field(ge=1, le=5)
    NoiDung: str = Field(min_length=1, max_length=600)

    @field_validator("NoiDung")
    @classmethod
    def noi_dung(cls, v):
        v = _lam_sach(v)
        if len(v) < 5 or len(v) > 300:
            raise ValueError("Nội dung đánh giá cần từ 5 đến 300 ký tự")
        return v


def _dong_cua_toi(d: DanhGiaKham) -> dict:
    return {"MaDanhGia": d.MaDanhGia, "MaDatLich": d.MaDatLich, "SoSao": d.SoSao, "NoiDung": d.NoiDung, "TrangThai": d.TrangThai, "NgayTao": d.NgayTao}


# ====================================================================== Bệnh nhân
@benh_nhan.get("/reviews")
def danh_gia_cua_toi(patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    """Đánh giá đã gửi của chính mình (theo mã lịch). Lượt nào chưa có đánh giá thì giao diện hiện nút 'Đánh giá'."""
    ds = db.query(DanhGiaKham).filter(DanhGiaKham.MaBenhNhan == patient.MaBenhNhan).order_by(DanhGiaKham.NgayTao.desc()).all()
    return [_dong_cua_toi(d) for d in ds]


@benh_nhan.post("/reviews")
def gui_danh_gia(req: GuiReq, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    GIOI_HAN_GUI.chan_neu_vuot(patient.MaBenhNhan); GIOI_HAN_GUI.ghi(patient.MaBenhNhan)
    if not req.DongYCongKhai:
        raise HTTPException(status_code=422, detail="Bạn cần đồng ý cho hiển thị đánh giá (chỉ tên rút gọn) trên trang chủ để gửi")
    lich = db.query(DatLichKham).filter(DatLichKham.MaDatLich == req.MaDatLich, DatLichKham.MaBenhNhan == patient.MaBenhNhan).first()
    if not lich:
        raise HTTPException(status_code=404, detail="Không tìm thấy lượt khám")   # lượt của người khác cũng trả 404
    if lich.TrangThai != HOAN_THANH:
        raise HTTPException(status_code=409, detail="Chỉ đánh giá được lượt khám đã hoàn thành")
    d = DanhGiaKham(MaDanhGia=tao_ma("DG"), MaDatLich=lich.MaDatLich, MaBenhNhan=patient.MaBenhNhan, SoSao=req.SoSao, NoiDung=req.NoiDung, TrangThai="ChoDuyet",
                    LaMau=False, NgayTao=bay_gio_vn())
    db.add(d)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if db.query(DanhGiaKham.MaDanhGia).filter(DanhGiaKham.MaDatLich == lich.MaDatLich).first():
            raise HTTPException(status_code=409, detail="Lượt khám này đã có đánh giá")
        raise HTTPException(status_code=409, detail="Không lưu được đánh giá, vui lòng thử lại")
    return {"message": "Đã gửi đánh giá. Đánh giá sẽ hiện trên trang chủ sau khi được duyệt.", **_dong_cua_toi(d)}


@benh_nhan.put("/reviews/{ma}")
def sua_danh_gia(ma: str, req: SuaReq, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    """Sửa đánh giá của mình: nội dung mới phải được duyệt lại (về 'ChoDuyet') và không còn hiện công khai cho tới khi duyệt."""
    GIOI_HAN_GUI.chan_neu_vuot(patient.MaBenhNhan); GIOI_HAN_GUI.ghi(patient.MaBenhNhan)
    d = db.query(DanhGiaKham).filter(DanhGiaKham.MaDanhGia == ma, DanhGiaKham.MaBenhNhan == patient.MaBenhNhan).with_for_update().first()
    if not d or d.LaMau:
        raise HTTPException(status_code=404, detail="Không tìm thấy đánh giá")
    d.SoSao, d.NoiDung, d.TrangThai, d.NgayDuyet = req.SoSao, req.NoiDung, "ChoDuyet", None
    db.commit()
    return {"message": "Đã sửa đánh giá, đang chờ duyệt lại", **_dong_cua_toi(d)}


@benh_nhan.delete("/reviews/{ma}")
def rut_danh_gia(ma: str, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    """Rút lại đánh giá (xóa hẳn, không còn hiện công khai). Rút lại được ở mọi trạng thái."""
    d = db.query(DanhGiaKham).filter(DanhGiaKham.MaDanhGia == ma, DanhGiaKham.MaBenhNhan == patient.MaBenhNhan).first()
    if not d or d.LaMau:
        raise HTTPException(status_code=404, detail="Không tìm thấy đánh giá")
    db.delete(d)
    db.commit()
    return {"message": "Đã rút lại đánh giá"}


# ====================================================================== Công khai
@cong_khai.get("/nhan-xet")
def nhan_xet_cong_khai(response: Response, limit: int = Query(12, ge=1, le=30), db: Session = Depends(get_db)):
    """Đánh giá đã duyệt, mới duyệt trước. Chỉ trả tên rút gọn, số sao, nội dung, tháng/năm và cờ 'mẫu minh họa'."""
    response.headers["Cache-Control"] = CACHE_CONG_KHAI
    rows = (db.query(DanhGiaKham, BenhNhan.HoTen).join(BenhNhan, BenhNhan.MaBenhNhan == DanhGiaKham.MaBenhNhan)
            .filter(DanhGiaKham.TrangThai == "DaDuyet").order_by(DanhGiaKham.NgayDuyet.desc(), DanhGiaKham.MaDanhGia).limit(limit).all())
    return {"items": [{"ten": ten_rut_gon(ten), "soSao": d.SoSao, "noiDung": d.NoiDung, "thang": d.NgayDuyet.strftime("%m/%Y") if d.NgayDuyet else None, "laMau": bool(d.LaMau)}
                      for d, ten in rows]}


# ====================================================================== Quản trị
@quan_tri.get("")
def ds_quan_tri(response: Response, trang_thai: Optional[str] = Query(default=None, pattern="^(ChoDuyet|DaDuyet|An)$"), q: Optional[str] = Query(default=None, max_length=100),
                trang: int = Query(1, ge=1), so_luong: int = Query(10, ge=1, le=100), db: Session = Depends(get_db)):
    query = db.query(DanhGiaKham, BenhNhan.HoTen).join(BenhNhan, BenhNhan.MaBenhNhan == DanhGiaKham.MaBenhNhan)
    if trang_thai:
        query = query.filter(DanhGiaKham.TrangThai == trang_thai)
    if q and q.strip():
        m = _mau_tim(q.replace("\x00", ""))
        query = query.filter(or_(_co(BenhNhan.HoTen, m), _co(DanhGiaKham.NoiDung, m), _co(DanhGiaKham.MaDanhGia, m)))
    tong = query.count()
    rows = query.order_by(DanhGiaKham.NgayTao.desc(), DanhGiaKham.MaDanhGia).offset((trang - 1) * so_luong).limit(so_luong).all()
    return {"tong": tong, "items": [{"ma": d.MaDanhGia, "maDatLich": d.MaDatLich, "benhNhan": ten, "tenHienThi": ten_rut_gon(ten), "soSao": d.SoSao, "noiDung": d.NoiDung,
                                      "trangThai": d.TrangThai, "laMau": bool(d.LaMau), "ngayTao": d.NgayTao, "ngayDuyet": d.NgayDuyet} for d, ten in rows]}


class TrangThaiReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    TrangThai: str = Field(pattern="^(ChoDuyet|DaDuyet|An)$")
    NoiDung: Optional[str] = Field(default=None, max_length=600)   # bắt buộc khi duyệt: đúng nội dung admin vừa đọc


@quan_tri.put("/{ma}/status")
def doi_trang_thai(ma: str, req: TrangThaiReq, db: Session = Depends(get_db)):
    d = db.query(DanhGiaKham).filter(DanhGiaKham.MaDanhGia == ma).with_for_update().first()
    if not d:
        raise HTTPException(status_code=404, detail="Không tìm thấy đánh giá")
    if req.TrangThai == "DaDuyet" and (req.NoiDung is None or req.NoiDung != d.NoiDung):
        raise HTTPException(status_code=409, detail="Nội dung đánh giá vừa thay đổi hoặc chưa kèm nội dung đã đọc. Tải lại danh sách và đọc lại trước khi duyệt")
    d.TrangThai = req.TrangThai
    d.NgayDuyet = bay_gio_vn() if req.TrangThai == "DaDuyet" else None
    db.commit()
    return {"message": "Đã cập nhật", "ma": d.MaDanhGia, "trangThai": d.TrangThai}


@quan_tri.delete("/{ma}")
def xoa(ma: str, db: Session = Depends(get_db)):
    d = db.get(DanhGiaKham, ma)
    if not d:
        raise HTTPException(status_code=404, detail="Không tìm thấy đánh giá")
    db.delete(d)
    db.commit()
    return {"message": "Đã xóa đánh giá"}
