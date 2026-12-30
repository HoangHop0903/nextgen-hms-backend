"""Cổng bác sĩ cho ca cấp cứu (/doctor/emergency). Bác sĩ KHÔNG đi đón: đội cứu hộ vẫn làm việc đó.

  GET  /state                        công tắc trực + các ca đang xử lý
  PUT  /duty                         bật / tắt trực (tự hết sau HAN_TRUC_GIO giờ)
  GET  /{ma}/patient, /{ma}/vitals   hồ sơ tóm tắt + sinh hiệu mô phỏng
  POST /{ma}/claim, /{ma}/release    nhận / trả việc tư vấn (mỗi ca một bác sĩ)
  PUT  /{ma}/guidance                chỉ dẫn gửi cho đội cứu hộ

Riêng tư: chỉ bác sĩ ĐANG TRỰC xem được ca chưa ai nhận (mô tả, hồ sơ tóm tắt, sinh hiệu; không tên liên lạc, không tọa độ). Có người nhận rồi thì chỉ người đó.
Ca kết thúc thì không ai xem được nữa. Mỗi lần mở hồ sơ được ghi vào NhatKyXemCapCuu."""
import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.v1.cap_cuu import DANG_XU_LY, _ho_so_tom_tat, _khoa_yeu_cau, _sach, _sinh_hieu_watch, thuc_dieu_phoi
from app.api.v1.doctor_portal import get_current_doctor
from app.core import thong_bao_day
from app.core.bac_si_cap_cuu import HAN_TRUC_GIO, bac_si_nhan, bao_bac_si, dang_truc
from app.core.database import get_db
from app.core.gioi_han import GioiHan
from app.core.tien_ich import bay_gio_vn
from app.models.cap_cuu import BacSiTruc, DoiCuuHo, HoiChanThanhVien, NhatKyXemCapCuu, YeuCauCapCuu
from app.models.models import BacSi, BenhNhan

router = APIRouter()
log = logging.getLogger(__name__)
GIOI_HAN_XEM = GioiHan(toi_da=30, cua_so_giay=60)
GIOI_HAN_SINH_HIEU = GioiHan(toi_da=240, cua_so_giay=60)
GIOI_HAN_THAO_TAC = GioiHan(toi_da=40, cua_so_giay=10 * 60)


class TrucReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    DangTruc: bool


class ChiDanReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ChiDan: str = Field(min_length=1, max_length=2000)


def _dang_truc(db: Session, bs: BacSi) -> bool:
    return any(b.MaBacSi == bs.MaBacSi for b in dang_truc(db))


def _duoc_xem(db: Session, bs: BacSi, ma: str) -> YeuCauCapCuu:
    """404 cho mọi trường hợp không được xem, để không lộ ca nào tồn tại."""
    yc = db.query(YeuCauCapCuu).filter(YeuCauCapCuu.MaYeuCau == ma, YeuCauCapCuu.TrangThai.in_(DANG_XU_LY)).first()
    if yc is not None:
        nguoi = bac_si_nhan(db, yc)
        if (nguoi is not None and nguoi.MaBacSi == bs.MaBacSi) or (nguoi is None and _dang_truc(db, bs)):
            return yc
    raise HTTPException(status_code=404, detail="Không tìm thấy ca cấp cứu bạn được xem")


def _ca_cua_toi(db: Session, bs: BacSi, ma: str) -> YeuCauCapCuu:
    yc = _khoa_yeu_cau(db, ma)
    if not yc or yc.TrangThai not in DANG_XU_LY or yc.MaBacSiTuVan != bs.MaBacSi:
        db.rollback()
        raise HTTPException(status_code=404, detail="Bạn không còn phụ trách tư vấn ca này")
    return yc


def _bao_doi(db: Session, yc: YeuCauCapCuu, tieu_de: str) -> None:
    d = db.get(DoiCuuHo, yc.MaDoi) if yc.MaDoi else None
    if d:
        thong_bao_day.xep_hang(db, d.MaTaiKhoan, {"t": tieu_de, "n": "Mở ca đang nhận để xem.", "u": "/cuu-ho/tong-quan.html", "g": "bs-" + yc.MaYeuCau, "r": True})


