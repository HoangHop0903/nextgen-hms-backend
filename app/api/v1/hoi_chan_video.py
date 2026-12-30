"""Video nhóm trong phòng hội chẩn (chỉ bác sĩ của phòng, tối đa TOI_DA người). Máy chủ chỉ giữ danh sách người trong cuộc và chuyển SDP.

  GET    /{ma}/video[?phien=]   ai đang trong cuộc; có phien thì giữ nhịp và nhận SDP gửi cho mình
  POST   /{ma}/video/join       vào cuộc: trả phiên mới + máy chủ STUN/TURN
  POST   /{ma}/video/signal     gửi offer / answer cho một người trong cuộc
  POST   /{ma}/video/leave      rời cuộc

Ai vào được: đúng người vào được phòng (hoi_chan._phong). Bị mời ra thì không còn trong danh sách, máy người khác tự ngắt ở lần hỏi kế."""
import datetime
import secrets
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.v1.doctor_portal import get_current_doctor
from app.api.v1.hoi_chan import _han_che, _khach, _phong
from app.core.database import get_db
from app.core.gioi_han import GioiHan
from app.core.turn import may_chu_ice
from app.models.cap_cuu import HoiChanTinHieu, HoiChanVideo
from app.models.models import BacSi

router = APIRouter()

TOI_DA = 4                 # mỗi máy gửi hình thẳng tới từng máy khác, đông hơn thì giật
GIAY_SONG = 15             # im quá ngần này giây thì coi như đã rời
GIAY_TIN = 60              # SDP cũ hơn thì xóa
GIOI_HAN_HOI = GioiHan(toi_da=150, cua_so_giay=60)     # hỏi 2 giây một lần
GIOI_HAN_VAO = GioiHan(toi_da=20, cua_so_giay=10 * 60)  # mỗi lần vào là một lần xin mật khẩu TURN
GIOI_HAN_TIN = GioiHan(toi_da=120, cua_so_giay=60)


class PhienReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    Phien: str = Field(min_length=16, max_length=32, pattern="^[0-9a-f]+$")


class TinReq(PhienReq):
    Den: str = Field(min_length=16, max_length=32, pattern="^[0-9a-f]+$")
    Loai: Literal["offer", "answer"]
    Sdp: str = Field(min_length=10, max_length=40000)


def _bay_gio() -> datetime.datetime:
    return datetime.datetime.utcnow() + datetime.timedelta(hours=7)


def _trong_cuoc(db: Session, ma: str, chu_tri: BacSi) -> list:
    """[(dòng video, bác sĩ)] đang còn nhịp VÀ vẫn là người của phòng."""
    hop_le = {chu_tri.MaBacSi: chu_tri}
    hop_le.update({b.MaBacSi: b for b, _ in _khach(db, ma, chu_tri.MaBacSi)})
    moc = _bay_gio() - datetime.timedelta(seconds=GIAY_SONG)
    ds = db.query(HoiChanVideo).filter(HoiChanVideo.MaYeuCau == ma, HoiChanVideo.NhipLuc >= moc).order_by(HoiChanVideo.MaBacSi).all()
    return [(v, hop_le[v.MaBacSi]) for v in ds if v.MaBacSi in hop_le]


def _cua_toi(db: Session, ma: str, bs: BacSi, phien: str) -> HoiChanVideo:
    """Phiên phải đúng là phiên hiện tại của bác sĩ này (vào ở máy khác thì phiên cũ hết hiệu lực)."""
    v = db.get(HoiChanVideo, (ma, bs.MaBacSi))
    if v is None or not secrets.compare_digest(v.Phien, phien):
        db.rollback()
        raise HTTPException(status_code=409, detail="Bạn đã rời cuộc gọi hoặc đang vào ở máy khác")
    return v


def _xoa_tin(db: Session, ma: str, phien: str) -> None:
    db.query(HoiChanTinHieu).filter(HoiChanTinHieu.MaYeuCau == ma, (HoiChanTinHieu.TuPhien == phien) | (HoiChanTinHieu.DenPhien == phien)).delete(synchronize_session=False)


