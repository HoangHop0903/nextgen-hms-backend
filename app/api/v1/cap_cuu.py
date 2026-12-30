"""Yêu cầu cấp cứu SOS điều ĐỘI CỨU HỘ (MÔ PHỎNG phục vụ đồ án, không thay thế số 115). Nguồn sự thật CSDL: sql/28 và sql/35.

  benh_nhan (/patient/emergency): gửi yêu cầu kèm vị trí, xem trạng thái (giao diện hỏi lại mỗi vài giây), hủy
  doi       (/rescue)           : đội cứu hộ bật/tắt "Sẵn sàng" và gửi vị trí xe, xem lời mời, nhận / từ chối, cập nhật tiến trình
  quan_tri  (/admin/rescue)     : điều phối viên (admin) xem các ca và các đội trên bản đồ, giao ca bằng tay, thêm đội mới

Điều phối KHÔNG cần tiến trình nền (máy chủ chạy dạng hàm theo yêu cầu): mỗi lần bệnh nhân hỏi trạng thái, máy chủ khóa dòng yêu cầu rồi
MỜI CÙNG LÚC MỌI ĐỘI SẴN SÀNG (trong 10 km, chưa bận); đội nào bấm nhận trước được ca, lời mời của các đội còn lại đóng ngay.
Lời mời mở đến hết thời gian tìm (GIAY_MOI = TONG_CHO_GIAY); đội bật sẵn sàng muộn cũng được mời. Đội đã từ chối thì không mời lại.
Tổng thời gian tìm tối đa TONG_CHO_GIAY giây, hết thì KhongCoNguoi và giao diện gợi ý gọi 115. Admin có thể giao ca bằng tay bất cứ lúc nào.

Riêng tư: lời mời cho đội thấy khoảng cách, mô tả VÀ (theo quyết định của chủ hệ thống, để đội nắm tình hình trước khi nhận) hồ sơ y tế tóm tắt + sinh hiệu mô phỏng
(GET /rescue/invitations/{ma}/patient|vitals, chỉ đội đang có lời mời còn hạn; lời mời hết hạn hoặc ca kết thúc thì 404). Số điện thoại và tọa độ bệnh nhân vẫn chỉ lộ SAU KHI đội nhận (hoặc được admin giao).
Bệnh nhân chỉ thấy vị trí xe khi đội đã nhận và ca còn đang xử lý. Đội tắt sẵn sàng thì tọa độ bị xóa."""
import datetime
import logging
import math
import time
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.v1.admin_portal import _them_tai_khoan
from app.api.v1.patient_portal import get_current_patient
from app.core import sinh_hieu_hien_tai, sinh_hieu_mo_phong as mo_phong
from app.core.database import get_db
from app.core import thong_bao_day
from app.core.bac_si_cap_cuu import bac_si_nhan, bao_bac_si, dang_truc
from app.core.gioi_han import GioiHan
from app.core.ho_so import lich_su_kham
from app.core.tien_ich import bay_gio_vn, tao_ma
from app.core.xac_thuc import lay_tai_khoan_hien_tai, oauth2_scheme, tai_khoan_tu_token
from app.models.cap_cuu import DoiCuuHo, GiamSatNguyKich, HoiChanTin, LoiMoiCapCuu, YeuCauCapCuu
from app.models.models import BenhNhan, HoSoBenhAn, TaiKhoan
from app.schemas.schemas import SDT as KieuSDT

benh_nhan = APIRouter()
doi = APIRouter()
quan_tri = APIRouter()

DANG_XU_LY = ("TimBacSi", "DaNhan", "DangDen", "DaDen", "ChuyenVien")
DANG_LAM = ("DaNhan", "DangDen", "DaDen", "ChuyenVien")
TONG_CHO_GIAY = 240           # tổng thời gian tìm đội kể từ lúc bắt đầu tìm; quá thì KhongCoNguoi
GIAY_MOI = TONG_CHO_GIAY       # mời đồng loạt nên lời mời mở đến hết thời gian tìm
GIAY_VI_TRI_CU = 90           # vị trí xe cũ hơn mức này thì không được mời
GIAY_BAO_DOI_KHAC = 10 * 60     # đội sẵn sàng được báo "đã có đội khác nhận" trong ngần này thời gian kể từ lúc nhận
BAN_KINH_KM = 10.0            # chỉ mời đội sẵn sàng trong vòng bán kính này (đường chim bay)
TOC_DO_KMH, HE_SO_DUONG = 30.0, 1.4                  # ước lượng thời gian đến: đường chim bay x 1,4 ở 30 km/h
GIOI_HAN_TAO = GioiHan(toi_da=3, cua_so_giay=10 * 60)       # theo bệnh nhân
GIOI_HAN_VI_TRI = GioiHan(toi_da=40, cua_so_giay=60)        # theo đội (gửi vị trí mỗi ~10 giây)
GIOI_HAN_DOI_TRUC = GioiHan(toi_da=20, cua_so_giay=10 * 60)  # theo đội
GIOI_HAN_TAO_DOI = GioiHan(toi_da=10, cua_so_giay=10 * 60)   # theo tài khoản admin
GIOI_HAN_XEM_HO_SO = GioiHan(toi_da=30, cua_so_giay=60)       # theo đội: tải hồ sơ (mỗi lời mời/ca tải 1 lần)
GIOI_HAN_SINH_HIEU = GioiHan(toi_da=240, cua_so_giay=60)      # theo đội: sinh hiệu, giao diện hỏi 3 giây/lần cho MỖI lời mời đang mở (đủ cho khoảng 10 lời mời cùng lúc)
log = logging.getLogger(__name__)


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
    TrangThai: str = Field(pattern="^(DangDen|DaDen|ChuyenVien|HoanThanh)$")
    KetQua: Optional[str] = Field(default=None, max_length=800)

    @field_validator("KetQua")
    @classmethod
    def ket_qua(cls, v):
        v = _sach(v)
        if v and len(v) > 500:
            raise ValueError("Ghi chú tối đa 500 ký tự")
        return v


class GiaoCaReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    MaDoi: str = Field(min_length=1, max_length=10)


class TaoDoiReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    TenDangNhap: str = Field(min_length=3, max_length=50)
    MatKhau: str
    Email: Optional[str] = Field(default=None, max_length=100)
    TenDoi: str = Field(min_length=1, max_length=100)
    BienSo: str = Field(min_length=1, max_length=20)
    SDT: KieuSDT

    @field_validator("TenDoi", "BienSo")
    @classmethod
    def chu(cls, v):
        v = _sach(v)
        if not v:
            raise ValueError("Không được để trống")
        return v


# ====================================================================== Điều phối
def _khoa_yeu_cau(db: Session, ma: str) -> Optional[YeuCauCapCuu]:
    if not ma.isalnum() or len(ma) > 10:
        return None
    return db.query(YeuCauCapCuu).filter(YeuCauCapCuu.MaYeuCau == ma).with_for_update().first()


def _bo_xac_nhan_chi_dinh(db: Session, ma: str) -> None:
    """Ca đổi đội: đội mới phải tự xác nhận chỉ định chưa làm. Chỉ định đã làm thì giữ nguyên để không bị làm lần hai."""
    db.query(HoiChanTin).filter(HoiChanTin.MaYeuCau == ma, HoiChanTin.Loai == "ChiDinh", HoiChanTin.NgayLam.is_(None)).update({"NgayNhan": None}, synchronize_session=False)


def _het_han_loi_moi(db: Session, yc: YeuCauCapCuu, bay_gio) -> None:
    for lm in db.query(LoiMoiCapCuu).filter(LoiMoiCapCuu.MaYeuCau == yc.MaYeuCau, LoiMoiCapCuu.TrangThai == "ChoPhanHoi", LoiMoiCapCuu.HetHan <= bay_gio).all():
        lm.TrangThai = "HetHan"


def dieu_phoi(db: Session, yc: YeuCauCapCuu) -> None:
    """Gọi khi ĐÃ khóa dòng yêu cầu. Chỉ tác động khi yêu cầu còn ở TimBacSi (nghĩa là đang tìm đội). Người gọi tự commit.
    Mời đồng loạt mọi đội đủ điều kiện chưa được mời. Đội nào nhận trước được ca (khóa dòng ca ở bước nhận)."""
    if yc.TrangThai != "TimBacSi":
        return
    bay_gio = bay_gio_vn()
    # khóa các đội ứng viên TRƯỚC khi sửa bất kỳ lời mời nào (thứ tự: ca -> đội -> lời mời, cùng thứ tự với nhan/giao_ca) để không khóa chéo
    cu = bay_gio - datetime.timedelta(seconds=GIAY_VI_TRI_CU)
    ung_vien = (db.query(DoiCuuHo).join(TaiKhoan, TaiKhoan.MaTaiKhoan == DoiCuuHo.MaTaiKhoan)      # khóa dòng các đội ứng viên (thứ tự MaDoi, sau khóa ca) để không mời đội vừa nhận ca / vừa tắt sẵn sàng
                .filter(DoiCuuHo.DangTruc.is_(True), DoiCuuHo.TrangThai.is_(True), TaiKhoan.TrangThai.is_(True),
                        DoiCuuHo.ViDo.isnot(None), DoiCuuHo.KinhDo.isnot(None), DoiCuuHo.CapNhat >= cu)
                .order_by(DoiCuuHo.MaDoi).populate_existing().with_for_update(of=DoiCuuHo).all())
    db.flush()                                                  # phiên không tự flush: đẩy các thay đổi trước đó (từ chối, trả ca) xuống trước khi truy vấn
    _het_han_loi_moi(db, yc, bay_gio)
    db.flush()
    if (bay_gio - yc.BatDauTim).total_seconds() > TONG_CHO_GIAY:    # hết thời gian chờ: kết thúc, hủy cả lời mời còn mở
        yc.TrangThai, yc.NgayKetThuc = "KhongCoNguoi", bay_gio
        bao_bac_si(db, yc, "SOS: không tìm được đội cứu hộ", "Người bệnh được hướng dẫn gọi 115.")
        for lm in db.query(LoiMoiCapCuu).filter(LoiMoiCapCuu.MaYeuCau == yc.MaYeuCau, LoiMoiCapCuu.TrangThai == "ChoPhanHoi").all():
            lm.TrangThai = "Huy"
        return
    han_tong = yc.BatDauTim + datetime.timedelta(seconds=TONG_CHO_GIAY)
    if (han_tong - bay_gio).total_seconds() < 1:
        return
    for lm in db.query(LoiMoiCapCuu).filter(LoiMoiCapCuu.MaYeuCau == yc.MaYeuCau, LoiMoiCapCuu.MaDoi.isnot(None), LoiMoiCapCuu.TrangThai == "ChoPhanHoi").all():
        d = db.get(DoiCuuHo, lm.MaDoi)
        if d is None or not d.DangTruc:
            lm.TrangThai = "Huy"                                # đội vừa tắt sẵn sàng: đóng lời mời, bật lại thì được mời lại
    ban = {r[0] for r in db.query(YeuCauCapCuu.MaDoi).filter(YeuCauCapCuu.TrangThai.in_(DANG_LAM), YeuCauCapCuu.MaDoi.isnot(None)).all()}
    da_co = {lm.MaDoi: lm for lm in db.query(LoiMoiCapCuu).filter(LoiMoiCapCuu.MaYeuCau == yc.MaYeuCau, LoiMoiCapCuu.MaDoi.isnot(None)).all()}
    chon = []
    for d in ung_vien:
        if d.MaDoi in ban:
            continue
        lm = da_co.get(d.MaDoi)
        if lm is not None and lm.TrangThai != "Huy":            # đang mở / đã trả lời / hết hạn / từ chối thì không mời lại; "Huy" (đội đang bận ca khác lúc đó) thì mời lại được
            continue
        km = khoang_cach_km(yc.ViDo, yc.KinhDo, d.ViDo, d.KinhDo)
        if km <= BAN_KINH_KM:
            chon.append((km, d.MaDoi, lm, d.MaTaiKhoan))
    for km, ma_doi, lm, ma_tk_doi in sorted(chon, key=lambda x: (x[0], x[1])):
        if lm is None:
            db.add(LoiMoiCapCuu(MaLoiMoi=tao_ma("LM"), MaYeuCau=yc.MaYeuCau, MaDoi=ma_doi, KhoangCachKm=round(km, 2), TrangThai="ChoPhanHoi", NgayGui=bay_gio, HetHan=han_tong))
        else:
            lm.TrangThai, lm.KhoangCachKm, lm.NgayGui, lm.HetHan = "ChoPhanHoi", round(km, 2), bay_gio, han_tong
        thong_bao_day.xep_hang(db, ma_tk_doi, {"t": "SOS: có ca cứu hộ gần xe của đội", "n": "Cách xe khoảng %.1f km. Mở ngay để nhận ca, đội nhận trước được ca." % km, "u": "/cuu-ho/tong-quan.html", "g": "sos-" + yc.MaYeuCau, "r": True})


