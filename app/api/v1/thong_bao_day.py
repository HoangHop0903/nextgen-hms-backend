"""Đăng ký nhận thông báo đẩy (Web Push) cho đội cứu hộ và bệnh nhân. Nguồn sự thật CSDL: sql/37.
  GET  /push/key          khóa công khai của máy chủ (ai cũng đọc được; null nếu máy chủ chưa cấu hình)
  POST /push/subscribe    đăng ký thiết bị này cho tài khoản đang đăng nhập (đội cứu hộ hoặc bệnh nhân)
  POST /push/unsubscribe  hủy đăng ký thiết bị này
  POST /push/test         gửi thử một thông báo tới các thiết bị của chính mình"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core import thong_bao_day as day
from app.core.database import get_db
from app.core.gioi_han import GioiHan
from app.core.tien_ich import bay_gio_vn, tao_ma
from app.core.xac_thuc import yeu_cau_vai_tro
from app.models.cap_cuu import DangKyDay
from app.models.models import TaiKhoan

router = APIRouter()
TOI_DA_THIET_BI = 5
GIOI_HAN_DANG_KY = GioiHan(toi_da=20, cua_so_giay=10 * 60)
GIOI_HAN_THU = GioiHan(toi_da=3, cua_so_giay=10 * 60)
nguoi_dung = yeu_cau_vai_tro("CUUHO", "BENHNHAN", "BACSI")


class Khoa(BaseModel):
    model_config = ConfigDict(extra="forbid")
    p256dh: str = Field(min_length=80, max_length=120)
    auth: str = Field(min_length=20, max_length=40)


class DangKyReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    endpoint: str = Field(min_length=10, max_length=500)
    keys: Khoa


class HuyReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    endpoint: str = Field(min_length=10, max_length=500)


@router.get("/key")
def khoa_may_chu():
    return {"khoa": day.khoa_cong_khai()}


@router.post("/subscribe")
def dang_ky(req: DangKyReq, tk: TaiKhoan = Depends(nguoi_dung), db: Session = Depends(get_db)):
    GIOI_HAN_DANG_KY.chan_neu_vuot(tk.MaTaiKhoan); GIOI_HAN_DANG_KY.ghi(tk.MaTaiKhoan)
    if day.khoa_cong_khai() is None:
        raise HTTPException(status_code=503, detail="Máy chủ chưa bật thông báo đẩy")
    if not day.endpoint_hop_le(req.endpoint) or not day.khoa_hop_le(req.keys.p256dh, req.keys.auth):
        raise HTTPException(status_code=422, detail="Đăng ký thông báo không hợp lệ")
    cu = db.query(DangKyDay).filter(DangKyDay.Endpoint == req.endpoint).first()
    if cu is not None:                                     # cùng thiết bị đổi tài khoản (dùng chung điện thoại): chuyển sang tài khoản hiện tại
        cu.MaTaiKhoan, cu.P256dh, cu.Auth = tk.MaTaiKhoan, req.keys.p256dh, req.keys.auth
    else:
        ds = db.query(DangKyDay).filter(DangKyDay.MaTaiKhoan == tk.MaTaiKhoan).order_by(DangKyDay.NgayTao).all()
        for x in ds[:max(0, len(ds) - TOI_DA_THIET_BI + 1)]:   # quá 5 thiết bị: bỏ thiết bị cũ nhất
            db.delete(x)
        db.add(DangKyDay(MaDangKy=tao_ma("DK"), MaTaiKhoan=tk.MaTaiKhoan, Endpoint=req.endpoint, P256dh=req.keys.p256dh, Auth=req.keys.auth, NgayTao=bay_gio_vn()))
    db.commit()
    return {"ok": True}


@router.post("/unsubscribe")
def huy_dang_ky(req: HuyReq, tk: TaiKhoan = Depends(nguoi_dung), db: Session = Depends(get_db)):
    db.query(DangKyDay).filter(DangKyDay.Endpoint == req.endpoint, DangKyDay.MaTaiKhoan == tk.MaTaiKhoan).delete(synchronize_session=False)
    db.commit()
    return {"ok": True}


@router.post("/test")
def gui_thu(tk: TaiKhoan = Depends(nguoi_dung), db: Session = Depends(get_db)):
    GIOI_HAN_THU.chan_neu_vuot(tk.MaTaiKhoan); GIOI_HAN_THU.ghi(tk.MaTaiKhoan)
    if day.khoa_cong_khai() is None:
        raise HTTPException(status_code=503, detail="Máy chủ chưa bật thông báo đẩy")
    ds = db.query(DangKyDay).filter(DangKyDay.MaTaiKhoan == tk.MaTaiKhoan).all()
    if not ds:
        raise HTTPException(status_code=409, detail="Thiết bị này chưa đăng ký nhận thông báo")
    kq = day.gui_ngay([(s.MaDangKy, s.Endpoint, s.P256dh, s.Auth, {"t": "Thông báo thử", "n": "Thông báo đẩy đang hoạt động trên thiết bị này.", "u": "/", "g": "thu", "r": False}) for s in ds])
    if kq["het"]:
        db.query(DangKyDay).filter(DangKyDay.MaDangKy.in_(kq["het"])).delete(synchronize_session=False)
        db.commit()
    return {"daGui": kq["ok"], "hetHan": len(kq["het"]), "loi": kq["loi"]}
