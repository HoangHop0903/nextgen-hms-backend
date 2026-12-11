"""Yêu cầu cấp cứu kiểu "gọi xe" (MÔ PHỎNG phục vụ đồ án, không thay thế số 115).

  benh_nhan (/patient/emergency): gửi yêu cầu kèm vị trí, xem trạng thái (giao diện hỏi lại mỗi vài giây), hủy
  bac_si    (/doctor/emergency) : bật/tắt "Trực cấp cứu" và gửi vị trí, xem lời mời, nhận / từ chối, cập nhật tiến trình

Điều phối KHÔNG cần tiến trình nền (máy chủ chạy dạng hàm theo yêu cầu): mỗi lần bệnh nhân hỏi trạng thái, máy chủ khóa dòng
yêu cầu rồi BÁO CÙNG LÚC cho mọi bác sĩ đang trực trong 10 km (bác sĩ vào trực muộn được thêm ở lần hỏi sau). Mỗi bác sĩ thấy
khoảng cách của mình; ai nhận TRƯỚC thì được ca, lời mời của những người còn lại tự hủy. Lời mời mở tối đa 240 giây.

Riêng tư: lời mời chỉ cho bác sĩ thấy khoảng cách và mô tả; tên, số điện thoại, tọa độ bệnh nhân chỉ lộ SAU KHI bác sĩ nhận.
Bệnh nhân chỉ thấy vị trí bác sĩ khi bác sĩ đã nhận và yêu cầu còn đang xử lý. Bác sĩ tắt trực thì tọa độ bị xóa."""
import datetime
import math
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.v1.doctor_portal import get_current_doctor
from app.api.v1.patient_portal import get_current_patient
from app.core.database import get_db
from app.core.gioi_han import GioiHan
from app.core.tien_ich import bay_gio_vn, tao_ma
from app.models.cap_cuu import BacSiTruc, LoiMoiCapCuu, YeuCauCapCuu
from app.models.models import BacSi, BenhNhan, ChuyenKhoa

benh_nhan = APIRouter()
bac_si = APIRouter()

DANG_XU_LY = ("TimBacSi", "DaNhan", "DangDen", "DaDen")
DANG_LAM = ("DaNhan", "DangDen", "DaDen")
TONG_CHO_GIAY = 240           # lời mời mở trong ngần này giây kể từ lúc bắt đầu tìm; quá thì KhongCoNguoi
GIAY_VI_TRI_CU = 90           # vị trí bác sĩ cũ hơn mức này thì không được mời
BAN_KINH_KM = 10.0            # chỉ báo cho bác sĩ trực trong vòng bán kính này (đường chim bay)
TOC_DO_KMH, HE_SO_DUONG = 30.0, 1.4                  # ước lượng thời gian đến: đường chim bay x 1,4 ở 30 km/h
GIOI_HAN_TAO = GioiHan(toi_da=3, cua_so_giay=10 * 60)       # theo bệnh nhân
GIOI_HAN_VI_TRI = GioiHan(toi_da=40, cua_so_giay=60)        # theo bác sĩ (gửi vị trí mỗi ~10 giây)
GIOI_HAN_DOI_TRUC = GioiHan(toi_da=20, cua_so_giay=10 * 60)  # theo bác sĩ