def thuc_dieu_phoi(db: Session) -> None:
    """Chạy điều phối cho mọi ca đang tìm đội, để ca không đứng yên khi máy người bệnh tắt và không ai mở trang điều phối (đội và bác sĩ trực gọi khi hỏi trạng thái).
    Ca đang được yêu cầu khác khóa thì bỏ qua. Mỗi ca commit riêng."""
    for ma in [r[0] for r in db.query(YeuCauCapCuu.MaYeuCau).filter(YeuCauCapCuu.TrangThai == "TimBacSi").order_by(YeuCauCapCuu.NgayTao).all()]:
        yc = db.query(YeuCauCapCuu).filter(YeuCauCapCuu.MaYeuCau == ma).populate_existing().with_for_update(skip_locked=True).first()
        if yc is not None:
            dieu_phoi(db, yc)
        db.commit()


# ====================================================================== Hiển thị
def _trang_thai_cho_benh_nhan(db: Session, yc: YeuCauCapCuu) -> dict:
    bay_gio = bay_gio_vn()
    kq = {"ma": yc.MaYeuCau, "trangThai": yc.TrangThai, "moTa": yc.MoTa, "viTri": {"viDo": yc.ViDo, "kinhDo": yc.KinhDo, "doChinhXac": yc.DoChinhXac},
          "ngayTao": yc.NgayTao, "giayDaCho": int((bay_gio - yc.BatDauTim).total_seconds()), "tongChoGiay": TONG_CHO_GIAY, "doi": None, "dangMoi": None,
          "bacSi": None,
          "tuDong": db.query(GiamSatNguyKich.MaBenhNhan).filter(GiamSatNguyKich.MaYeuCau == yc.MaYeuCau, GiamSatNguyKich.TuTao.is_(True)).first() is not None}   # yêu cầu do hệ thống tự phát hiện tạo (giao diện hiện nút "Tôi không sao")
    if yc.TrangThai == "TimBacSi":
        ds = db.query(LoiMoiCapCuu).filter(LoiMoiCapCuu.MaYeuCau == yc.MaYeuCau, LoiMoiCapCuu.MaDoi.isnot(None)).all()
        mo = [lm for lm in ds if lm.TrangThai == "ChoPhanHoi" and lm.HetHan > bay_gio]
        kq["dangMoi"] = {"daMoi": len(ds), "dangCho": bool(mo), "gannhatKm": round(min(lm.KhoangCachKm for lm in mo), 1) if mo else None}   # không lộ tên đội đang được hỏi
    elif yc.MaDoi and yc.TrangThai in DANG_LAM:
        d = db.query(DoiCuuHo).filter(DoiCuuHo.MaDoi == yc.MaDoi).first()
        vt = {"viDo": d.ViDo, "kinhDo": d.KinhDo, "capNhat": d.CapNhat} if d and d.ViDo is not None and d.KinhDo is not None else None
        km = khoang_cach_km(yc.ViDo, yc.KinhDo, d.ViDo, d.KinhDo) if vt else None
        kq["doi"] = {"tenDoi": d.TenDoi, "bienSo": d.BienSo, "sdt": d.SDT, "viTri": vt, "khoangCachKm": round(km, 2) if km is not None else None,
                     "etaPhut": eta_phut(km) if km is not None and yc.TrangThai in ("DaNhan", "DangDen") else None}
    bs = bac_si_nhan(db, yc) if yc.TrangThai in DANG_XU_LY else None
    if bs:
        kq["bacSi"] = {"hoTen": bs.HoTen}   # bệnh nhân chỉ thấy tên; chỉ dẫn là trao đổi giữa bác sĩ và đội
    return kq


def _nhiem_vu_cho_doi(db: Session, yc: YeuCauCapCuu) -> dict:
    bn = db.query(BenhNhan).filter(BenhNhan.MaBenhNhan == yc.MaBenhNhan).first()
    d = db.query(DoiCuuHo).filter(DoiCuuHo.MaDoi == yc.MaDoi).first()
    km = khoang_cach_km(yc.ViDo, yc.KinhDo, d.ViDo, d.KinhDo) if d and d.ViDo is not None and d.KinhDo is not None else None
    bs = bac_si_nhan(db, yc)
    return {"bacSi": {"hoTen": bs.HoTen, "sdt": bs.SDT, "chiDan": yc.ChiDan} if bs else None,
            "ma": yc.MaYeuCau, "trangThai": yc.TrangThai, "moTa": yc.MoTa, "ngayNhan": yc.NgayNhan, "khoangCachKm": round(km, 2) if km is not None else None,
            "etaPhut": eta_phut(km) if km is not None and yc.TrangThai in ("DaNhan", "DangDen") else None,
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
    bao_bac_si(db, yc, "SOS: có ca cấp cứu mới", "Mở trang Cấp cứu để xem và nhận tư vấn.")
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
    yc.TrangThai, yc.NgayKetThuc = "Huy", bay_gio_vn()   # giữ MaDoi (nếu có) để tra cứu lịch sử; bệnh nhân không còn thấy đội vì chỉ hiện khi ca đang làm
    for lm in db.query(LoiMoiCapCuu).filter(LoiMoiCapCuu.MaYeuCau == ma, LoiMoiCapCuu.TrangThai == "ChoPhanHoi").all():
        lm.TrangThai = "Huy"
    bao_bac_si(db, yc, "Ca cấp cứu đã được hủy", "Người bệnh đã hủy yêu cầu.")
    db.commit()
    return _trang_thai_cho_benh_nhan(db, yc)


# ====================================================================== Đội cứu hộ
def get_current_rescue(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)) -> DoiCuuHo:
    tk = tai_khoan_tu_token(token, db)
    if (tk.VaiTro or "").upper() != "CUUHO":
        raise HTTPException(status_code=403, detail="Chỉ tài khoản đội cứu hộ mới dùng được chức năng này")
    d = db.query(DoiCuuHo).filter(DoiCuuHo.MaTaiKhoan == tk.MaTaiKhoan).first()
    if not d:
        raise HTTPException(status_code=404, detail="Không tìm thấy hồ sơ đội cứu hộ")
    if not d.TrangThai:
        raise HTTPException(status_code=403, detail="Đội cứu hộ đã bị khóa")
    return d


