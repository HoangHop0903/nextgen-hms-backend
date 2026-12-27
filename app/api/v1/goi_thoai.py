"""Gọi thoại trong ca SOS giữa BỆNH NHÂN của ca và BÁC SĨ ĐANG TƯ VẤN ca đó (không ai khác, kể cả đội cứu hộ và quản trị).

  GET  /{ma}/call                  trạng thái cuộc gọi (hỏi mỗi vài giây); ?giu=<mã cuộc> để báo "máy tôi còn đang trong cuộc"
  GET  /{ma}/call/ice              máy chủ STUN/TURN cho trình duyệt
  POST /{ma}/call                  gọi (gửi lời mời SDP)
  POST /{ma}/call/{cuoc}/answer    nghe (gửi trả lời SDP)
  POST /{ma}/call/{cuoc}/end       từ chối / cúp máy

Máy chủ chỉ chuyển SDP; tiếng nói đi thẳng giữa hai máy hoặc qua TURN, không ghi âm. Cuộc gọi tự coi là đã kết thúc khi
đổ chuông quá HAN_CHUONG giây, một bên mất liên lạc quá HAN_MAT giây, ca kết thúc hoặc bác sĩ đổi.
Cấu hình TURN qua biến môi trường TURN_URLS (cách nhau dấu phẩy), TURN_USERNAME, TURN_CREDENTIAL."""
import os
import secrets
from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.v1.cap_cuu import DANG_XU_LY, _khoa_yeu_cau
from app.api.v1.doctor_portal import get_current_doctor
from app.api.v1.patient_portal import get_current_patient
from app.core import thong_bao_day
from app.core.bac_si_cap_cuu import bac_si_nhan
from app.core.database import get_db
from app.core.gioi_han import GioiHan
from app.core.tien_ich import bay_gio_vn
from app.models.cap_cuu import CuocGoiSos, YeuCauCapCuu
from app.models.models import BacSi, BenhNhan

HAN_CHUONG, HAN_MAT = 45, 45   # giây
HAN_MAT_CHUONG = 15            # đang đổ chuông mà máy gọi im quá lâu thì coi như đã đóng trang
HAN_GOI_LAI = 10               # máy của chính mình im quá lâu (tải lại trang) thì cuộc gọi mới được thay cuộc cũ
SDP_TOI_DA = 20000
GIOI_HAN_HOI = GioiHan(toi_da=240, cua_so_giay=60)   # bác sĩ giữ nhiều ca thì mỗi ca hỏi ~24 lần/phút
GIOI_HAN_GOI = GioiHan(toi_da=12, cua_so_giay=10 * 60)

benh_nhan, bac_si = APIRouter(), APIRouter()


class GoiReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    Sdp: str = Field(min_length=10, max_length=SDP_TOI_DA)


def _sdp(chu: str) -> str:
    if not chu.startswith("v=0") or "\x00" in chu or "m=audio" not in chu or "m=video" in chu:
        raise HTTPException(status_code=422, detail="Dữ liệu cuộc gọi không hợp lệ")
    return chu


def _ca(db: Session, ma: str, vai: str, nguoi, khoa: bool = False):
    """(ca, bác sĩ đang tư vấn) nếu người hỏi là bệnh nhân của ca hoặc đúng bác sĩ đó. Còn lại 404, không lộ ca nào tồn tại."""
    if khoa:
        yc = _khoa_yeu_cau(db, ma)
    else:
        yc = db.query(YeuCauCapCuu).filter(YeuCauCapCuu.MaYeuCau == ma).first() if ma.isalnum() and len(ma) <= 10 else None
    if yc is not None and yc.TrangThai in DANG_XU_LY:
        bs = bac_si_nhan(db, yc)
        if vai == "BN" and yc.MaBenhNhan == nguoi.MaBenhNhan:
            return yc, bs
        if vai == "BS" and bs is not None and bs.MaBacSi == nguoi.MaBacSi:
            return yc, bs
    db.rollback()
    raise HTTPException(status_code=404, detail="Không tìm thấy cuộc gọi của ca này")


def _con_song(c: Optional[CuocGoiSos], bs: Optional[BacSi]) -> bool:
    if c is None or c.TrangThai == "KetThuc" or bs is None or c.MaBacSi != bs.MaBacSi:
        return False
    bay_gio = bay_gio_vn()
    if c.TrangThai == "DoChuong":
        goi = c.ThayBN if c.NguoiGoi == "BN" else c.ThayBS
        return bay_gio - c.NgayTao < timedelta(seconds=HAN_CHUONG) and bay_gio - goi < timedelta(seconds=HAN_MAT_CHUONG)
    return bay_gio - min(c.ThayBN, c.ThayBS) < timedelta(seconds=HAN_MAT)


