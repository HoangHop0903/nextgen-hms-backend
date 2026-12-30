"""Phòng hội chẩn của ca SOS (giai đoạn 1: chưa video, chưa AI). Thiết kế: THIET_KE_PHONG_HOI_CHAN.md.

  Bác sĩ (/doctor/consult)
    GET    ""                          các ca tôi đang được mời hội chẩn
    GET    /{ma}, /{ma}/vitals         phòng (hồ sơ tóm tắt, bác sĩ, tin) và sinh hiệu mô phỏng
    GET    /{ma}/candidates            (chủ trì) bác sĩ mời được
    POST   /{ma}/members               (chủ trì) mời;  DELETE /{ma}/members/{bs} mời ra
    POST   /{ma}/messages              chat
    POST   /{ma}/orders                (chủ trì) ra chỉ định;  POST /{ma}/orders/{tin}/cancel hủy
  Đội đang nhận ca (/rescue/consult)
    GET    /{ma}                       chỉ định, chat, số đo
    POST   /{ma}/messages, /{ma}/vitals
    POST   /{ma}/orders/{tin}/ack      DaNhan rồi DaLam

Chủ trì = bác sĩ đang nhận tư vấn ca (YeuCauCapCuu.MaBacSiTuVan). Khách chỉ hợp lệ khi người mời họ ĐANG là chủ trì.
Ca đóng thì không ai mở được. Mọi trường hợp không được xem trả 404 để không lộ ca nào tồn tại. Thao tác ghi khóa dòng ca."""
import datetime
import json
import logging
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.v1.cap_cuu import DANG_LAM, DANG_XU_LY, _ho_so_tom_tat, _khoa_yeu_cau, _sach, _sinh_hieu_watch, get_current_rescue
from app.api.v1.doctor_portal import get_current_doctor
from app.core import thong_bao_day
from app.core.bac_si_cap_cuu import _hoat_dong, bac_si_nhan, bao_bac_si, dang_truc
from app.core.database import get_db
from app.core.gioi_han import GioiHan
from app.core.tien_ich import bay_gio_vn, tao_ma
from app.models.cap_cuu import DoiCuuHo, HoiChanThanhVien, HoiChanTin, NhatKyXemCapCuu, YeuCauCapCuu
from app.models.models import BacSi, DatLichKham, LichLamViec, PhieuKham, PhieuTiepNhan

bac_si, doi = APIRouter(), APIRouter()
log = logging.getLogger(__name__)

KHACH_TOI_DA = 6
TIN_TOI_DA = 500          # mỗi ca
GIAY_CHONG_TRUNG = 30     # chỉ định giống hệt trong ngần này giây bị coi là gửi trùng
GIAY_CO_MAT = 15          # mở phòng trong ngần này giây thì coi là "đang trong phòng"
# trang hỏi phòng 3 giây một lần, tối đa vài ca / vài tab
GIOI_HAN_HOI = GioiHan(toi_da=120, cua_so_giay=60)
GIOI_HAN_SINH_HIEU = GioiHan(toi_da=240, cua_so_giay=60)
GIOI_HAN_GUI = GioiHan(toi_da=60, cua_so_giay=10 * 60)
GIOI_HAN_XAC_NHAN = GioiHan(toi_da=120, cua_so_giay=10 * 60)   # riêng: chat/số đo nhiều không được chặn việc xác nhận chỉ định
GIOI_HAN_HUY = GioiHan(toi_da=60, cua_so_giay=10 * 60)   # riêng: chat nhiều không được chặn việc hủy chỉ định


class NoiDungReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    NoiDung: str = Field(min_length=1, max_length=1000)


class MoiReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    MaBacSi: str = Field(min_length=1, max_length=10)


class BuocReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    Buoc: Literal["DaNhan", "DaLam"]