def _dat_truc(db: Session, d: DoiCuuHo) -> DoiCuuHo:
    return db.query(DoiCuuHo).filter(DoiCuuHo.MaDoi == d.MaDoi).populate_existing().with_for_update().first()


@doi.get("/me")
def thong_tin_doi(d: DoiCuuHo = Depends(get_current_rescue), db: Session = Depends(get_db)):
    tk = db.get(TaiKhoan, d.MaTaiKhoan)
    return {"MaDoi": d.MaDoi, "HoTen": d.TenDoi, "TenDoi": d.TenDoi, "BienSo": d.BienSo, "SDT": d.SDT, "Email": tk.Email if tk else None, "AnhDaiDien": None}


@doi.put("/duty")
def doi_truc(req: TrucReq, d: DoiCuuHo = Depends(get_current_rescue), db: Session = Depends(get_db)):
    GIOI_HAN_DOI_TRUC.chan_neu_vuot(d.MaDoi); GIOI_HAN_DOI_TRUC.ghi(d.MaDoi)
    t = _dat_truc(db, d)
    if req.DangTruc:
        if req.ViDo is None or req.KinhDo is None:
            db.rollback()
            raise HTTPException(status_code=422, detail="Cần vị trí hiện tại của xe để bật sẵn sàng")
        t.DangTruc, t.ViDo, t.KinhDo, t.DoChinhXac, t.CapNhat = True, req.ViDo, req.KinhDo, req.DoChinhXac, bay_gio_vn()
    else:
        if db.query(YeuCauCapCuu).filter(YeuCauCapCuu.MaDoi == d.MaDoi, YeuCauCapCuu.TrangThai.in_(DANG_LAM)).first():
            db.rollback()
            raise HTTPException(status_code=409, detail="Đội đang nhận một ca cấp cứu, hãy kết thúc ca trước khi tắt sẵn sàng")
        t.DangTruc, t.ViDo, t.KinhDo, t.DoChinhXac, t.CapNhat = False, None, None, None, bay_gio_vn()   # không đụng tới lời mời ở đây (tránh khóa chéo với điều phối); điều phối tự đóng lời mời của đội không còn sẵn sàng
    db.commit()
    return {"dangTruc": t.DangTruc}


@doi.post("/location")
def gui_vi_tri(req: ViTri, d: DoiCuuHo = Depends(get_current_rescue), db: Session = Depends(get_db)):
    GIOI_HAN_VI_TRI.chan_neu_vuot(d.MaDoi); GIOI_HAN_VI_TRI.ghi(d.MaDoi)
    t = _dat_truc(db, d)
    if not t.DangTruc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Đội chưa bật sẵn sàng")
    t.ViDo, t.KinhDo, t.DoChinhXac, t.CapNhat = req.ViDo, req.KinhDo, req.DoChinhXac, bay_gio_vn()
    db.commit()
    return {"ok": True}


@doi.get("/state")
def trang_thai_doi(d: DoiCuuHo = Depends(get_current_rescue), db: Session = Depends(get_db)):
    thuc_dieu_phoi(db)
    bay_gio = bay_gio_vn()
    moi = [] if not d.DangTruc else (db.query(LoiMoiCapCuu, YeuCauCapCuu).join(YeuCauCapCuu, YeuCauCapCuu.MaYeuCau == LoiMoiCapCuu.MaYeuCau)
           .filter(LoiMoiCapCuu.MaDoi == d.MaDoi, LoiMoiCapCuu.TrangThai == "ChoPhanHoi", LoiMoiCapCuu.HetHan > bay_gio, YeuCauCapCuu.TrangThai == "TimBacSi").all())
    nv = db.query(YeuCauCapCuu).filter(YeuCauCapCuu.MaDoi == d.MaDoi, YeuCauCapCuu.TrangThai.in_(DANG_LAM)).first()
    return {"dangTruc": bool(d.DangTruc), "capNhat": d.CapNhat, "tenDoi": d.TenDoi, "bienSo": d.BienSo,
            "loiMoi": [{"ma": lm.MaLoiMoi, "khoangCachKm": round(lm.KhoangCachKm, 1), "moTa": yc.MoTa, "conLaiGiay": max(0, int((lm.HetHan - bay_gio).total_seconds())), "tongGiay": GIAY_MOI}
                       for lm, yc in sorted(moi, key=lambda x: x[0].KhoangCachKm)],
            "nhiemVu": _nhiem_vu_cho_doi(db, nv) if nv else None,
            "daCoDoi": _ca_doi_khac_nhan(db, d, bay_gio) if nv is None else []}


