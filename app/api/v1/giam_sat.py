"""Giám sát nguy kịch tự động (xem app/core/giam_sat.py).
  benh_nhan (/patient/auto-emergency): bệnh nhân bật/tắt "Tự động gọi cấp cứu khi nguy kịch", điện thoại gửi vị trí
  quan_tri  (/admin/patient/{ma}/vitals/scenario): admin khởi chạy / kết thúc ca theo dõi khẩn cho bệnh nhân ĐÃ bật"""
import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.api.v1 import sinh_hieu
from app.api.v1.cap_cuu import ViTri
from app.api.v1.patient_portal import get_current_patient
from app.core import giam_sat
from app.core.database import get_db
from app.core.gioi_han import GioiHan
from app.core.tien_ich import bay_gio_vn
from app.core.xac_thuc import yeu_cau_vai_tro
from app.models.cap_cuu import GiamSatNguyKich, ViTriBenhNhan, YeuCauCapCuu
from app.models.models import BenhNhan, TaiKhoan

benh_nhan = APIRouter()
quan_tri = APIRouter()
log = logging.getLogger(__name__)
GIOI_HAN_VI_TRI = GioiHan(toi_da=30, cua_so_giay=60)        # theo bệnh nhân (điện thoại gửi ~20 giây/lần)
GIOI_HAN_DONG_Y = GioiHan(toi_da=10, cua_so_giay=10 * 60)   # theo bệnh nhân
GIOI_HAN_BAT = GioiHan(toi_da=20, cua_so_giay=10 * 60)       # theo tài khoản admin


class DongYReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    DongY: bool


# ============================================================ Bệnh nhân
@benh_nhan.get("/status")
def trang_thai(patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    vt = db.get(ViTriBenhNhan, patient.MaBenhNhan)
    return {"choPhep": bool(vt and vt.ChoPhep), "capNhat": vt.CapNhat.isoformat() if vt and vt.CapNhat else None}


@benh_nhan.put("/consent")
def dong_y(req: DongYReq, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    GIOI_HAN_DONG_Y.chan_neu_vuot(patient.MaBenhNhan); GIOI_HAN_DONG_Y.ghi(patient.MaBenhNhan)
    vt = db.query(ViTriBenhNhan).filter(ViTriBenhNhan.MaBenhNhan == patient.MaBenhNhan).with_for_update().first()
    if vt is None:
        vt = ViTriBenhNhan(MaBenhNhan=patient.MaBenhNhan, ChoPhep=False)
        db.add(vt)
    vt.ChoPhep = req.DongY
    if not req.DongY:                                   # rút lại đồng ý: xóa vị trí đã lưu và dừng mọi ca theo dõi khẩn
        vt.ViDo = vt.KinhDo = vt.DoChinhXac = vt.CapNhat = None
        giam_sat.ket_thuc(db, patient.MaBenhNhan)
    db.commit()
    return {"choPhep": req.DongY}


@benh_nhan.post("/location")
def gui_vi_tri(req: ViTri, patient: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    GIOI_HAN_VI_TRI.chan_neu_vuot(patient.MaBenhNhan); GIOI_HAN_VI_TRI.ghi(patient.MaBenhNhan)
    vt = db.query(ViTriBenhNhan).filter(ViTriBenhNhan.MaBenhNhan == patient.MaBenhNhan).with_for_update().first()
    if vt is None or not vt.ChoPhep:
        db.rollback()
        raise HTTPException(status_code=409, detail="Bạn chưa bật tính năng tự động gọi cấp cứu")
    vt.ViDo, vt.KinhDo, vt.DoChinhXac, vt.CapNhat = req.ViDo, req.KinhDo, req.DoChinhXac, bay_gio_vn()
    db.flush()
    if giam_sat.ca_dang_chay(db, patient.MaBenhNhan) is not None:
        sinh_hieu._tra_ve(db, patient.MaBenhNhan)        # điện thoại gửi vị trí ~20 giây/lần cũng chấm điểm: phát hiện không phụ thuộc có ai đang mở trang sinh hiệu; đã phát hiện mà chờ vị trí thì tạo yêu cầu ngay (tự commit)
    db.commit()
    return {"ok": True}


# ============================================================ Admin
def _trang_thai_ca(db: Session, ma: str) -> dict:
    row = giam_sat.ca_dang_chay(db, ma)
    return {"dangChay": row is not None, "nguyKich": bool(row and row.DaPhatHien), "caCapCuu": giam_sat._tom_tat_ca(db, row.MaYeuCau) if row else None}


@quan_tri.post("/patient/{ma}/vitals/scenario")
def bat_dau(ma: str, tk: TaiKhoan = Depends(yeu_cau_vai_tro("ADMIN")), db: Session = Depends(get_db)):
    GIOI_HAN_BAT.chan_neu_vuot(tk.MaTaiKhoan); GIOI_HAN_BAT.ghi(tk.MaTaiKhoan)
    if not db.query(BenhNhan.MaBenhNhan).filter(BenhNhan.MaBenhNhan == ma).first():
        raise HTTPException(status_code=404, detail="Không tìm thấy bệnh nhân")
    vt = db.get(ViTriBenhNhan, ma)
    if vt is None or not vt.ChoPhep:
        raise HTTPException(status_code=409, detail="Bệnh nhân chưa bật \"Tự động gọi cấp cứu\" trên điện thoại (mục Cấp cứu), nên chưa thể chạy theo dõi khẩn.")
    row = db.query(GiamSatNguyKich).filter(GiamSatNguyKich.MaBenhNhan == ma).with_for_update().first()
    if row is not None and giam_sat.ca_dang_chay(db, ma) is not None:
        return _trang_thai_ca(db, ma)                   # đang chạy: lặp lại không có tác dụng thêm
    if db.query(YeuCauCapCuu.MaYeuCau).filter(YeuCauCapCuu.MaBenhNhan == ma, YeuCauCapCuu.TrangThai.in_(giam_sat.DANG_XU_LY)).first():
        raise HTTPException(status_code=409, detail="Bệnh nhân đang có một yêu cầu cấp cứu chưa kết thúc")
    if row is None:
        row = GiamSatNguyKich(MaBenhNhan=ma, BatDau=bay_gio_vn())
        db.add(row)
    row.BatDau, row.DaPhatHien, row.ThongSo, row.MaYeuCau, row.TuTao, row.KetThuc, row.MaTaiKhoanBat = bay_gio_vn(), False, None, None, False, None, tk.MaTaiKhoan
    db.commit()
    log.warning("GIAM_SAT bat dau: admin=%s benh_nhan=%s", tk.MaTaiKhoan, ma)
    return _trang_thai_ca(db, ma)


@quan_tri.delete("/patient/{ma}/vitals/scenario")
def ket_thuc(ma: str, tk: TaiKhoan = Depends(yeu_cau_vai_tro("ADMIN")), db: Session = Depends(get_db)):
    giam_sat.ket_thuc(db, ma)
    db.commit()
    log.warning("GIAM_SAT ket thuc boi admin=%s benh_nhan=%s", tk.MaTaiKhoan, ma)
    return {"dangChay": False}