class SoDoReq(BaseModel):
    """Số đội đo tại chỗ (nhập tay). Khoảng hợp lệ chỉ để chặn gõ nhầm, không phải ngưỡng bệnh lý."""
    model_config = ConfigDict(extra="forbid")
    mach: Optional[int] = Field(None, ge=0, le=300)   # 0 = ngừng tim
    tamThu: Optional[int] = Field(None, ge=0, le=300)
    tamTruong: Optional[int] = Field(None, ge=0, le=200)
    nhipTho: Optional[int] = Field(None, ge=0, le=80)
    spo2: Optional[int] = Field(None, ge=50, le=100)
    nhietDo: Optional[float] = Field(None, ge=25, le=45, allow_inf_nan=False)

    @model_validator(mode="after")
    def _hop_le(self):
        if not self.model_dump(exclude_none=True):
            raise ValueError("Cần ít nhất một số đo")
        if (self.tamThu is None) != (self.tamTruong is None):
            raise ValueError("Huyết áp cần đủ cả tâm thu và tâm trương")
        if self.tamThu is not None and self.tamTruong >= self.tamThu and not (self.tamThu == 0 and self.tamTruong == 0):
            raise ValueError("Huyết áp tâm trương phải nhỏ hơn tâm thu")
        return self


def _han_che(gioi_han: GioiHan, khoa: str) -> None:
    gioi_han.chan_neu_vuot(khoa); gioi_han.ghi(khoa)


def _chu(v: str) -> str:
    try:
        chu = _sach(v)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    if not chu or len(chu) > 500:
        raise HTTPException(status_code=422, detail="Nội dung cần từ 1 đến 500 ký tự")
    return chu


def _khong_thay(db: Session):
    db.rollback()
    raise HTTPException(status_code=404, detail="Không tìm thấy phòng hội chẩn bạn được vào")


def _phong(db: Session, bs: BacSi, ma: str, khoa: bool = False):
    """(ca, chủ trì) nếu bác sĩ này là chủ trì, hoặc là khách do chính chủ trì đó mời."""
    if khoa:
        yc = _khoa_yeu_cau(db, ma)
    else:
        yc = db.query(YeuCauCapCuu).filter(YeuCauCapCuu.MaYeuCau == ma).first() if ma.isalnum() and len(ma) <= 10 else None
    if yc is not None and yc.TrangThai in DANG_XU_LY:
        chu_tri = bac_si_nhan(db, yc)
        if chu_tri is not None:
            if chu_tri.MaBacSi == bs.MaBacSi:
                return yc, chu_tri
            tv = db.get(HoiChanThanhVien, (ma, bs.MaBacSi))
            if tv is not None and tv.MaBacSiMoi == chu_tri.MaBacSi:
                return yc, chu_tri
    _khong_thay(db)


def _phong_chu_tri(db: Session, bs: BacSi, ma: str) -> YeuCauCapCuu:
    yc, chu_tri = _phong(db, bs, ma, khoa=True)
    if chu_tri.MaBacSi != bs.MaBacSi:
        db.rollback()
        raise HTTPException(status_code=403, detail="Chỉ bác sĩ chủ trì làm được việc này")
    return yc


def _phong_doi(db: Session, d: DoiCuuHo, ma: str, khoa: bool = False) -> YeuCauCapCuu:
    if khoa:
        yc = _khoa_yeu_cau(db, ma)
    else:
        yc = db.query(YeuCauCapCuu).filter(YeuCauCapCuu.MaYeuCau == ma).first() if ma.isalnum() and len(ma) <= 10 else None
    if yc is None or yc.MaDoi != d.MaDoi or yc.TrangThai not in DANG_LAM:
        _khong_thay(db)
    return yc


def _them_tin(db: Session, ma: str, loai: str, noi_dung: str, ma_bs: Optional[str] = None, ma_doi: Optional[str] = None) -> None:
    if db.query(HoiChanTin.MaTin).filter(HoiChanTin.MaYeuCau == ma).count() >= TIN_TOI_DA:
        db.rollback()
        raise HTTPException(status_code=409, detail="Phòng này đã đầy tin, không gửi thêm được")
    db.add(HoiChanTin(MaTin=tao_ma("HT"), MaYeuCau=ma, Loai=loai, NoiDung=noi_dung, MaBacSi=ma_bs, MaDoi=ma_doi,
                      NgayTao=datetime.datetime.utcnow() + datetime.timedelta(hours=7)))   # giữ micro giây: tin cùng một giây không bị xáo thứ tự