def _ca_doi_khac_nhan(db: Session, d: DoiCuuHo, bay_gio) -> list:
    """Ca vừa được ĐỘI KHÁC nhận, để đội đang sẵn sàng biết là không cần đi.
    Chỉ trả tên đội nhận và bước đang làm. KHÔNG trả mã ca, khoảng cách hay lọc theo vị trí: vị trí đội do đội tự khai,
    nên bất cứ con số nào phụ thuộc vào nó đều cho phép đội không nhận ca dò ra chỗ bệnh nhân."""
    if not d.DangTruc:
        return []
    rows = (db.query(YeuCauCapCuu.TrangThai, DoiCuuHo.TenDoi).join(DoiCuuHo, DoiCuuHo.MaDoi == YeuCauCapCuu.MaDoi)
            .filter(YeuCauCapCuu.TrangThai.in_(DANG_LAM), YeuCauCapCuu.MaDoi != d.MaDoi,
                    YeuCauCapCuu.NgayNhan >= bay_gio - datetime.timedelta(seconds=GIAY_BAO_DOI_KHAC)).order_by(YeuCauCapCuu.NgayNhan.desc()).all())
    return [{"tenDoi": ten, "trangThai": tt} for tt, ten in rows]


def _loi_moi_cua_toi(db: Session, d: DoiCuuHo, ma: str):
    lm = db.query(LoiMoiCapCuu).filter(LoiMoiCapCuu.MaLoiMoi == ma, LoiMoiCapCuu.MaDoi == d.MaDoi).first()
    if not lm:
        raise HTTPException(status_code=404, detail="Không tìm thấy lời mời")
    yc = _khoa_yeu_cau(db, lm.MaYeuCau)         # khóa yêu cầu trước, rồi đọc lại lời mời trong khóa
    db.refresh(lm)
    return lm, yc


def _nhan_ca(db: Session, yc: YeuCauCapCuu, ma_doi: str, lm: Optional[LoiMoiCapCuu], bay_gio) -> None:
    """Gán ca cho đội (chưa commit): đóng các lời mời khác của ca này và các lời mời khác của đội (tạm ẩn)."""
    if lm is not None:
        lm.TrangThai = "ChapNhan"
    yc.TrangThai, yc.MaDoi, yc.NgayNhan = "DaNhan", ma_doi, bay_gio
    for khac in db.query(LoiMoiCapCuu).filter(LoiMoiCapCuu.MaYeuCau == yc.MaYeuCau, LoiMoiCapCuu.TrangThai == "ChoPhanHoi").all():
        if lm is None or khac.MaLoiMoi != lm.MaLoiMoi:
            khac.TrangThai = "Huy"
    for khac in db.query(LoiMoiCapCuu).filter(LoiMoiCapCuu.MaDoi == ma_doi, LoiMoiCapCuu.TrangThai == "ChoPhanHoi").all():
        if lm is None or khac.MaLoiMoi != lm.MaLoiMoi:
            khac.TrangThai = "Huy"                  # đang bận ca này thì các lời mời khác tạm ẩn (mở lại nếu ca kia còn tìm khi đội rảnh)


def _bao_benh_nhan(db: Session, yc: YeuCauCapCuu, d: DoiCuuHo, tieu_de: str, noi_dung: str) -> None:
    """Báo bệnh nhân (gửi sau commit). Chỉ nêu tên đội và biển số; không có dữ liệu y tế."""
    tk = db.query(BenhNhan.MaTaiKhoan).filter(BenhNhan.MaBenhNhan == yc.MaBenhNhan).scalar()
    if tk:
        thong_bao_day.xep_hang(db, tk, {"t": tieu_de, "n": noi_dung, "u": "/benh-nhan/cap-cuu.html", "g": "bn-" + yc.MaYeuCau, "r": False})


@doi.post("/invitations/{ma}/accept")
def nhan(ma: str, d: DoiCuuHo = Depends(get_current_rescue), db: Session = Depends(get_db)):
    lm, yc = _loi_moi_cua_toi(db, d, ma)
    bay_gio = bay_gio_vn()
    if lm.TrangThai != "ChoPhanHoi" or lm.HetHan <= bay_gio or yc.TrangThai != "TimBacSi":
        db.rollback()
        raise HTTPException(status_code=409, detail="Lời mời đã hết hạn hoặc ca này đã có đội khác nhận")
    t = _dat_truc(db, d)
    if not t.DangTruc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Đội chưa bật sẵn sàng")
    _nhan_ca(db, yc, d.MaDoi, lm, bay_gio)
    _bao_benh_nhan(db, yc, d, "Đội cứu hộ đã nhận ca của bạn", "%s (biển số %s) đang chuẩn bị xuất phát. Mở để theo dõi." % (d.TenDoi, d.BienSo))
    bao_bac_si(db, yc, "SOS: đội cứu hộ đã nhận ca", "%s đang chuẩn bị xuất phát." % d.TenDoi, chi_nguoi_nhan=True)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Đội đang nhận một ca cấp cứu khác")
    return _nhiem_vu_cho_doi(db, yc)


@doi.post("/invitations/{ma}/decline")
def tu_choi(ma: str, d: DoiCuuHo = Depends(get_current_rescue), db: Session = Depends(get_db)):
    lm, yc = _loi_moi_cua_toi(db, d, ma)
    if lm.TrangThai == "ChoPhanHoi":
        lm.TrangThai = "TuChoi"
    db.commit()
    return {"ok": True}


def _ca_cua_toi(db: Session, d: DoiCuuHo, ma: str) -> YeuCauCapCuu:
    yc = _khoa_yeu_cau(db, ma)
    if not yc or yc.MaDoi != d.MaDoi or yc.TrangThai not in DANG_LAM:
        db.rollback()
        raise HTTPException(status_code=404, detail="Không tìm thấy ca cấp cứu đang nhận")
    return yc


# ---- Hồ sơ tóm tắt + sinh hiệu cho đội (lời mời còn hạn hoặc ca đang nhận). KHÔNG trả: CCCD, BHYT, địa chỉ, số điện thoại, tọa độ.
def _benh_nhan_cua_loi_moi(db: Session, d: DoiCuuHo, ma_loi_moi: str) -> str:
    """Đội phải đang SẴN SÀNG (khớp /state: tắt sẵn sàng thì không còn thấy lời mời) và lời mời còn hạn cho yêu cầu còn đang tìm đội."""
    bay_gio = bay_gio_vn()
    r = None if not d.DangTruc else (db.query(LoiMoiCapCuu.MaLoiMoi, YeuCauCapCuu.MaBenhNhan).join(YeuCauCapCuu, YeuCauCapCuu.MaYeuCau == LoiMoiCapCuu.MaYeuCau)
         .filter(LoiMoiCapCuu.MaLoiMoi == ma_loi_moi, LoiMoiCapCuu.MaDoi == d.MaDoi, LoiMoiCapCuu.TrangThai == "ChoPhanHoi", LoiMoiCapCuu.HetHan > bay_gio,
                 YeuCauCapCuu.TrangThai == "TimBacSi").first())
    if not r:
        raise HTTPException(status_code=404, detail="Không tìm thấy lời mời còn hiệu lực")
    return r[1]