def _trang_thai(db: Session, ma: str, vai: str, nguoi, giu: Optional[str]) -> dict:
    GIOI_HAN_HOI.chan_neu_vuot(vai + nguoi_ma(vai, nguoi)); GIOI_HAN_HOI.ghi(vai + nguoi_ma(vai, nguoi))
    _, bs = _ca(db, ma, vai, nguoi)
    c = db.get(CuocGoiSos, ma)
    if not _con_song(c, bs):
        if c is not None and (c.LoiMoi or c.TraLoi):   # xóa SDP (có địa chỉ mạng) của cuộc đã chết; khóa ca để không xóa nhầm cuộc vừa tạo
            _ca(db, ma, vai, nguoi, khoa=True)
            db.refresh(c)
            if not _con_song(c, bs):
                c.TrangThai, c.LoiMoi, c.TraLoi = "KetThuc", None, None
            db.commit()
        return {"coBacSi": bs is not None, "cuoc": None}
    if giu == c.MaCuocGoi:
        db.query(CuocGoiSos).filter(CuocGoiSos.MaYeuCau == ma, CuocGoiSos.MaCuocGoi == giu).update(
            {CuocGoiSos.ThayBN if vai == "BN" else CuocGoiSos.ThayBS: bay_gio_vn()}, synchronize_session=False)
        db.commit()
        db.refresh(c)
    toi_goi = c.NguoiGoi == vai
    return {"coBacSi": True, "cuoc": {"ma": c.MaCuocGoi, "toiGoi": toi_goi, "trangThai": c.TrangThai,
                                      "loiMoi": c.LoiMoi if not toi_goi and c.TrangThai == "DoChuong" else None,
                                      "traLoi": c.TraLoi if toi_goi and c.TrangThai == "DangGoi" else None}}


def _bo_lai(c: CuocGoiSos, vai: str) -> bool:
    """Cuộc cũ mà máy CỦA NGƯỜI ĐANG GỌI đã bỏ (đang nói hoặc chính họ gọi, nay không còn báo nhịp)."""
    if c.TrangThai == "DoChuong" and c.NguoiGoi != vai:
        return False
    return bay_gio_vn() - (c.ThayBN if vai == "BN" else c.ThayBS) > timedelta(seconds=HAN_GOI_LAI)


def _bac_si_ban(db: Session, bs: BacSi, ma: str, chi_dang_noi: bool) -> bool:
    """Bác sĩ đang có cuộc gọi ở ca KHÁC (không để hai bệnh nhân cùng nghe một bác sĩ)."""
    for c in db.query(CuocGoiSos).filter(CuocGoiSos.MaBacSi == bs.MaBacSi, CuocGoiSos.MaYeuCau != ma, CuocGoiSos.TrangThai != "KetThuc").all():
        if _con_song(c, bs) and (c.TrangThai == "DangGoi" or (not chi_dang_noi and c.NguoiGoi == "BS")):
            return True
    return False


def nguoi_ma(vai: str, nguoi) -> str:
    return nguoi.MaBenhNhan if vai == "BN" else nguoi.MaBacSi


def _ice(db: Session, ma: str, vai: str, nguoi) -> dict:
    GIOI_HAN_HOI.chan_neu_vuot(vai + nguoi_ma(vai, nguoi)); GIOI_HAN_HOI.ghi(vai + nguoi_ma(vai, nguoi))
    _, bs = _ca(db, ma, vai, nguoi)
    if bs is None:
        raise HTTPException(status_code=409, detail="Chưa có bác sĩ nhận tư vấn ca này")
    ds = [{"urls": ["stun:stun.l.google.com:19302"]}]
    urls = [u.strip() for u in os.environ.get("TURN_URLS", "").split(",") if u.strip()]
    ten, mk = os.environ.get("TURN_USERNAME", "").strip(), os.environ.get("TURN_CREDENTIAL", "").strip()
    co_turn = bool(urls and ten and mk)
    if co_turn:
        ds.append({"urls": urls, "username": ten, "credential": mk})
    return {"iceServers": ds, "coTrungChuyen": co_turn}