@router.get("/{ma}/video")
def xem(ma: str, phien: Optional[str] = None, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    _han_che(GIOI_HAN_HOI, bs.MaBacSi)
    _, chu_tri = _phong(db, bs, ma)
    tin = []
    if phien:
        _cua_toi(db, ma, bs, phien)
        db.query(HoiChanVideo).filter(HoiChanVideo.MaYeuCau == ma, HoiChanVideo.MaBacSi == bs.MaBacSi, HoiChanVideo.Phien == phien
                                      ).update({"NhipLuc": _bay_gio()}, synchronize_session=False)
        db.query(HoiChanTinHieu).filter(HoiChanTinHieu.MaYeuCau == ma, HoiChanTinHieu.NgayTao < _bay_gio() - datetime.timedelta(seconds=GIAY_TIN)).delete(synchronize_session=False)
        db.commit()
    trong = _trong_cuoc(db, ma, chu_tri)
    if phien:
        con = {v.Phien for v, _ in trong}
        tin = [{"id": t.Id, "tu": t.TuPhien, "loai": t.Loai, "sdp": t.Sdp} for t in
               db.query(HoiChanTinHieu).filter(HoiChanTinHieu.MaYeuCau == ma, HoiChanTinHieu.DenPhien == phien).order_by(HoiChanTinHieu.Id).all() if t.TuPhien in con]
    return {"nguoi": [{"phien": v.Phien if phien else None, "hoTen": b.HoTen, "laToi": b.MaBacSi == bs.MaBacSi} for v, b in trong], "tin": tin, "toiDa": TOI_DA}


@router.post("/{ma}/video/join")
def vao(ma: str, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    _han_che(GIOI_HAN_VAO, bs.MaBacSi)
    _phong(db, bs, ma)
    db.rollback()
    ice = may_chu_ice()                       # gọi ra ngoài TRƯỚC khi khóa ca
    _, chu_tri = _phong(db, bs, ma, khoa=True)
    if sum(1 for v, b in _trong_cuoc(db, ma, chu_tri) if b.MaBacSi != bs.MaBacSi) >= TOI_DA:   # người khác đã đủ TOI_DA
        db.rollback()
        raise HTTPException(status_code=409, detail="Cuộc gọi đã đủ %d người" % TOI_DA)
    phien = secrets.token_hex(12)
    v = db.get(HoiChanVideo, (ma, bs.MaBacSi))
    if v is None:
        db.add(HoiChanVideo(MaYeuCau=ma, MaBacSi=bs.MaBacSi, Phien=phien, NhipLuc=_bay_gio()))
    else:
        _xoa_tin(db, ma, v.Phien)
        v.Phien, v.NhipLuc = phien, _bay_gio()
    db.commit()
    return {"phien": phien, **ice}


@router.post("/{ma}/video/signal")
def gui_tin(ma: str, req: TinReq, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    _han_che(GIOI_HAN_TIN, bs.MaBacSi)
    if not req.Sdp.startswith("v=0") or "\x00" in req.Sdp:
        raise HTTPException(status_code=422, detail="Dữ liệu cuộc gọi không hợp lệ")
    _, chu_tri = _phong(db, bs, ma, khoa=True)
    _cua_toi(db, ma, bs, req.Phien)
    if req.Den == req.Phien or req.Den not in {v.Phien for v, _ in _trong_cuoc(db, ma, chu_tri)}:
        db.rollback()
        raise HTTPException(status_code=409, detail="Người kia đã rời cuộc gọi")
    db.query(HoiChanTinHieu).filter(HoiChanTinHieu.MaYeuCau == ma, HoiChanTinHieu.TuPhien == req.Phien, HoiChanTinHieu.DenPhien == req.Den).delete(synchronize_session=False)
    db.add(HoiChanTinHieu(MaYeuCau=ma, TuPhien=req.Phien, DenPhien=req.Den, Loai=req.Loai, Sdp=req.Sdp, NgayTao=_bay_gio()))
    db.commit()
    return {"ok": True}


@router.post("/{ma}/video/leave")
def roi(ma: str, req: PhienReq, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Không đòi còn quyền vào phòng: rời và dọn dòng CỦA CHÍNH MÌNH lúc nào cũng được."""
    if not ma.isalnum() or len(ma) > 10:
        return {"ok": True}
    n = db.query(HoiChanVideo).filter(HoiChanVideo.MaYeuCau == ma, HoiChanVideo.MaBacSi == bs.MaBacSi, HoiChanVideo.Phien == req.Phien).delete(synchronize_session=False)
    if n:
        _xoa_tin(db, ma, req.Phien)
    db.commit()
    return {"ok": True}