def _benh_nhan_cua_ca(db: Session, d: DoiCuuHo, ma_yeu_cau: str) -> str:
    ma = (db.query(YeuCauCapCuu.MaBenhNhan).filter(YeuCauCapCuu.MaYeuCau == ma_yeu_cau, YeuCauCapCuu.MaDoi == d.MaDoi, YeuCauCapCuu.TrangThai.in_(DANG_LAM)).scalar())
    if not ma:
        raise HTTPException(status_code=404, detail="Không tìm thấy ca cấp cứu đang nhận")
    return ma


THANG_KET_LUAN = 12   # chỉ trả kết luận khám trong ngần này tháng gần đây (kèm ngày), không kéo chẩn đoán cũ nhiều năm


def _ho_so_tom_tat(db: Session, ma_benh_nhan: str, sau_khi_nhan: bool) -> dict:
    """Lời mời (chưa nhận): họ tên, tuổi, giới tính, dị ứng, tiền sử bệnh, kết luận khám 12 tháng gần nhất. Sau khi nhận ca thêm ghi chú hồ sơ (chữ tự do do nhân viên nhập,
    có thể chứa liên lạc/địa chỉ nên không lộ trước khi nhận)."""
    bn = db.query(BenhNhan).filter(BenhNhan.MaBenhNhan == ma_benh_nhan).first()
    if bn is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy bệnh nhân")
    hs = db.query(HoSoBenhAn).filter(HoSoBenhAn.MaBenhNhan == ma_benh_nhan).first()
    hom_nay = bay_gio_vn().date()
    tuoi = hom_nay.year - bn.NgaySinh.year - ((hom_nay.month, hom_nay.day) < (bn.NgaySinh.month, bn.NgaySinh.day)) if bn.NgaySinh else None
    moc = hom_nay - datetime.timedelta(days=30 * THANG_KET_LUAN)
    gan_nhat = ""
    for p in lich_su_kham(db, ma_benh_nhan, None, False):
        ngay = p.get("NgayKham"); ngay = ngay.date() if isinstance(ngay, datetime.datetime) else ngay
        if (p.get("KetLuan") or p.get("ChanDoan")) and ngay and ngay >= moc:
            gan_nhat = "%s (khám ngày %s)" % (p.get("KetLuan") or p.get("ChanDoan"), ngay.strftime("%d/%m/%Y")); break
    kq = {"hoTen": bn.HoTen, "tuoi": tuoi, "gioiTinh": bn.GioiTinh, "tienSuDiUng": bn.TienSuDiUng or "", "tienSuBenh": (hs.TienSuBenh if hs and hs.TienSuBenh else ""), "ketLuanGanNhat": gan_nhat}
    if sau_khi_nhan:
        kq["ghiChuHoSo"] = hs.GhiChu if hs and hs.GhiChu else ""
    return kq


def _sinh_hieu_watch(db: Session, ma_benh_nhan: str) -> dict:
    """Sinh hiệu MÔ PHỎNG dạng Apple Watch (nhịp tim, SpO2, HRV, ECG, té ngã), CÙNG NGUỒN với hồ sơ bên quản trị/bác sĩ. Chỉ đọc CSDL, không lộ mã bệnh nhân."""
    t, _, v, chung, _ = sinh_hieu_hien_tai.hien_tai(db, ma_benh_nhan)
    # không trả điểm số / danh sách bất thường / mức bất ổn của hồ sơ khám: chúng nói về huyết áp, nhiệt độ và bệnh nền mà đội chưa nhận ca không được biết
    return {"moPhong": True, "thoiDiem": bay_gio_vn().isoformat(), "mocUnix": t, "conLai": sinh_hieu_hien_tai.con_lai(), **mo_phong.kieu_watch(v),
            "mucChung": chung["muc"], "diemChung": None, "batThuong": [], "batOn": 0.6 if chung["muc"] == "Nang" else 0.0}


def _xem(d: DoiCuuHo, ma_benh_nhan: str, noi: str, ma: str, ho_so: bool, db: Session) -> dict:
    if not ho_so:
        GIOI_HAN_SINH_HIEU.chan_neu_vuot(d.MaDoi); GIOI_HAN_SINH_HIEU.ghi(d.MaDoi)
        return _sinh_hieu_watch(db, ma_benh_nhan)
    GIOI_HAN_XEM_HO_SO.chan_neu_vuot(d.MaDoi); GIOI_HAN_XEM_HO_SO.ghi(d.MaDoi)
    # nhật ký truy cập hồ sơ: log + (với lời mời) cột DaXemHoSo trong CSDL, bằng chứng bền đội nào đã xem hồ sơ bệnh nhân nào
    log.info("Đội cứu hộ %s xem hồ sơ bệnh nhân %s (%s %s)", d.MaDoi, ma_benh_nhan, noi, ma)
    if noi == "lời mời":
        db.query(LoiMoiCapCuu).filter(LoiMoiCapCuu.MaLoiMoi == ma, LoiMoiCapCuu.DaXemHoSo.is_(None)).update({"DaXemHoSo": bay_gio_vn()})
        db.commit()
    return {"benhNhan": _ho_so_tom_tat(db, ma_benh_nhan, noi == "ca"), "sinhHieu": _sinh_hieu_watch(db, ma_benh_nhan)}


@doi.get("/invitations/{ma}/patient")
def ho_so_loi_moi(ma: str, d: DoiCuuHo = Depends(get_current_rescue), db: Session = Depends(get_db)):
    return _xem(d, _benh_nhan_cua_loi_moi(db, d, ma), "lời mời", ma, True, db)