def _goi(db: Session, ma: str, vai: str, nguoi, sdp: str) -> dict:
    khoa = vai + nguoi_ma(vai, nguoi)
    GIOI_HAN_GOI.chan_neu_vuot(khoa)   # chỉ đếm cuộc gọi thành công, lần bị từ chối không tính
    sdp = _sdp(sdp)
    yc, bs = _ca(db, ma, vai, nguoi, khoa=True)
    if bs is None:
        db.rollback()
        raise HTTPException(status_code=409, detail="Chưa có bác sĩ nhận tư vấn ca này")
    c = db.get(CuocGoiSos, ma)
    if _con_song(c, bs) and not _bo_lai(c, vai):
        db.rollback()
        raise HTTPException(status_code=409, detail="Đang có cuộc gọi, hãy nghe hoặc cúp máy trước")
    if vai == "BS" and _bac_si_ban(db, bs, ma, chi_dang_noi=False):
        db.rollback()
        raise HTTPException(status_code=409, detail="Bạn đang trong cuộc gọi ở ca khác")
    if c is None:
        c = CuocGoiSos(MaYeuCau=ma)
        db.add(c)
    bay_gio = bay_gio_vn()
    c.MaCuocGoi, c.MaBacSi, c.NguoiGoi, c.TrangThai = secrets.token_hex(16), bs.MaBacSi, vai, "DoChuong"
    c.LoiMoi, c.TraLoi, c.NgayTao, c.ThayBN, c.ThayBS = sdp, None, bay_gio, bay_gio, bay_gio
    ma_cuoc = c.MaCuocGoi
    # chữ hiện trên màn hình khóa: không đưa tên hay bệnh
    if vai == "BN":
        thong_bao_day.xep_hang(db, bs.MaTaiKhoan, {"t": "SOS: có cuộc gọi đến", "n": "Mở trang Cấp cứu để nghe.", "u": "/bac-si/cap-cuu.html", "g": "goi-" + ma, "r": True})
    else:
        bn = db.get(BenhNhan, yc.MaBenhNhan)
        thong_bao_day.xep_hang(db, bn.MaTaiKhoan, {"t": "Bác sĩ đang gọi bạn", "n": "Mở trang Cấp cứu để nghe.", "u": "/benh-nhan/cap-cuu.html", "g": "goi-" + ma, "r": True})
    db.commit()
    GIOI_HAN_GOI.ghi(khoa)
    return {"ma": ma_cuoc}


def _cuoc_cua_ca(db: Session, ma: str, vai: str, nguoi, cuoc: str):
    _, bs = _ca(db, ma, vai, nguoi, khoa=True)
    c = db.get(CuocGoiSos, ma)
    return bs, c if c is not None and c.MaCuocGoi == cuoc else None


def _nghe(db: Session, ma: str, vai: str, nguoi, cuoc: str, sdp: str) -> dict:
    sdp = _sdp(sdp)
    bs, c = _cuoc_cua_ca(db, ma, vai, nguoi, cuoc)
    if not _con_song(c, bs) or c.TrangThai != "DoChuong" or c.NguoiGoi == vai:
        db.rollback()
        raise HTTPException(status_code=409, detail="Cuộc gọi đã kết thúc")
    if vai == "BS" and _bac_si_ban(db, bs, ma, chi_dang_noi=True):
        db.rollback()
        raise HTTPException(status_code=409, detail="Bạn đang trong cuộc gọi ở ca khác")
    bay_gio = bay_gio_vn()
    c.TrangThai, c.TraLoi, c.LoiMoi, c.ThayBN, c.ThayBS = "DangGoi", sdp, None, bay_gio, bay_gio
    db.commit()
    return {"ok": True}


def _cup(db: Session, ma: str, vai: str, nguoi, cuoc: str) -> dict:
    _, c = _cuoc_cua_ca(db, ma, vai, nguoi, cuoc)
    if c is not None:
        c.TrangThai, c.LoiMoi, c.TraLoi = "KetThuc", None, None
    db.commit()
    return {"ok": True}


@benh_nhan.get("/{ma}/call")
def bn_xem(ma: str, giu: Optional[str] = None, p: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    return _trang_thai(db, ma, "BN", p, giu)


@benh_nhan.get("/{ma}/call/ice")
def bn_ice(ma: str, p: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    return _ice(db, ma, "BN", p)


@benh_nhan.post("/{ma}/call")
def bn_goi(ma: str, req: GoiReq, p: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    return _goi(db, ma, "BN", p, req.Sdp)


@benh_nhan.post("/{ma}/call/{cuoc}/answer")
def bn_nghe(ma: str, cuoc: str, req: GoiReq, p: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    return _nghe(db, ma, "BN", p, cuoc, req.Sdp)


@benh_nhan.post("/{ma}/call/{cuoc}/end")
def bn_cup(ma: str, cuoc: str, p: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    return _cup(db, ma, "BN", p, cuoc)


@bac_si.get("/{ma}/call")
def bs_xem(ma: str, giu: Optional[str] = None, b: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    return _trang_thai(db, ma, "BS", b, giu)


@bac_si.get("/{ma}/call/ice")
def bs_ice(ma: str, b: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    return _ice(db, ma, "BS", b)


@bac_si.post("/{ma}/call")
def bs_goi(ma: str, req: GoiReq, b: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    return _goi(db, ma, "BS", b, req.Sdp)


@bac_si.post("/{ma}/call/{cuoc}/answer")
def bs_nghe(ma: str, cuoc: str, req: GoiReq, b: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    return _nghe(db, ma, "BS", b, cuoc, req.Sdp)


@bac_si.post("/{ma}/call/{cuoc}/end")
def bs_cup(ma: str, cuoc: str, b: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    return _cup(db, ma, "BS", b, cuoc)