def _ds_tin(db: Session, ma: str) -> list:
    ds = db.query(HoiChanTin).filter(HoiChanTin.MaYeuCau == ma).order_by(HoiChanTin.NgayTao, HoiChanTin.MaTin).all()
    bs_ids, doi_ids = {t.MaBacSi for t in ds if t.MaBacSi}, {t.MaDoi for t in ds if t.MaDoi}
    ten_bs = dict(db.query(BacSi.MaBacSi, BacSi.HoTen).filter(BacSi.MaBacSi.in_(bs_ids)).all()) if bs_ids else {}
    ten_doi = dict(db.query(DoiCuuHo.MaDoi, DoiCuuHo.TenDoi).filter(DoiCuuHo.MaDoi.in_(doi_ids)).all()) if doi_ids else {}
    return [{"ma": t.MaTin, "loai": t.Loai, "tu": ten_bs.get(t.MaBacSi) if t.MaBacSi else ten_doi.get(t.MaDoi), "laBacSi": bool(t.MaBacSi),
             "noiDung": json.loads(t.NoiDung) if t.Loai == "SoDo" else t.NoiDung,
             "luc": t.NgayTao, "lucNhan": t.NgayNhan, "lucLam": t.NgayLam, "lucHuy": t.NgayHuy} for t in ds]


def _co_mat(tv: Optional[HoiChanThanhVien]) -> bool:
    return bool(tv and tv.ThayLuc and bay_gio_vn() - tv.ThayLuc < datetime.timedelta(seconds=GIAY_CO_MAT))


def _khach(db: Session, ma: str, ma_chu_tri: str) -> list:
    """[(thành viên, bác sĩ)] khách hợp lệ còn hoạt động."""
    return (_hoat_dong(db).join(HoiChanThanhVien, HoiChanThanhVien.MaBacSi == BacSi.MaBacSi).add_entity(HoiChanThanhVien)
            .filter(HoiChanThanhVien.MaYeuCau == ma, HoiChanThanhVien.MaBacSiMoi == ma_chu_tri, HoiChanThanhVien.MaBacSi != ma_chu_tri)
            .order_by(BacSi.HoTen).all())


def _da_kham(db: Session, ma_benh_nhan: str) -> set:
    return {r[0] for r in db.query(LichLamViec.MaBacSi).join(DatLichKham, DatLichKham.MaLichLamViec == LichLamViec.MaLichLamViec)
            .join(PhieuTiepNhan, PhieuTiepNhan.MaDatLich == DatLichKham.MaDatLich)
            .join(PhieuKham, PhieuKham.MaPhieuTiepNhan == PhieuTiepNhan.MaPhieuTiepNhan)
            .filter(DatLichKham.MaBenhNhan == ma_benh_nhan).distinct().all()}