@doi.get("/invitations/{ma}/vitals")
def sinh_hieu_loi_moi(ma: str, d: DoiCuuHo = Depends(get_current_rescue), db: Session = Depends(get_db)):
    return _xem(d, _benh_nhan_cua_loi_moi(db, d, ma), "lời mời", ma, False, db)


@doi.get("/{ma}/patient")
def ho_so_ca(ma: str, d: DoiCuuHo = Depends(get_current_rescue), db: Session = Depends(get_db)):
    return _xem(d, _benh_nhan_cua_ca(db, d, ma), "ca", ma, True, db)


@doi.get("/{ma}/vitals")
def sinh_hieu_ca(ma: str, d: DoiCuuHo = Depends(get_current_rescue), db: Session = Depends(get_db)):
    return _xem(d, _benh_nhan_cua_ca(db, d, ma), "ca", ma, False, db)


_BUOC_TIEP = {"DaNhan": ("DangDen",), "DangDen": ("DaDen",), "DaDen": ("ChuyenVien", "HoanThanh"), "ChuyenVien": ("HoanThanh",)}


@doi.put("/{ma}/status")
def tien_trinh(ma: str, req: TienTrinhReq, d: DoiCuuHo = Depends(get_current_rescue), db: Session = Depends(get_db)):
    yc = _ca_cua_toi(db, d, ma)
    if req.TrangThai not in _BUOC_TIEP.get(yc.TrangThai, ()):
        db.rollback()
        raise HTTPException(status_code=409, detail="Chưa thể chuyển sang bước này, hãy làm đúng thứ tự: đang đến, đã đến, chuyển viện (nếu cần), hoàn thành")
    yc.TrangThai = req.TrangThai
    if req.TrangThai == "HoanThanh":
        yc.NgayKetThuc, yc.KetQua = bay_gio_vn(), req.KetQua
    else:
        _bao_benh_nhan(db, yc, d, {"DangDen": "Đội cứu hộ đang đến", "DaDen": "Đội cứu hộ đã đến chỗ bạn", "ChuyenVien": "Đang chuyển bạn đến bệnh viện"}[req.TrangThai], "%s (biển số %s)." % (d.TenDoi, d.BienSo))
    if req.TrangThai == "DaDen":
        bao_bac_si(db, yc, "SOS: đội cứu hộ đã đến nơi", "%s đã đến chỗ người bệnh." % d.TenDoi, chi_nguoi_nhan=True)
    db.commit()
    return _nhiem_vu_cho_doi(db, yc)


@doi.post("/{ma}/release")
def tra_ca(ma: str, d: DoiCuuHo = Depends(get_current_rescue), db: Session = Depends(get_db)):
    """Đội không đi được nữa: trả ca về hàng chờ để mời đội khác (không mời lại chính đội này)."""
    yc = _ca_cua_toi(db, d, ma)
    if yc.TrangThai not in ("DaNhan", "DangDen"):
        db.rollback()
        raise HTTPException(status_code=409, detail="Đội đã đến nơi, hãy hoàn thành ca thay vì trả ca")
    lm = db.query(LoiMoiCapCuu).filter(LoiMoiCapCuu.MaYeuCau == ma, LoiMoiCapCuu.MaDoi == d.MaDoi).first()
    if lm:
        lm.TrangThai = "TuChoi"
    yc.TrangThai, yc.MaDoi, yc.NgayNhan, yc.BatDauTim = "TimBacSi", None, None, bay_gio_vn()   # tìm lại từ đầu, không tính thời gian đã chờ trước đó
    _bo_xac_nhan_chi_dinh(db, ma)
    db.flush()
    dieu_phoi(db, yc)
    db.commit()
    return {"ok": True}


# ====================================================================== Điều phối viên (admin)
@quan_tri.get("/overview")
def tong_quan(db: Session = Depends(get_db)):
    """Các đội, các ca đang xử lý (kèm tên bệnh nhân vì admin được phép xem) và vài ca mới kết thúc. Mỗi lần hỏi chạy điều phối cho các ca đang tìm đội."""
    for ma in [r[0] for r in db.query(YeuCauCapCuu.MaYeuCau).filter(YeuCauCapCuu.TrangThai == "TimBacSi").all()]:
        yc = _khoa_yeu_cau(db, ma)
        dieu_phoi(db, yc)
        db.commit()
    bay_gio = bay_gio_vn()
    ten_doi = {x.MaDoi: x for x in db.query(DoiCuuHo).all()}
    ban = {r[0]: r[1] for r in db.query(YeuCauCapCuu.MaDoi, YeuCauCapCuu.MaYeuCau).filter(YeuCauCapCuu.TrangThai.in_(DANG_LAM), YeuCauCapCuu.MaDoi.isnot(None)).all()}
    cu = bay_gio - datetime.timedelta(seconds=GIAY_VI_TRI_CU)

    def ca(yc):
        bn = db.query(BenhNhan).filter(BenhNhan.MaBenhNhan == yc.MaBenhNhan).first()
        d = ten_doi.get(yc.MaDoi)
        return {"ma": yc.MaYeuCau, "trangThai": yc.TrangThai, "moTa": yc.MoTa, "benhNhan": {"hoTen": bn.HoTen, "sdt": bn.SDT} if bn else None,
                "viTri": {"viDo": yc.ViDo, "kinhDo": yc.KinhDo}, "ngayTao": yc.NgayTao, "ngayKetThuc": yc.NgayKetThuc, "ketQua": yc.KetQua,
                "giayDaCho": int((bay_gio - yc.BatDauTim).total_seconds()), "tongChoGiay": TONG_CHO_GIAY,
                "bacSi": {"hoTen": bs.HoTen, "sdt": bs.SDT} if (bs := bac_si_nhan(db, yc)) else None,
                "doi": {"maDoi": d.MaDoi, "tenDoi": d.TenDoi, "bienSo": d.BienSo, "sdt": d.SDT} if d else None}
    dang = db.query(YeuCauCapCuu).filter(YeuCauCapCuu.TrangThai.in_(DANG_XU_LY)).order_by(YeuCauCapCuu.NgayTao).all()
    gan = db.query(YeuCauCapCuu).filter(YeuCauCapCuu.TrangThai.notin_(DANG_XU_LY)).order_by(YeuCauCapCuu.NgayTao.desc()).limit(8).all()
    return {"doi": [{"maDoi": d.MaDoi, "tenDoi": d.TenDoi, "bienSo": d.BienSo, "sdt": d.SDT, "dangTruc": bool(d.DangTruc), "khoa": not d.TrangThai,
                     "viTri": {"viDo": d.ViDo, "kinhDo": d.KinhDo} if d.DangTruc and d.ViDo is not None else None, "viTriCu": bool(d.DangTruc and d.CapNhat < cu),
                     "dangLamCa": ban.get(d.MaDoi)} for d in sorted(ten_doi.values(), key=lambda x: x.MaDoi)],
            "bacSiTruc": len(dang_truc(db)), "dangXuLy": [ca(y) for y in dang], "gan": [ca(y) for y in gan]}