@router.get("/state")
def trang_thai(bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    thuc_dieu_phoi(db)
    truc = _dang_truc(db, bs)
    ds = []
    for yc in db.query(YeuCauCapCuu).filter(YeuCauCapCuu.TrangThai.in_(DANG_XU_LY)).order_by(YeuCauCapCuu.NgayTao).all():
        nguoi = bac_si_nhan(db, yc)
        cua_toi = nguoi is not None and nguoi.MaBacSi == bs.MaBacSi
        if not (cua_toi or truc):
            continue
        ca = {"ma": yc.MaYeuCau, "trangThai": yc.TrangThai, "ngayTao": yc.NgayTao, "cuaToi": cua_toi, "bacSiNhan": nguoi.HoTen if nguoi else None,
              "moTa": yc.MoTa if cua_toi or nguoi is None else None, "benhNhan": None, "viTri": None, "doi": None, "chiDan": None}
        if cua_toi:   # số điện thoại, vị trí chỉ mở sau khi nhận tư vấn
            bn = db.get(BenhNhan, yc.MaBenhNhan)
            d = db.get(DoiCuuHo, yc.MaDoi) if yc.MaDoi else None
            ca.update({"benhNhan": {"hoTen": bn.HoTen, "sdt": bn.SDT}, "viTri": {"viDo": yc.ViDo, "kinhDo": yc.KinhDo}, "chiDan": yc.ChiDan,
                       "doi": {"tenDoi": d.TenDoi, "bienSo": d.BienSo, "sdt": d.SDT} if d else None})
        ds.append(ca)
    return {"dangTruc": truc, "hanTrucGio": HAN_TRUC_GIO, "ca": ds}


@router.put("/duty")
def bat_tat_truc(req: TrucReq, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    GIOI_HAN_THAO_TAC.chan_neu_vuot(bs.MaBacSi); GIOI_HAN_THAO_TAC.ghi(bs.MaBacSi)
    if not req.DangTruc and db.query(YeuCauCapCuu.MaYeuCau).filter(YeuCauCapCuu.MaBacSiTuVan == bs.MaBacSi, YeuCauCapCuu.TrangThai.in_(DANG_XU_LY)).first():
        raise HTTPException(status_code=409, detail="Bạn đang tư vấn một ca, hãy trả ca trước khi tắt trực")
    dong = db.get(BacSiTruc, bs.MaBacSi)
    if dong is None:
        dong = BacSiTruc(MaBacSi=bs.MaBacSi)
        db.add(dong)
    dong.DangTruc, dong.CapNhat = req.DangTruc, bay_gio_vn()
    db.commit()
    return {"dangTruc": req.DangTruc}


@router.get("/{ma}/patient")
def ho_so(ma: str, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    GIOI_HAN_XEM.chan_neu_vuot(bs.MaBacSi); GIOI_HAN_XEM.ghi(bs.MaBacSi)
    yc = _duoc_xem(db, bs, ma)
    cua_toi = yc.MaBacSiTuVan == bs.MaBacSi
    kq = {"benhNhan": _ho_so_tom_tat(db, yc.MaBenhNhan, cua_toi)}
    if not cua_toi:
        kq["benhNhan"].pop("hoTen", None)   # chưa nhận ca thì chưa cần biết là ai
    log.info("Bác sĩ %s xem hồ sơ bệnh nhân %s (ca %s)", bs.MaBacSi, yc.MaBenhNhan, ma)
    if db.get(NhatKyXemCapCuu, (ma, bs.MaBacSi)) is None:
        db.add(NhatKyXemCapCuu(MaYeuCau=ma, MaBacSi=bs.MaBacSi, LucXem=bay_gio_vn()))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
    return kq


@router.get("/{ma}/vitals")
def sinh_hieu(ma: str, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    GIOI_HAN_SINH_HIEU.chan_neu_vuot(bs.MaBacSi); GIOI_HAN_SINH_HIEU.ghi(bs.MaBacSi)
    return _sinh_hieu_watch(db, _duoc_xem(db, bs, ma).MaBenhNhan)


@router.post("/{ma}/claim")
def nhan_tu_van(ma: str, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    GIOI_HAN_THAO_TAC.chan_neu_vuot(bs.MaBacSi); GIOI_HAN_THAO_TAC.ghi(bs.MaBacSi)
    if not _dang_truc(db, bs):
        raise HTTPException(status_code=409, detail="Hãy bật trực cấp cứu trước khi nhận ca")
    yc = _khoa_yeu_cau(db, ma)
    if not yc or yc.TrangThai not in DANG_XU_LY:
        db.rollback()
        raise HTTPException(status_code=409, detail="Ca này đã kết thúc")
    nguoi = bac_si_nhan(db, yc)
    if nguoi is not None:
        db.rollback()
        if nguoi.MaBacSi == bs.MaBacSi:
            return {"ok": True}
        raise HTTPException(status_code=409, detail="Ca này đã có bác sĩ khác nhận tư vấn")
    yc.MaBacSiTuVan, yc.NgayNhanTuVan, yc.ChiDan = bs.MaBacSi, bay_gio_vn(), None
    db.query(HoiChanThanhVien).filter(HoiChanThanhVien.MaYeuCau == ma).delete()   # chủ trì (mới hoặc quay lại) phải tự mời lại
    _bao_doi(db, yc, "SOS: đã có bác sĩ hỗ trợ ca của đội")
    db.commit()
    return {"ok": True}


@router.post("/{ma}/release")
def tra_tu_van(ma: str, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    yc = _ca_cua_toi(db, bs, ma)
    yc.MaBacSiTuVan, yc.NgayNhanTuVan, yc.ChiDan = None, None, None
    bao_bac_si(db, yc, "SOS: ca cần bác sĩ tư vấn", "Bác sĩ trước đã trả ca. Mở trang Cấp cứu để nhận.")
    db.commit()
    return {"ok": True}


@router.put("/{ma}/guidance")
def gui_chi_dan(ma: str, req: ChiDanReq, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    GIOI_HAN_THAO_TAC.chan_neu_vuot(bs.MaBacSi); GIOI_HAN_THAO_TAC.ghi(bs.MaBacSi)
    try:
        chu = _sach(req.ChiDan)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    if not chu or len(chu) > 1000:
        raise HTTPException(status_code=422, detail="Chỉ dẫn cần từ 1 đến 1000 ký tự")
    yc = _ca_cua_toi(db, bs, ma)
    yc.ChiDan = chu
    _bao_doi(db, yc, "SOS: bác sĩ gửi chỉ dẫn mới")
    db.commit()
    return {"ok": True}