# ====================================================================== Bác sĩ
@bac_si.get("")
def phong_duoc_moi(bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    ds = []
    q = (db.query(YeuCauCapCuu, HoiChanThanhVien).join(HoiChanThanhVien, HoiChanThanhVien.MaYeuCau == YeuCauCapCuu.MaYeuCau)
         .filter(HoiChanThanhVien.MaBacSi == bs.MaBacSi, YeuCauCapCuu.TrangThai.in_(DANG_XU_LY)).order_by(YeuCauCapCuu.NgayTao))
    for yc, tv in q.all():
        chu_tri = bac_si_nhan(db, yc)
        if chu_tri is not None and chu_tri.MaBacSi != bs.MaBacSi and tv.MaBacSiMoi == chu_tri.MaBacSi:
            ds.append({"ma": yc.MaYeuCau, "chuTri": chu_tri.HoTen, "ngayTao": yc.NgayTao})
    return {"phong": ds}


@bac_si.get("/{ma}")
def xem_phong(ma: str, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    _han_che(GIOI_HAN_HOI, bs.MaBacSi)
    yc, chu_tri = _phong(db, bs, ma)
    la_chu_tri = chu_tri.MaBacSi == bs.MaBacSi
    d = db.get(DoiCuuHo, yc.MaDoi) if yc.MaDoi else None
    khach = _khach(db, ma, chu_tri.MaBacSi)
    kq = {
        "ca": {"ma": yc.MaYeuCau, "trangThai": yc.TrangThai, "moTa": yc.MoTa, "ngayTao": yc.NgayTao},
        "laChuTri": la_chu_tri,
        "benhNhan": _ho_so_tom_tat(db, yc.MaBenhNhan, la_chu_tri),   # ghi chú hồ sơ (có thể chứa liên lạc) chỉ cho chủ trì
        "doi": {"tenDoi": d.TenDoi, "bienSo": d.BienSo} if d else None,
        "bacSi": [{"ma": chu_tri.MaBacSi, "hoTen": chu_tri.HoTen, "chuTri": True, "coMat": la_chu_tri or _co_mat(db.get(HoiChanThanhVien, (ma, chu_tri.MaBacSi)))}]
                 + [{"ma": b.MaBacSi, "hoTen": b.HoTen, "chuTri": False, "coMat": b.MaBacSi == bs.MaBacSi or _co_mat(tv)} for b, tv in khach],
        "tin": _ds_tin(db, ma),
    }
    # ghi nhịp hiện diện + nhật ký mở hồ sơ; hai tab ghi trùng lúc thì bỏ qua
    try:
        if db.get(NhatKyXemCapCuu, (ma, bs.MaBacSi)) is None:
            db.add(NhatKyXemCapCuu(MaYeuCau=ma, MaBacSi=bs.MaBacSi, LucXem=bay_gio_vn()))
            log.info("Bác sĩ %s xem hồ sơ qua phòng hội chẩn (ca %s)", bs.MaBacSi, ma)
            db.flush()
        if la_chu_tri:
            tv = db.get(HoiChanThanhVien, (ma, bs.MaBacSi))
            if tv is None:
                tv = HoiChanThanhVien(MaYeuCau=ma, MaBacSi=bs.MaBacSi)
                db.add(tv)
            tv.MaBacSiMoi, tv.ThayLuc = bs.MaBacSi, bay_gio_vn()
        elif not db.query(HoiChanThanhVien).filter(HoiChanThanhVien.MaYeuCau == ma, HoiChanThanhVien.MaBacSi == bs.MaBacSi, HoiChanThanhVien.MaBacSiMoi == chu_tri.MaBacSi
                                                   ).update({"ThayLuc": bay_gio_vn()}, synchronize_session=False):
            _khong_thay(db)   # vừa bị mời ra giữa lúc đang hỏi: không được chèn lại dòng thành viên
        db.commit()
    except IntegrityError:
        db.rollback()
    return kq


@bac_si.get("/{ma}/vitals")
def sinh_hieu(ma: str, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    _han_che(GIOI_HAN_SINH_HIEU, bs.MaBacSi)
    yc, _ = _phong(db, bs, ma)
    return _sinh_hieu_watch(db, yc.MaBenhNhan)


@bac_si.get("/{ma}/candidates")
def bac_si_moi_duoc(ma: str, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    _han_che(GIOI_HAN_HOI, bs.MaBacSi)
    yc = _phong_chu_tri(db, bs, ma)
    truc = {b.MaBacSi for b in dang_truc(db)}
    kham = _da_kham(db, yc.MaBenhNhan)
    da_moi = {b.MaBacSi for b, _ in _khach(db, ma, bs.MaBacSi)}
    ids = (truc | kham) - da_moi - {bs.MaBacSi}
    ds = [{"ma": b.MaBacSi, "hoTen": b.HoTen, "dangTruc": b.MaBacSi in truc, "daKham": b.MaBacSi in kham}
          for b in _hoat_dong(db).filter(BacSi.MaBacSi.in_(ids)).all()] if ids else []
    db.rollback()   # nhả khóa ca
    return {"bacSi": sorted(ds, key=lambda x: (not x["daKham"], not x["dangTruc"], x["hoTen"]))}


@bac_si.post("/{ma}/members")
def moi(ma: str, req: MoiReq, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    _han_che(GIOI_HAN_GUI, bs.MaBacSi)
    yc = _phong_chu_tri(db, bs, ma)
    b = _hoat_dong(db).filter(BacSi.MaBacSi == req.MaBacSi).first()
    if b is None or b.MaBacSi == bs.MaBacSi or (b.MaBacSi not in {x.MaBacSi for x in dang_truc(db)} and b.MaBacSi not in _da_kham(db, yc.MaBenhNhan)):
        db.rollback()
        raise HTTPException(status_code=409, detail="Chỉ mời được bác sĩ đang trực hoặc đã từng khám người bệnh này")
    khach = {x.MaBacSi for x, _ in _khach(db, ma, bs.MaBacSi)}
    if b.MaBacSi not in khach:
        if len(khach) >= KHACH_TOI_DA:
            db.rollback()
            raise HTTPException(status_code=409, detail="Phòng đã đủ %d bác sĩ được mời" % KHACH_TOI_DA)
        tv = db.get(HoiChanThanhVien, (ma, b.MaBacSi))
        if tv is None:
            db.add(HoiChanThanhVien(MaYeuCau=ma, MaBacSi=b.MaBacSi, MaBacSiMoi=bs.MaBacSi))
        else:
            tv.MaBacSiMoi, tv.ThayLuc = bs.MaBacSi, None
        thong_bao_day.xep_hang(db, b.MaTaiKhoan, {"t": "SOS: bạn được mời hội chẩn", "n": "Mở để vào phòng hội chẩn.",
                                                  "u": "/bac-si/hoi-chan.html?ca=" + ma, "g": "hc-" + ma, "r": True})
    db.commit()
    return {"ok": True}


@bac_si.delete("/{ma}/members/{ma_bs}")
def moi_ra(ma: str, ma_bs: str, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    _han_che(GIOI_HAN_GUI, bs.MaBacSi)
    _phong_chu_tri(db, bs, ma)
    if ma_bs != bs.MaBacSi:
        db.query(HoiChanThanhVien).filter(HoiChanThanhVien.MaYeuCau == ma, HoiChanThanhVien.MaBacSi == ma_bs).delete()
    db.commit()
    return {"ok": True}


@bac_si.post("/{ma}/messages")
def nhan_tin(ma: str, req: NoiDungReq, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    _han_che(GIOI_HAN_GUI, bs.MaBacSi)
    chu = _chu(req.NoiDung)
    _phong(db, bs, ma, khoa=True)
    _them_tin(db, ma, "Chat", chu, ma_bs=bs.MaBacSi)
    db.commit()
    return {"ok": True}


def _bao_doi(db: Session, yc: YeuCauCapCuu, tieu_de: str) -> None:
    d = db.get(DoiCuuHo, yc.MaDoi) if yc.MaDoi else None
    if d:
        thong_bao_day.xep_hang(db, d.MaTaiKhoan, {"t": tieu_de, "n": "Mở ca đang nhận để xem.", "u": "/cuu-ho/tong-quan.html", "g": "hc-" + yc.MaYeuCau, "r": True})


@bac_si.post("/{ma}/orders")
def ra_chi_dinh(ma: str, req: NoiDungReq, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    _han_che(GIOI_HAN_GUI, bs.MaBacSi)
    chu = _chu(req.NoiDung)
    yc = _phong_chu_tri(db, bs, ma)
    moc = datetime.datetime.utcnow() + datetime.timedelta(hours=7) - datetime.timedelta(seconds=GIAY_CHONG_TRUNG)
    if db.query(HoiChanTin.MaTin).filter(HoiChanTin.MaYeuCau == ma, HoiChanTin.Loai == "ChiDinh", HoiChanTin.NoiDung == chu, HoiChanTin.NgayHuy.is_(None), HoiChanTin.NgayTao >= moc).first():
        db.rollback()
        raise HTTPException(status_code=409, detail="Chỉ định này vừa được gửi rồi, xem danh sách bên trên")
    _them_tin(db, ma, "ChiDinh", chu, ma_bs=bs.MaBacSi)
    _bao_doi(db, yc, "SOS: bác sĩ ra chỉ định mới")
    db.commit()
    return {"ok": True}


def _chi_dinh(db: Session, ma: str, ma_tin: str) -> HoiChanTin:
    t = db.get(HoiChanTin, ma_tin) if ma_tin.isalnum() and len(ma_tin) <= 10 else None
    if t is None or t.MaYeuCau != ma or t.Loai != "ChiDinh":
        db.rollback()
        raise HTTPException(status_code=404, detail="Không tìm thấy chỉ định")
    return t


@bac_si.post("/{ma}/orders/{ma_tin}/cancel")
def huy_chi_dinh(ma: str, ma_tin: str, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    _han_che(GIOI_HAN_HUY, bs.MaBacSi)
    yc = _phong_chu_tri(db, bs, ma)
    t = _chi_dinh(db, ma, ma_tin)
    if t.NgayLam is not None:
        db.rollback()
        raise HTTPException(status_code=409, detail="Đội đã làm chỉ định này, không hủy được")
    if t.NgayHuy is None:
        t.NgayHuy = bay_gio_vn()
        _bao_doi(db, yc, "SOS: bác sĩ HỦY một chỉ định")
    db.commit()
    return {"ok": True}


# ====================================================================== Đội cứu hộ đang nhận ca
@doi.get("/{ma}")
def phong_cua_doi(ma: str, d: DoiCuuHo = Depends(get_current_rescue), db: Session = Depends(get_db)):
    _han_che(GIOI_HAN_HOI, d.MaDoi)
    yc = _phong_doi(db, d, ma)
    chu_tri = bac_si_nhan(db, yc)
    return {"chuTri": chu_tri.HoTen if chu_tri else None, "tin": _ds_tin(db, ma)}


@doi.post("/{ma}/messages")
def doi_nhan_tin(ma: str, req: NoiDungReq, d: DoiCuuHo = Depends(get_current_rescue), db: Session = Depends(get_db)):
    _han_che(GIOI_HAN_GUI, d.MaDoi)
    chu = _chu(req.NoiDung)
    _phong_doi(db, d, ma, khoa=True)
    _them_tin(db, ma, "Chat", chu, ma_doi=d.MaDoi)
    db.commit()
    return {"ok": True}


@doi.post("/{ma}/vitals")
def doi_gui_so_do(ma: str, req: SoDoReq, d: DoiCuuHo = Depends(get_current_rescue), db: Session = Depends(get_db)):
    _han_che(GIOI_HAN_GUI, d.MaDoi)
    yc = _phong_doi(db, d, ma, khoa=True)
    _them_tin(db, ma, "SoDo", json.dumps(req.model_dump(exclude_none=True)), ma_doi=d.MaDoi)
    bao_bac_si(db, yc, "SOS: đội gửi số đo tại chỗ", "Mở ca đang tư vấn để xem.", chi_nguoi_nhan=True)
    db.commit()
    return {"ok": True}


@doi.post("/{ma}/orders/{ma_tin}/ack")
def doi_xac_nhan(ma: str, ma_tin: str, req: BuocReq, d: DoiCuuHo = Depends(get_current_rescue), db: Session = Depends(get_db)):
    _han_che(GIOI_HAN_XAC_NHAN, d.MaDoi)
    _phong_doi(db, d, ma, khoa=True)
    t = _chi_dinh(db, ma, ma_tin)
    if t.NgayHuy is not None and req.Buoc != "DaLam":   # đã hủy thì không nhận nữa, nhưng LUÔN ghi được là đã lỡ làm (có thể làm trước khi kịp bấm nhận)
        db.rollback()
        raise HTTPException(status_code=409, detail="Bác sĩ đã hủy chỉ định này, đừng thực hiện")
    bay_gio = bay_gio_vn()
    if t.NgayNhan is None:
        t.NgayNhan = bay_gio
    if req.Buoc == "DaLam" and t.NgayLam is None:
        t.NgayLam = bay_gio
    db.commit()
    return {"ok": True}