@quan_tri.post("/requests/{ma}/assign")
def giao_ca(ma: str, req: GiaoCaReq, db: Session = Depends(get_db)):
    """Điều phối viên giao ca đang tìm đội cho một đội sẵn sàng (không cần chờ lời mời)."""
    yc = _khoa_yeu_cau(db, ma)
    if not yc:
        db.rollback()
        raise HTTPException(status_code=404, detail="Không tìm thấy yêu cầu cấp cứu")
    bay_gio = bay_gio_vn()
    d = db.query(DoiCuuHo).filter(DoiCuuHo.MaDoi == req.MaDoi).populate_existing().with_for_update().first()
    tk = db.get(TaiKhoan, d.MaTaiKhoan) if d else None
    if not d or not d.TrangThai or not tk or not tk.TrangThai:
        db.rollback()
        raise HTTPException(status_code=404, detail="Không tìm thấy đội cứu hộ đang hoạt động")
    if yc.TrangThai != "TimBacSi":
        db.rollback()
        raise HTTPException(status_code=409, detail="Ca này không còn ở trạng thái tìm đội")
    if not d.DangTruc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Đội này chưa bật sẵn sàng")
    lm = db.query(LoiMoiCapCuu).filter(LoiMoiCapCuu.MaYeuCau == ma, LoiMoiCapCuu.MaDoi == d.MaDoi).first()
    if lm is None:
        km = khoang_cach_km(yc.ViDo, yc.KinhDo, d.ViDo, d.KinhDo) if d.ViDo is not None and d.KinhDo is not None else 0.0
        lm = LoiMoiCapCuu(MaLoiMoi=tao_ma("LM"), MaYeuCau=ma, MaDoi=d.MaDoi, KhoangCachKm=round(km, 2), TrangThai="ChoPhanHoi", NgayGui=bay_gio, HetHan=bay_gio)
        db.add(lm)
        db.flush()
    _nhan_ca(db, yc, d.MaDoi, lm, bay_gio)
    _bao_benh_nhan(db, yc, d, "Đội cứu hộ đã nhận ca của bạn", "%s (biển số %s) đang chuẩn bị xuất phát. Mở để theo dõi." % (d.TenDoi, d.BienSo))
    bao_bac_si(db, yc, "SOS: đội cứu hộ đã nhận ca", "%s đang chuẩn bị xuất phát." % d.TenDoi, chi_nguoi_nhan=True)
    thong_bao_day.xep_hang(db, d.MaTaiKhoan, {"t": "SOS: điều phối giao ca cho đội", "n": "Mở ngay để xem ca và xuất phát.", "u": "/cuu-ho/tong-quan.html", "g": "sos-" + yc.MaYeuCau, "r": True})
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Đội này đang nhận một ca cấp cứu khác")
    return {"ok": True}


@quan_tri.post("/requests/{ma}/reclaim")
def thu_hoi_ca(ma: str, db: Session = Depends(get_db)):
    """Điều phối viên thu hồi ca đang giao cho một đội (đội mất liên lạc, tài khoản bị khóa...): ca về hàng chờ để mời đội khác, đội cũ không bị mời lại."""
    yc = _khoa_yeu_cau(db, ma)
    if not yc or yc.TrangThai not in ("DaNhan", "DangDen") or not yc.MaDoi:
        db.rollback()
        raise HTTPException(status_code=409, detail="Chỉ thu hồi được ca mà đội mới nhận hoặc đang trên đường đến")
    lm = db.query(LoiMoiCapCuu).filter(LoiMoiCapCuu.MaYeuCau == ma, LoiMoiCapCuu.MaDoi == yc.MaDoi).first()
    if lm:
        lm.TrangThai = "TuChoi"
    yc.TrangThai, yc.MaDoi, yc.NgayNhan, yc.BatDauTim = "TimBacSi", None, None, bay_gio_vn()
    _bo_xac_nhan_chi_dinh(db, ma)
    db.flush()
    dieu_phoi(db, yc)
    db.commit()
    return {"ok": True}


@quan_tri.post("/teams")
def tao_doi(req: TaoDoiReq, tk_admin: TaiKhoan = Depends(lay_tai_khoan_hien_tai), db: Session = Depends(get_db)):
    """Tạo đội cứu hộ mới kèm MỘT tài khoản dùng chung (vai trò CUUHO)."""
    GIOI_HAN_TAO_DOI.chan_neu_vuot(tk_admin.MaTaiKhoan); GIOI_HAN_TAO_DOI.ghi(tk_admin.MaTaiKhoan)
    ma_tk = _them_tai_khoan(db, req.TenDangNhap, req.MatKhau, req.Email, "CUUHO")
    ma = tao_ma("DC")
    db.add(DoiCuuHo(MaDoi=ma, MaTaiKhoan=ma_tk, TenDoi=req.TenDoi, BienSo=req.BienSo, SDT=req.SDT))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Biển số xe đã có đội khác sử dụng")
    return {"MaDoi": ma, "MaTaiKhoan": ma_tk}