def khoang_cach_km(v1: float, k1: float, v2: float, k2: float) -> float:
    """Khoảng cách đường chim bay (Haversine)."""
    r = 6371.0088
    p1, p2 = math.radians(v1), math.radians(v2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(k2 - k1) / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def eta_phut(km: float) -> int:
    return max(1, int(math.ceil(km * HE_SO_DUONG / TOC_DO_KMH * 60)))


def _sach(chu: Optional[str]) -> Optional[str]:
    if chu is None:
        return None
    if any(ord(c) < 32 and c not in "\t\n\r" for c in chu) or any(0xD800 <= ord(c) <= 0xDFFF for c in chu):
        raise ValueError("Nội dung chứa ký tự không hợp lệ")
    return " ".join(chu.split()) or None


class ViTri(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ViDo: float = Field(ge=-90, le=90, allow_inf_nan=False)
    KinhDo: float = Field(ge=-180, le=180, allow_inf_nan=False)
    DoChinhXac: Optional[float] = Field(default=None, ge=0, le=100000, allow_inf_nan=False)


class TaoReq(ViTri):
    MoTa: Optional[str] = Field(default=None, max_length=600)
    DongY: bool

    @field_validator("MoTa")
    @classmethod
    def mo_ta(cls, v):
        v = _sach(v)
        if v and len(v) > 300:
            raise ValueError("Mô tả tối đa 300 ký tự")
        return v


class TrucReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    DangTruc: bool
    ViDo: Optional[float] = Field(default=None, ge=-90, le=90, allow_inf_nan=False)
    KinhDo: Optional[float] = Field(default=None, ge=-180, le=180, allow_inf_nan=False)
    DoChinhXac: Optional[float] = Field(default=None, ge=0, le=100000, allow_inf_nan=False)


class TienTrinhReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    TrangThai: str = Field(pattern="^(DangDen|DaDen|HoanThanh)$")
    KetQua: Optional[str] = Field(default=None, max_length=800)

    @field_validator("KetQua")
    @classmethod
    def ket_qua(cls, v):
        v = _sach(v)
        if v and len(v) > 500:
            raise ValueError("Ghi chú tối đa 500 ký tự")
        return v


# ====================================================================== Điều phối
def _khoa_yeu_cau(db: Session, ma: str) -> Optional[YeuCauCapCuu]:
    if not ma.isalnum() or len(ma) > 10:
        return None
    return db.query(YeuCauCapCuu).filter(YeuCauCapCuu.MaYeuCau == ma).with_for_update().first()


def _het_han_loi_moi(db: Session, yc: YeuCauCapCuu, bay_gio) -> None:
    for lm in db.query(LoiMoiCapCuu).filter(LoiMoiCapCuu.MaYeuCau == yc.MaYeuCau, LoiMoiCapCuu.TrangThai == "ChoPhanHoi", LoiMoiCapCuu.HetHan <= bay_gio).all():
        lm.TrangThai = "HetHan"


def dieu_phoi(db: Session, yc: YeuCauCapCuu) -> None:
    """Gọi khi ĐÃ khóa dòng yêu cầu. Chỉ tác động khi yêu cầu còn ở TimBacSi. Người gọi tự commit."""
    if yc.TrangThai != "TimBacSi":
        return
    bay_gio = bay_gio_vn()
    db.flush()                                                  # phiên không tự flush: đẩy các thay đổi trước đó (từ chối, trả ca) xuống trước khi truy vấn
    _het_han_loi_moi(db, yc, bay_gio)
    db.flush()
    cho = (bay_gio - yc.BatDauTim).total_seconds()
    if cho > TONG_CHO_GIAY:                                     # hết thời gian chờ: kết thúc, hủy cả lời mời còn mở
        yc.TrangThai, yc.NgayKetThuc = "KhongCoNguoi", bay_gio
        for lm in db.query(LoiMoiCapCuu).filter(LoiMoiCapCuu.MaYeuCau == yc.MaYeuCau, LoiMoiCapCuu.TrangThai == "ChoPhanHoi").all():
            lm.TrangThai = "Huy"
        return
    cu = bay_gio - datetime.timedelta(seconds=GIAY_VI_TRI_CU)
    ung_vien = (db.query(BacSiTruc).join(BacSi, BacSi.MaBacSi == BacSiTruc.MaBacSi)
                .filter(BacSiTruc.DangTruc.is_(True), BacSi.TrangThai.is_(True), BacSiTruc.ViDo.isnot(None), BacSiTruc.KinhDo.isnot(None), BacSiTruc.CapNhat >= cu).all())
    ban = {r[0] for r in db.query(YeuCauCapCuu.MaBacSi).filter(YeuCauCapCuu.TrangThai.in_(DANG_LAM), YeuCauCapCuu.MaBacSi.isnot(None)).all()}
    da_co = {lm.MaBacSi: lm for lm in db.query(LoiMoiCapCuu).filter(LoiMoiCapCuu.MaYeuCau == yc.MaYeuCau).all()}
    han = yc.BatDauTim + datetime.timedelta(seconds=TONG_CHO_GIAY)
    for b in ung_vien:                                          # báo CÙNG LÚC cho mọi bác sĩ trực đủ điều kiện; bác sĩ vào trực muộn được thêm ở lần hỏi sau
        if b.MaBacSi in ban:
            continue
        km = khoang_cach_km(yc.ViDo, yc.KinhDo, b.ViDo, b.KinhDo)
        if km > BAN_KINH_KM:
            continue
        lm = da_co.get(b.MaBacSi)
        if lm is None:
            db.add(LoiMoiCapCuu(MaLoiMoi=tao_ma("LM"), MaYeuCau=yc.MaYeuCau, MaBacSi=b.MaBacSi, KhoangCachKm=round(km, 2), TrangThai="ChoPhanHoi", NgayGui=bay_gio, HetHan=han))
        elif lm.TrangThai == "Huy":                                # lời mời bị hủy vì bác sĩ khác nhận (rồi trả ca) hoặc vì mình đang bận ca khác: mở lại với hạn mới
            lm.TrangThai, lm.KhoangCachKm, lm.NgayGui, lm.HetHan = "ChoPhanHoi", round(km, 2), bay_gio, han
        elif lm.TrangThai == "ChoPhanHoi":
            lm.KhoangCachKm = round(km, 2)                       # bác sĩ di chuyển: cập nhật khoảng cách; đã từ chối / hết hạn thì không mời lại


# ====================================================================== Hiển thị
def _trang_thai_cho_benh_nhan(db: Session, yc: YeuCauCapCuu) -> dict:
    bay_gio = bay_gio_vn()
    kq = {"ma": yc.MaYeuCau, "trangThai": yc.TrangThai, "moTa": yc.MoTa, "viTri": {"viDo": yc.ViDo, "kinhDo": yc.KinhDo, "doChinhXac": yc.DoChinhXac},
          "ngayTao": yc.NgayTao, "giayDaCho": int((bay_gio - yc.BatDauTim).total_seconds()), "tongChoGiay": TONG_CHO_GIAY, "bacSi": None, "dangMoi": None}
    if yc.TrangThai == "TimBacSi":
        ds = [r[0] for r in db.query(LoiMoiCapCuu.KhoangCachKm).filter(LoiMoiCapCuu.MaYeuCau == yc.MaYeuCau, LoiMoiCapCuu.TrangThai == "ChoPhanHoi", LoiMoiCapCuu.HetHan > bay_gio).all()]
        kq["dangMoi"] = {"soBacSi": len(ds), "gannhatKm": round(min(ds), 1) if ds else None}   # chỉ số lượng và khoảng cách gần nhất, không lộ tên bác sĩ
    elif yc.MaBacSi and yc.TrangThai in DANG_LAM:
        b = db.query(BacSi).filter(BacSi.MaBacSi == yc.MaBacSi).first()
        t = db.query(BacSiTruc).filter(BacSiTruc.MaBacSi == yc.MaBacSi).first()
        kh = db.query(ChuyenKhoa.TenChuyenKhoa).filter(ChuyenKhoa.MaChuyenKhoa == b.MaChuyenKhoa).scalar() if b else None
        vt = {"viDo": t.ViDo, "kinhDo": t.KinhDo, "capNhat": t.CapNhat} if t and t.ViDo is not None and t.KinhDo is not None else None
        km = khoang_cach_km(yc.ViDo, yc.KinhDo, t.ViDo, t.KinhDo) if vt else None
        kq["bacSi"] = {"hoTen": b.HoTen, "hocVi": b.HocVi, "sdt": b.SDT, "chuyenKhoa": kh, "viTri": vt, "khoangCachKm": round(km, 2) if km is not None else None,
                       "etaPhut": eta_phut(km) if km is not None and yc.TrangThai != "DaDen" else None}
    return kq


def _nhiem_vu_cho_bac_si(db: Session, yc: YeuCauCapCuu) -> dict:
    bn = db.query(BenhNhan).filter(BenhNhan.MaBenhNhan == yc.MaBenhNhan).first()
    t = db.query(BacSiTruc).filter(BacSiTruc.MaBacSi == yc.MaBacSi).first()
    km = khoang_cach_km(yc.ViDo, yc.KinhDo, t.ViDo, t.KinhDo) if t and t.ViDo is not None and t.KinhDo is not None else None
    return {"ma": yc.MaYeuCau, "trangThai": yc.TrangThai, "moTa": yc.MoTa, "ngayNhan": yc.NgayNhan, "khoangCachKm": round(km, 2) if km is not None else None,
            "etaPhut": eta_phut(km) if km is not None and yc.TrangThai != "DaDen" else None,
            "viTri": {"viDo": yc.ViDo, "kinhDo": yc.KinhDo, "doChinhXac": yc.DoChinhXac},
            "benhNhan": {"hoTen": bn.HoTen, "sdt": bn.SDT, "gioiTinh": bn.GioiTinh, "ngaySinh": bn.NgaySinh, "tienSuDiUng": bn.TienSuDiUng}}


# ====================================================================== Bệnh nhân
@benh_nhan.post("")
def gui_yeu_cau(req: TaoReq, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    if not req.DongY:
        raise HTTPException(status_code=422, detail="Bạn cần đồng ý chia sẻ vị trí để gửi yêu cầu cấp cứu")
    GIOI_HAN_TAO.chan_neu_vuot(patient.MaBenhNhan); GIOI_HAN_TAO.ghi(patient.MaBenhNhan)
    if db.query(YeuCauCapCuu).filter(YeuCauCapCuu.MaBenhNhan == patient.MaBenhNhan, YeuCauCapCuu.TrangThai.in_(DANG_XU_LY)).first():
        raise HTTPException(status_code=409, detail="Bạn đang có một yêu cầu cấp cứu chưa kết thúc")
    yc = YeuCauCapCuu(MaYeuCau=tao_ma("CC"), MaBenhNhan=patient.MaBenhNhan, ViDo=req.ViDo, KinhDo=req.KinhDo, DoChinhXac=req.DoChinhXac, MoTa=req.MoTa,
                      TrangThai="TimBacSi", NgayTao=bay_gio_vn(), BatDauTim=bay_gio_vn())
    db.add(yc)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Bạn đang có một yêu cầu cấp cứu chưa kết thúc")
    dieu_phoi(db, yc)
    db.commit()
    return _trang_thai_cho_benh_nhan(db, yc)


@benh_nhan.get("/active")
def yeu_cau_hien_tai(patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    """Yêu cầu đang xử lý của mình (hoặc null), để mở lại trang vẫn thấy tiếp. Mỗi lần hỏi đều chạy điều phối."""
    ma = db.query(YeuCauCapCuu.MaYeuCau).filter(YeuCauCapCuu.MaBenhNhan == patient.MaBenhNhan, YeuCauCapCuu.TrangThai.in_(DANG_XU_LY)).scalar()
    if not ma:
        yc = db.query(YeuCauCapCuu).filter(YeuCauCapCuu.MaBenhNhan == patient.MaBenhNhan).order_by(YeuCauCapCuu.NgayTao.desc()).first()
        gan = yc and yc.NgayKetThuc and (bay_gio_vn() - yc.NgayKetThuc).total_seconds() < 600
        return {"yeuCau": _trang_thai_cho_benh_nhan(db, yc) if gan else None}
    yc = _khoa_yeu_cau(db, ma)
    dieu_phoi(db, yc)
    db.commit()
    return {"yeuCau": _trang_thai_cho_benh_nhan(db, yc)}


@benh_nhan.get("/{ma}")
def xem_yeu_cau(ma: str, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    yc = _khoa_yeu_cau(db, ma)
    if not yc or yc.MaBenhNhan != patient.MaBenhNhan:
        db.rollback()
        raise HTTPException(status_code=404, detail="Không tìm thấy yêu cầu cấp cứu")
    dieu_phoi(db, yc)
    db.commit()
    return _trang_thai_cho_benh_nhan(db, yc)


@benh_nhan.put("/{ma}/cancel")
def huy_yeu_cau(ma: str, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    yc = _khoa_yeu_cau(db, ma)
    if not yc or yc.MaBenhNhan != patient.MaBenhNhan:
        db.rollback()
        raise HTTPException(status_code=404, detail="Không tìm thấy yêu cầu cấp cứu")
    if yc.TrangThai not in DANG_XU_LY:
        db.rollback()
        raise HTTPException(status_code=409, detail="Yêu cầu này đã kết thúc")
    yc.TrangThai, yc.MaBacSi, yc.NgayKetThuc = "Huy", None, bay_gio_vn()   # CHECK ck_yccc_bs: chỉ ca đang/đã có bác sĩ mới giữ MaBacSi
    for lm in db.query(LoiMoiCapCuu).filter(LoiMoiCapCuu.MaYeuCau == ma, LoiMoiCapCuu.TrangThai == "ChoPhanHoi").all():
        lm.TrangThai = "Huy"
    db.commit()
    return _trang_thai_cho_benh_nhan(db, yc)


# ====================================================================== Bác sĩ
def _dat_truc(db: Session, bs: BacSi) -> BacSiTruc:
    t = db.query(BacSiTruc).filter(BacSiTruc.MaBacSi == bs.MaBacSi).with_for_update().first()
    if not t:
        t = BacSiTruc(MaBacSi=bs.MaBacSi, DangTruc=False, CapNhat=bay_gio_vn())
        db.add(t)
        db.flush()
    return t


@bac_si.put("/duty")
def doi_truc(req: TrucReq, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    GIOI_HAN_DOI_TRUC.chan_neu_vuot(bs.MaBacSi); GIOI_HAN_DOI_TRUC.ghi(bs.MaBacSi)
    t = _dat_truc(db, bs)
    if req.DangTruc:
        if req.ViDo is None or req.KinhDo is None:
            db.rollback()
            raise HTTPException(status_code=422, detail="Cần vị trí hiện tại để bật trực cấp cứu")
        t.DangTruc, t.ViDo, t.KinhDo, t.DoChinhXac, t.CapNhat = True, req.ViDo, req.KinhDo, req.DoChinhXac, bay_gio_vn()
    else:
        if db.query(YeuCauCapCuu).filter(YeuCauCapCuu.MaBacSi == bs.MaBacSi, YeuCauCapCuu.TrangThai.in_(DANG_LAM)).first():
            db.rollback()
            raise HTTPException(status_code=409, detail="Bạn đang nhận một ca cấp cứu, hãy kết thúc ca trước khi tắt trực")
        t.DangTruc, t.ViDo, t.KinhDo, t.DoChinhXac, t.CapNhat = False, None, None, None, bay_gio_vn()
        for lm in db.query(LoiMoiCapCuu).filter(LoiMoiCapCuu.MaBacSi == bs.MaBacSi, LoiMoiCapCuu.TrangThai == "ChoPhanHoi").all():
            lm.TrangThai = "TuChoi"
    db.commit()
    return {"dangTruc": t.DangTruc}


@bac_si.post("/location")
def gui_vi_tri(req: ViTri, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    GIOI_HAN_VI_TRI.chan_neu_vuot(bs.MaBacSi); GIOI_HAN_VI_TRI.ghi(bs.MaBacSi)
    t = _dat_truc(db, bs)
    if not t.DangTruc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Bạn chưa bật trực cấp cứu")
    t.ViDo, t.KinhDo, t.DoChinhXac, t.CapNhat = req.ViDo, req.KinhDo, req.DoChinhXac, bay_gio_vn()
    db.commit()
    return {"ok": True}


@bac_si.get("/state")
def trang_thai_bac_si(bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    bay_gio = bay_gio_vn()
    t = db.query(BacSiTruc).filter(BacSiTruc.MaBacSi == bs.MaBacSi).first()
    moi = (db.query(LoiMoiCapCuu, YeuCauCapCuu).join(YeuCauCapCuu, YeuCauCapCuu.MaYeuCau == LoiMoiCapCuu.MaYeuCau)
           .filter(LoiMoiCapCuu.MaBacSi == bs.MaBacSi, LoiMoiCapCuu.TrangThai == "ChoPhanHoi", LoiMoiCapCuu.HetHan > bay_gio, YeuCauCapCuu.TrangThai == "TimBacSi").all())
    nv = db.query(YeuCauCapCuu).filter(YeuCauCapCuu.MaBacSi == bs.MaBacSi, YeuCauCapCuu.TrangThai.in_(DANG_LAM)).first()
    return {"dangTruc": bool(t and t.DangTruc), "capNhat": t.CapNhat if t else None,
            "loiMoi": [{"ma": lm.MaLoiMoi, "khoangCachKm": round(lm.KhoangCachKm, 1), "moTa": yc.MoTa, "conLaiGiay": max(0, int((lm.HetHan - bay_gio).total_seconds())), "tongGiay": TONG_CHO_GIAY}
                for lm, yc in sorted(moi, key=lambda x: x[0].KhoangCachKm)],
            "nhiemVu": _nhiem_vu_cho_bac_si(db, nv) if nv else None}


def _loi_moi_cua_toi(db: Session, bs: BacSi, ma: str):
    lm = db.query(LoiMoiCapCuu).filter(LoiMoiCapCuu.MaLoiMoi == ma, LoiMoiCapCuu.MaBacSi == bs.MaBacSi).first()
    if not lm:
        raise HTTPException(status_code=404, detail="Không tìm thấy lời mời")
    yc = _khoa_yeu_cau(db, lm.MaYeuCau)         # khóa yêu cầu trước, rồi đọc lại lời mời trong khóa
    db.refresh(lm)
    return lm, yc


@bac_si.post("/invitations/{ma}/accept")
def nhan(ma: str, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    lm, yc = _loi_moi_cua_toi(db, bs, ma)
    bay_gio = bay_gio_vn()
    if lm.TrangThai != "ChoPhanHoi" or lm.HetHan <= bay_gio or yc.TrangThai != "TimBacSi":
        db.rollback()
        raise HTTPException(status_code=409, detail="Lời mời đã hết hạn hoặc ca này đã có người khác nhận")
    t = db.query(BacSiTruc).filter(BacSiTruc.MaBacSi == bs.MaBacSi).first()
    if not t or not t.DangTruc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Bạn chưa bật trực cấp cứu")
    lm.TrangThai = "ChapNhan"
    yc.TrangThai, yc.MaBacSi, yc.NgayNhan = "DaNhan", bs.MaBacSi, bay_gio
    for khac in db.query(LoiMoiCapCuu).filter(LoiMoiCapCuu.MaYeuCau == yc.MaYeuCau, LoiMoiCapCuu.TrangThai == "ChoPhanHoi", LoiMoiCapCuu.MaLoiMoi != lm.MaLoiMoi).all():
        khac.TrangThai = "Huy"
    for khac in db.query(LoiMoiCapCuu).filter(LoiMoiCapCuu.MaBacSi == bs.MaBacSi, LoiMoiCapCuu.TrangThai == "ChoPhanHoi", LoiMoiCapCuu.MaLoiMoi != lm.MaLoiMoi).all():
        khac.TrangThai = "Huy"                  # đang bận ca này thì các lời mời khác tạm ẩn (mở lại nếu ca kia còn mở khi bác sĩ rảnh)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Bạn đang nhận một ca cấp cứu khác")
    return _nhiem_vu_cho_bac_si(db, yc)


@bac_si.post("/invitations/{ma}/decline")
def tu_choi(ma: str, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    lm, yc = _loi_moi_cua_toi(db, bs, ma)
    if lm.TrangThai == "ChoPhanHoi":
        lm.TrangThai = "TuChoi"
    db.commit()
    return {"ok": True}


def _ca_cua_toi(db: Session, bs: BacSi, ma: str) -> YeuCauCapCuu:
    yc = _khoa_yeu_cau(db, ma)
    if not yc or yc.MaBacSi != bs.MaBacSi or yc.TrangThai not in DANG_LAM:
        db.rollback()
        raise HTTPException(status_code=404, detail="Không tìm thấy ca cấp cứu đang nhận")
    return yc


_BUOC_TIEP = {"DaNhan": "DangDen", "DangDen": "DaDen", "DaDen": "HoanThanh"}


@bac_si.put("/{ma}/status")
def tien_trinh(ma: str, req: TienTrinhReq, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    yc = _ca_cua_toi(db, bs, ma)
    if _BUOC_TIEP.get(yc.TrangThai) != req.TrangThai:
        db.rollback()
        raise HTTPException(status_code=409, detail="Chưa thể chuyển sang bước này, hãy làm đúng thứ tự: đang đến, đã đến, hoàn thành")
    yc.TrangThai = req.TrangThai
    if req.TrangThai == "HoanThanh":
        yc.NgayKetThuc, yc.KetQua = bay_gio_vn(), req.KetQua
    db.commit()
    return _nhiem_vu_cho_bac_si(db, yc)


@bac_si.post("/{ma}/release")
def tra_ca(ma: str, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Bác sĩ không đi được nữa: trả ca về hàng chờ để mời người khác (không mời lại chính mình)."""
    yc = _ca_cua_toi(db, bs, ma)
    if yc.TrangThai == "DaDen":
        db.rollback()
        raise HTTPException(status_code=409, detail="Bạn đã đến nơi, hãy hoàn thành ca thay vì trả ca")
    lm = db.query(LoiMoiCapCuu).filter(LoiMoiCapCuu.MaYeuCau == ma, LoiMoiCapCuu.MaBacSi == bs.MaBacSi).first()
    if lm:
        lm.TrangThai = "TuChoi"
    yc.TrangThai, yc.MaBacSi, yc.NgayNhan, yc.BatDauTim = "TimBacSi", None, None, bay_gio_vn()   # tìm lại từ đầu, không tính thời gian đã chờ trước đó
    db.flush()
    dieu_phoi(db, yc)
    db.commit()
    return {"ok": True}
