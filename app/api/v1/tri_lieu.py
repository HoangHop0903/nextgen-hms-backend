"""Phục hồi chức năng tại nhà (ERD v3: 8 bảng, RB-48..RB-57). Bốn nhóm đường dẫn:
- chung      (/therapy)          : danh mục bài tập đang hoạt động, cho mọi tài khoản đã đăng nhập.
- benh_nhan  (/patient/therapy)  : đồng ý ghi nhận dữ liệu, liệu trình của mình, bắt đầu/kết thúc buổi tập, lịch sử tập.
- bac_si     (/doctor/therapy)   : lập và theo dõi liệu trình cho bệnh nhân CÓ lượt đã duyệt với mình.
- quan_tri   (/admin/therapy)    : quản lý danh mục bài tập (pha và góc là dữ liệu, không phải mã).

RB-57 (tầng API): bệnh nhân chỉ thấy liệu trình/buổi tập của mình; bác sĩ chỉ thấy liệu trình do chính mình lập; không thuộc về mình trả 404.
Chỉ lưu SỐ LIỆU (số lần, góc, mức đau). KHÔNG nhận hay lưu hình ảnh/video. Góc mục tiêu là giá trị tham khảo, cần chuyên môn xác nhận.
Dữ liệu bài tập trả về theo đúng dạng của nguyên mẫu camera (GiaoDien/du-lieu/bai-tap-mau.js) để trang tập dùng trực tiếp."""
import datetime
from typing import Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import and_, exists, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.v1.doctor_portal import _co_quyen_benh_nhan, get_current_doctor
from app.api.v1.patient_portal import get_current_patient
from app.api.v1.staff_portal import _phan_trang
from app.core.database import get_db
from app.core.nguoi_tap import danh_gia as danh_gia_nguoi_tap, cap_nhat_mau as cap_nhat_mau_co_the
from app.core.passkey import kiem_tra_xac_thuc
from app.core.tien_ich import bay_gio_vn, tao_ma
from app.core.xac_thuc import lay_tai_khoan_hien_tai
from app.models.models import BacSi, BenhNhan, BenhNhanNguoiNha, NguoiNha, TaiKhoan
from app.models.tri_lieu import (BaiTap, BuoiTap, ChiTietLieuTrinh, DongYGhiNhan, GocMucTieu, KetQuaBaiTap, LieuTrinhPhucHoi, MauCoThe, PhaBaiTap)

chung = APIRouter()
benh_nhan = APIRouter()
bac_si = APIRouter()
quan_tri = APIRouter()

PHIEN_BAN_VAN_BAN = "1.0"          # phiên bản nội dung đồng ý hiển thị ở giao diện; đổi nội dung thì tăng số này
LOAI_DONG_Y = "GhiNhanDuLieuTapLuyen"
KHOP_CHI_THE = ("KHUYU", "VAI", "GOI", "HONG")
KHOP_GOC = KHOP_CHI_THE + ("THAN",)
BEN = ("Trai", "Phai")
TOI_DA_NGAY_LIEU_TRINH = 180
TOI_DA_GIO_BUOI_MO = 12             # buổi chưa kết thúc quá số giờ này không còn chặn buổi mới


# ------------------------------------------------------------------ Dạng dữ liệu bài tập (khớp nguyên mẫu camera)
def _nap_bai_tap(db: Session, ds_ma) -> dict:
    """Mã -> bài tập (kèm pha và góc), ba truy vấn cho cả danh sách."""
    ds_ma = set(ds_ma)
    if not ds_ma:
        return {}
    bai = {b.MaBaiTap: b for b in db.query(BaiTap).filter(BaiTap.MaBaiTap.in_(ds_ma))}
    pha_theo = {}
    for p in db.query(PhaBaiTap).filter(PhaBaiTap.MaBaiTap.in_(ds_ma)).order_by(PhaBaiTap.MaBaiTap, PhaBaiTap.ThuTuPha):
        pha_theo.setdefault(p.MaBaiTap, []).append(p)
    goc_theo = {}
    for g in db.query(GocMucTieu).filter(GocMucTieu.MaBaiTap.in_(ds_ma)).order_by(GocMucTieu.MaBaiTap, GocMucTieu.ThuTuPha, GocMucTieu.Khop):
        goc_theo.setdefault((g.MaBaiTap, g.ThuTuPha), []).append(g)
    ket_qua = {}
    for ma, b in bai.items():
        ket_qua[ma] = {
            "ma": b.MaBaiTap, "ten": b.TenBaiTap, "moTa": b.MoTa, "videoHuongDan": b.VideoHuongDan, "nhomCo": b.NhomCo, "mucDo": b.MucDo,
            "gocNhin": b.GocNhin, "khopChinh": b.KhopChinh, "chongChiDinh": b.ChongChiDinh, "trangThai": b.TrangThai,
            "pha": [{"thuTu": p.ThuTuPha, "ten": p.TenPha, "giuGiay": p.ThoiGianGiuGiay,
                     "goc": [{"khop": g.Khop, "goc": float(g.GocMucTieu), "dungSai": float(g.DungSai), "loiNhac": g.LoiNhac}
                             for g in goc_theo.get((ma, p.ThuTuPha), [])]} for p in pha_theo.get(ma, [])]}
    return ket_qua


@chung.get("/exercises")
def ds_bai_tap(db: Session = Depends(get_db), tk: TaiKhoan = Depends(lay_tai_khoan_hien_tai)):
    """Danh mục bài tập đang hoạt động (kèm pha và góc mục tiêu). Quản trị muốn xem cả bài đã tắt dùng /admin/therapy/exercises."""
    ma = [m for (m,) in db.query(BaiTap.MaBaiTap).filter(BaiTap.TrangThai.is_(True)).order_by(BaiTap.MaBaiTap)]
    bai = _nap_bai_tap(db, ma)
    return [bai[m] for m in ma if m in bai]


# ------------------------------------------------------------------ Dạng dữ liệu liệu trình
def _ct_dict(c: ChiTietLieuTrinh, bai: dict) -> dict:
    return {"MaBaiTap": c.MaBaiTap, "Ben": c.Ben, "SoHiep": c.SoHiep, "SoLanMoiHiep": c.SoLanMoiHiep, "TanSuatTuan": c.TanSuatTuan,
            "GhiChu": c.GhiChu, "BaiTap": bai.get(c.MaBaiTap)}


def _chi_tiet_theo_lieu_trinh(db: Session, ds_ma_lt) -> dict:
    ds_ma_lt = set(ds_ma_lt)
    if not ds_ma_lt:
        return {}
    ct = db.query(ChiTietLieuTrinh).filter(ChiTietLieuTrinh.MaLieuTrinh.in_(ds_ma_lt)).order_by(
        ChiTietLieuTrinh.MaLieuTrinh, ChiTietLieuTrinh.MaBaiTap, ChiTietLieuTrinh.Ben).all()
    bai = _nap_bai_tap(db, {c.MaBaiTap for c in ct})
    theo = {}
    for c in ct:
        theo.setdefault(c.MaLieuTrinh, []).append(_ct_dict(c, bai))
    return theo


def _thong_ke_buoi(db: Session, ds_ma_lt) -> dict:
    """Mã liệu trình -> {SoBuoi, SoBuoiHoanTat, BuoiGanNhat}."""
    ds_ma_lt = set(ds_ma_lt)
    if not ds_ma_lt:
        return {}
    tinh = and_(BuoiTap.NguoiTap == "BanThan", BuoiTap.VoHieu.is_(False))     # buổi do người khác tập hoặc bị bác sĩ vô hiệu không tính vào tiến độ
    return {ma: {"SoBuoi": n, "SoBuoiHoanTat": xong, "BuoiGanNhat": gan, "SoBuoiNguoiKhac": khac, "SoBuoiCanhBao": canh}
            for ma, n, xong, gan, khac, canh in db.query(BuoiTap.MaLieuTrinh, func.count(BuoiTap.MaBuoiTap),
                                                         func.count(BuoiTap.ThoiGianKetThuc).filter(tinh), func.max(BuoiTap.ThoiGianBatDau),
                                                         func.count(BuoiTap.MaBuoiTap).filter(BuoiTap.NguoiTap != "BanThan"),
                                                         func.count(BuoiTap.MaBuoiTap).filter(and_(BuoiTap.CanhBaoNguoiTap.is_(True), BuoiTap.VoHieu.is_(False)))
                                                         ).filter(BuoiTap.MaLieuTrinh.in_(ds_ma_lt)).group_by(BuoiTap.MaLieuTrinh)}


def _lieu_trinh_dict(lt: LieuTrinhPhucHoi, chi_tiet: list, thong_ke: dict, ten_bn: Optional[str] = None, ten_bs: Optional[str] = None) -> dict:
    d = {"MaLieuTrinh": lt.MaLieuTrinh, "MaBenhNhan": lt.MaBenhNhan, "MaBacSi": lt.MaBacSi, "MucTieu": lt.MucTieu, "NgayBatDau": lt.NgayBatDau,
         "NgayKetThuc": lt.NgayKetThuc, "TrangThai": lt.TrangThai, "NgayTao": lt.NgayTao, "ChiTiet": chi_tiet,
         "ThongKe": thong_ke.get(lt.MaLieuTrinh, {"SoBuoi": 0, "SoBuoiHoanTat": 0, "BuoiGanNhat": None, "SoBuoiNguoiKhac": 0, "SoBuoiCanhBao": 0})}
    if ten_bn is not None:
        d["TenBenhNhan"] = ten_bn
    if ten_bs is not None:
        d["TenBacSi"] = ten_bs
    return d


def _kq_dict(k: KetQuaBaiTap, ten: Optional[str]) -> dict:
    return {"MaBaiTap": k.MaBaiTap, "TenBaiTap": ten, "Ben": k.Ben, "SoLanDat": k.SoLanDat, "SoLanSai": k.SoLanSai,
            "GocLonNhat": float(k.GocLonNhat) if k.GocLonNhat is not None else None, "GocNhoNhat": float(k.GocNhoNhat) if k.GocNhoNhat is not None else None}


def _buoi_dict(b: BuoiTap, ket_qua: list, ten_nguoi_nha: Optional[dict] = None) -> dict:
    ten = b.TenNguoiKhac if b.NguoiTap == "Khac" else ((ten_nguoi_nha or {}).get(b.MaNguoiNha) if b.NguoiTap == "NguoiNha" else None)
    return {"MaBuoiTap": b.MaBuoiTap, "MaLieuTrinh": b.MaLieuTrinh, "ThoiGianBatDau": b.ThoiGianBatDau, "ThoiGianKetThuc": b.ThoiGianKetThuc,
            "DiemDauTruoc": b.DiemDauTruoc, "DiemDauSau": b.DiemDauSau, "DungSom": b.DungSom, "LyDoDung": b.LyDoDung, "GhiChu": b.GhiChu, "KetQua": ket_qua,
            "NguoiTap": b.NguoiTap, "DaXacThuc": bool(b.DaXacThuc), "TenNguoiTap": ten, "CanhBaoNguoiTap": bool(b.CanhBaoNguoiTap), "DoLechCoThe": float(b.DoLechCoThe) if b.DoLechCoThe is not None else None,
            "VoHieu": bool(b.VoHieu), "LyDoXuLy": b.LyDoXuLy, "NgayXuLy": b.NgayXuLy}


def _ten_nguoi_nha(db: Session, ds_buoi) -> dict:
    ma = {b.MaNguoiNha for b in ds_buoi if b.MaNguoiNha}
    return dict(db.query(NguoiNha.MaNguoiNha, NguoiNha.HoTen).filter(NguoiNha.MaNguoiNha.in_(ma)).all()) if ma else {}


def _ket_qua_theo_buoi(db: Session, ds_ma_buoi) -> dict:
    ds_ma_buoi = set(ds_ma_buoi)
    if not ds_ma_buoi:
        return {}
    ten = dict(db.query(BaiTap.MaBaiTap, BaiTap.TenBaiTap))
    theo = {}
    for k in db.query(KetQuaBaiTap).filter(KetQuaBaiTap.MaBuoiTap.in_(ds_ma_buoi)).order_by(KetQuaBaiTap.MaBuoiTap, KetQuaBaiTap.MaBaiTap, KetQuaBaiTap.Ben):
        theo.setdefault(k.MaBuoiTap, []).append(_kq_dict(k, ten.get(k.MaBaiTap)))
    return theo


# ================================================================== BỆNH NHÂN
def _dong_y_hieu_luc(db: Session, ma_bn: str) -> Optional[DongYGhiNhan]:
    return db.query(DongYGhiNhan).filter(DongYGhiNhan.MaBenhNhan == ma_bn, DongYGhiNhan.LoaiDongY == LOAI_DONG_Y, DongYGhiNhan.NgayThuHoi.is_(None)).first()


def _dong_y_dict(dy: Optional[DongYGhiNhan]) -> dict:
    return {"DaDongY": dy is not None, "MaDongY": dy.MaDongY if dy else None, "NgayDongY": dy.NgayDongY if dy else None,
            "PhienBanVanBan": dy.PhienBanVanBan if dy else None, "PhienBanHienTai": PHIEN_BAN_VAN_BAN}


@benh_nhan.get("/consent")
def xem_dong_y(bn: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    return _dong_y_dict(_dong_y_hieu_luc(db, bn.MaBenhNhan))


@benh_nhan.post("/consent")
def dong_y_ghi_nhan(bn: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    """Đồng ý ghi nhận SỐ LIỆU buổi tập (không ghi hình). Gọi lại khi đã đồng ý thì trả về đồng ý hiện có."""
    dy = _dong_y_hieu_luc(db, bn.MaBenhNhan)
    if dy is None:
        dy = DongYGhiNhan(MaDongY=tao_ma("DY"), MaBenhNhan=bn.MaBenhNhan, LoaiDongY=LOAI_DONG_Y, PhienBanVanBan=PHIEN_BAN_VAN_BAN, NgayDongY=bay_gio_vn())
        db.add(dy)
        try:
            db.commit()
        except IntegrityError:  # hai yêu cầu đồng ý cùng lúc: chỉ mục duy nhất giữ một dòng hiệu lực, trả về dòng đó
            db.rollback()
            dy = _dong_y_hieu_luc(db, bn.MaBenhNhan)
            if dy is None:
                raise
    return _dong_y_dict(dy)


@benh_nhan.delete("/consent")
def thu_hoi_dong_y(bn: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    """Thu hồi đồng ý: từ nay không ghi thêm kết quả. Số liệu đã ghi trước đó được giữ (hệ thống không xóa đồng ý, chỉ đánh dấu thu hồi)."""
    dy = db.query(DongYGhiNhan).filter(DongYGhiNhan.MaBenhNhan == bn.MaBenhNhan, DongYGhiNhan.LoaiDongY == LOAI_DONG_Y,
                                       DongYGhiNhan.NgayThuHoi.is_(None)).with_for_update().first()
    if dy is None:
        raise HTTPException(status_code=409, detail="Bạn chưa đồng ý hoặc đã thu hồi trước đó")
    dy.NgayThuHoi = max(bay_gio_vn(), dy.NgayDongY)
    db.commit()
    return _dong_y_dict(None)


@benh_nhan.get("/plans")
def lieu_trinh_cua_toi(bn: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    """Liệu trình của tôi (không hiện bản nháp bác sĩ chưa kích hoạt hoặc đã hủy khi chưa phát hành), mới nhất trước, kèm bài tập, pha, góc và thống kê buổi tập."""
    chua_chay = and_(LieuTrinhPhucHoi.TrangThai == "Huy", ~exists().where(BuoiTap.MaLieuTrinh == LieuTrinhPhucHoi.MaLieuTrinh))  # bản bị hủy mà chưa có buổi tập nào: ẩn khỏi bệnh nhân
    ds = (db.query(LieuTrinhPhucHoi).filter(LieuTrinhPhucHoi.MaBenhNhan == bn.MaBenhNhan, LieuTrinhPhucHoi.TrangThai != "Nhap", ~chua_chay)
          .order_by(LieuTrinhPhucHoi.NgayBatDau.desc(), LieuTrinhPhucHoi.MaLieuTrinh).all())
    ma = [lt.MaLieuTrinh for lt in ds]
    ct, tk = _chi_tiet_theo_lieu_trinh(db, ma), _thong_ke_buoi(db, ma)
    ten_bs = dict(db.query(BacSi.MaBacSi, BacSi.HoTen).filter(BacSi.MaBacSi.in_({lt.MaBacSi for lt in ds}))) if ds else {}
    return [_lieu_trinh_dict(lt, ct.get(lt.MaLieuTrinh, []), tk, ten_bs=ten_bs.get(lt.MaBacSi)) for lt in ds]


class BatDauBuoiReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    MaLieuTrinh: str = Field(min_length=1, max_length=10)
    DiemDauTruoc: Optional[int] = Field(default=None, ge=0, le=10)
    NguoiTap: Literal["BanThan", "NguoiNha", "Khac"] = "BanThan"        # ai đang tập: khai báo mỗi buổi
    MaNguoiNha: Optional[str] = Field(default=None, max_length=10)
    TenNguoiKhac: Optional[str] = Field(default=None, max_length=100)
    XacThucToken: Optional[str] = Field(default=None, max_length=2000)   # mã sau khi xác thực bằng Face ID/vân tay (tùy chọn)

    @model_validator(mode="after")
    def khop_nguoi_tap(self):
        self.TenNguoiKhac = " ".join((self.TenNguoiKhac or "").split()) or None
        if self.NguoiTap == "NguoiNha" and not self.MaNguoiNha:
            raise ValueError("Chọn người nhà đang tập")
        if self.NguoiTap == "Khac" and (not self.TenNguoiKhac or len(self.TenNguoiKhac) < 2):
            raise ValueError("Nhập tên người đang tập")
        if self.NguoiTap != "NguoiNha":
            self.MaNguoiNha = None
        if self.NguoiTap != "Khac":
            self.TenNguoiKhac = None
        return self


@benh_nhan.post("/sessions")
def bat_dau_buoi_tap(req: BatDauBuoiReq, bn: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    """Bắt đầu buổi tập thuộc liệu trình của mình. Điều kiện: liệu trình đang thực hiện, hôm nay nằm trong thời gian liệu trình,
    bệnh nhân còn đồng ý ghi nhận, không có buổi khác đang mở."""
    lt = (db.query(LieuTrinhPhucHoi).filter(LieuTrinhPhucHoi.MaLieuTrinh == req.MaLieuTrinh, LieuTrinhPhucHoi.MaBenhNhan == bn.MaBenhNhan)
          .with_for_update().first())  # khóa dòng: hai lần bấm cùng lúc chạy tuần tự, buổi thứ hai thấy buổi thứ nhất đang mở
    if lt is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy liệu trình")
    bay_gio = bay_gio_vn()
    if lt.TrangThai != "DangThucHien":
        raise HTTPException(status_code=409, detail="Liệu trình chưa bắt đầu hoặc đã kết thúc")
    if not (lt.NgayBatDau <= bay_gio.date() <= lt.NgayKetThuc):
        raise HTTPException(status_code=409, detail="Hôm nay nằm ngoài thời gian của liệu trình")
    if _dong_y_hieu_luc(db, bn.MaBenhNhan) is None:
        raise HTTPException(status_code=403, detail="Bạn cần đồng ý ghi nhận số liệu tập luyện trước khi bắt đầu")
    dang_mo = (db.query(BuoiTap).filter(BuoiTap.MaLieuTrinh == lt.MaLieuTrinh, BuoiTap.ThoiGianKetThuc.is_(None),
                                        BuoiTap.ThoiGianBatDau > bay_gio - datetime.timedelta(hours=TOI_DA_GIO_BUOI_MO)).first())
    if dang_mo is not None:
        raise HTTPException(status_code=409, detail="Còn một buổi tập chưa kết thúc (mã %s). Hãy kết thúc buổi đó trước." % dang_mo.MaBuoiTap)
    if req.NguoiTap == "NguoiNha" and db.query(BenhNhanNguoiNha).filter(BenhNhanNguoiNha.MaBenhNhan == bn.MaBenhNhan, BenhNhanNguoiNha.MaNguoiNha == req.MaNguoiNha).first() is None:
        raise HTTPException(status_code=422, detail="Người nhà này không có trong danh sách người nhà của bạn")
    da_xac_thuc = False
    if req.XacThucToken:
        if not kiem_tra_xac_thuc(req.XacThucToken, bn.MaTaiKhoan):
            raise HTTPException(status_code=400, detail="Xác thực bằng Face ID/vân tay đã hết hạn, vui lòng xác thực lại")   # không dùng 401: giao diện sẽ hiểu là hết phiên và đăng xuất
        da_xac_thuc = True
    buoi = BuoiTap(MaBuoiTap=tao_ma("BU"), MaLieuTrinh=lt.MaLieuTrinh, ThoiGianBatDau=bay_gio, DiemDauTruoc=req.DiemDauTruoc, DungSom=False,
                   NguoiTap=req.NguoiTap, MaNguoiNha=req.MaNguoiNha, TenNguoiKhac=req.TenNguoiKhac, DaXacThuc=da_xac_thuc)
    db.add(buoi)
    db.commit()
    return {"message": "Đã bắt đầu buổi tập", "MaBuoiTap": buoi.MaBuoiTap, "ThoiGianBatDau": buoi.ThoiGianBatDau}


class KetQuaReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    MaBaiTap: str = Field(min_length=1, max_length=10)
    Ben: str = Field(pattern="^(Trai|Phai)$")
    SoLanDat: int = Field(ge=0, le=500)
    SoLanSai: int = Field(ge=0, le=500)
    GocLonNhat: Optional[float] = Field(default=None, ge=0, le=180)
    GocNhoNhat: Optional[float] = Field(default=None, ge=0, le=180)

    @model_validator(mode="after")
    def _goc_hop_le(self):
        if self.GocLonNhat is not None and self.GocNhoNhat is not None and self.GocNhoNhat > self.GocLonNhat:
            raise ValueError("GocNhoNhat không được lớn hơn GocLonNhat")
        return self


class KetThucBuoiReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    DiemDauSau: Optional[int] = Field(default=None, ge=0, le=10)
    DungSom: bool = False
    LyDoDung: Optional[str] = Field(default=None, max_length=200)
    GhiChu: Optional[str] = Field(default=None, max_length=500)
    KetQua: List[KetQuaReq] = Field(default_factory=list, max_length=20)
    ChiSoCoThe: Optional[Dict[str, float]] = Field(default=None, max_length=12)     # tỷ lệ cơ thể đo trong buổi (số, không có ảnh); n = số khung hình


@benh_nhan.put("/sessions/{ma_buoi}/finish")
def ket_thuc_buoi_tap(ma_buoi: str, req: KetThucBuoiReq, bn: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    """Kết thúc buổi tập và lưu kết quả (số lần đạt/chưa đạt, góc lớn/nhỏ nhất) cho các bài thuộc liệu trình. Chỉ lưu được một lần.
    Dừng sớm vì đau (DungSom) bắt buộc có lý do."""
    buoi = (db.query(BuoiTap).join(LieuTrinhPhucHoi, LieuTrinhPhucHoi.MaLieuTrinh == BuoiTap.MaLieuTrinh)
            .filter(BuoiTap.MaBuoiTap == ma_buoi, LieuTrinhPhucHoi.MaBenhNhan == bn.MaBenhNhan).with_for_update(of=BuoiTap).first())
    if buoi is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy buổi tập")
    if buoi.ThoiGianKetThuc is not None:
        raise HTTPException(status_code=409, detail="Buổi tập đã kết thúc trước đó")
    ly_do = (req.LyDoDung or "").strip() or None
    if req.DungSom and not ly_do:
        raise HTTPException(status_code=422, detail="Dừng sớm cần ghi lý do (ví dụ: đau, chóng mặt)")
    khoa = set()
    for k in req.KetQua:
        if (k.MaBaiTap, k.Ben) in khoa:
            raise HTTPException(status_code=422, detail="Bài tập %s (bên %s) bị gửi hai lần" % (k.MaBaiTap, k.Ben))
        khoa.add((k.MaBaiTap, k.Ben))
    trong_lieu_trinh = {(c.MaBaiTap, c.Ben) for c in db.query(ChiTietLieuTrinh).filter(ChiTietLieuTrinh.MaLieuTrinh == buoi.MaLieuTrinh)}
    ngoai = sorted(k for k in khoa if k not in trong_lieu_trinh)
    if ngoai:
        raise HTTPException(status_code=422, detail="Bài tập %s (bên %s) không thuộc liệu trình này" % ngoai[0])
    if req.KetQua:
        lt = db.get(LieuTrinhPhucHoi, buoi.MaLieuTrinh)
        if lt.TrangThai != "DangThucHien" or bay_gio_vn() - buoi.ThoiGianBatDau > datetime.timedelta(hours=TOI_DA_GIO_BUOI_MO):
            raise HTTPException(status_code=409, detail="Buổi tập đã quá hạn hoặc liệu trình đã kết thúc, không lưu được kết quả. Hãy kết thúc buổi mà không kèm kết quả.")
        dy = _dong_y_hieu_luc(db, bn.MaBenhNhan)
        if dy is None:
            raise HTTPException(status_code=409, detail="Bạn đã thu hồi đồng ý ghi nhận, không lưu được kết quả")
        if dy.NgayDongY > buoi.ThoiGianBatDau:  # đã thu hồi rồi đồng ý lại giữa buổi: số liệu lúc không có đồng ý không được lưu
            raise HTTPException(status_code=409, detail="Đồng ý ghi nhận đã bị thu hồi trong buổi tập này, không lưu được kết quả")
    for k in req.KetQua:
        db.add(KetQuaBaiTap(MaBuoiTap=buoi.MaBuoiTap, MaBaiTap=k.MaBaiTap, Ben=k.Ben, SoLanDat=k.SoLanDat, SoLanSai=k.SoLanSai,
                            GocLonNhat=k.GocLonNhat, GocNhoNhat=k.GocNhoNhat))
    buoi.ThoiGianKetThuc = max(bay_gio_vn(), buoi.ThoiGianBatDau)
    buoi.DiemDauSau, buoi.DungSom, buoi.LyDoDung = req.DiemDauSau, req.DungSom, ly_do
    buoi.GhiChu = (req.GhiChu or "").strip() or None
    canh_bao = False
    if req.ChiSoCoThe and req.KetQua:
        goc_nhin = {g for (g,) in db.query(BaiTap.GocNhin).filter(BaiTap.MaBaiTap.in_({k[0] for k in khoa}))}
        view = "Nghieng" if goc_nhin == {"Nghieng"} else "Truoc"
        mau = db.query(MauCoThe).filter(MauCoThe.MaBenhNhan == bn.MaBenhNhan).with_for_update().first()
        if buoi.NguoiTap == "BanThan":
            dg = danh_gia_nguoi_tap(req.ChiSoCoThe, getattr(mau, view) if mau else None)
            if dg["chi_so"] is not None:
                buoi.ChiSoCoThe, buoi.DoLechCoThe, buoi.CanhBaoNguoiTap = dg["chi_so"], dg["do_lech"], dg["canh_bao"]
                canh_bao = dg["canh_bao"]
                if dg["cap_nhat_mau"] and not buoi.VoHieu:     # chỉ buổi tự tập, không bị cảnh báo mới được dùng để học mẫu chuẩn
                    if mau is None:
                        mau = MauCoThe(MaBenhNhan=bn.MaBenhNhan)
                        db.add(mau)
                    setattr(mau, view, cap_nhat_mau_co_the(getattr(mau, view), dg["chi_so"]))
                    mau.NgayCapNhat = bay_gio_vn()
    db.commit()
    return {"message": "Đã lưu kết quả buổi tập", "MaBuoiTap": buoi.MaBuoiTap, "ThoiGianKetThuc": buoi.ThoiGianKetThuc, "CanhBaoNguoiTap": canh_bao}


@benh_nhan.get("/sessions")
def lich_su_buoi_tap(response: Response, maLieuTrinh: Optional[str] = Query(default=None, max_length=10), trang: int = Query(default=1, ge=1),
                     soDong: int = Query(default=20, ge=1, le=100), bn: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    """Lịch sử buổi tập của tôi, mới nhất trước, kèm kết quả từng bài. Tổng số dòng ở tiêu đề X-Tong-So."""
    query = db.query(BuoiTap).join(LieuTrinhPhucHoi, LieuTrinhPhucHoi.MaLieuTrinh == BuoiTap.MaLieuTrinh).filter(LieuTrinhPhucHoi.MaBenhNhan == bn.MaBenhNhan)
    if maLieuTrinh:
        query = query.filter(BuoiTap.MaLieuTrinh == maLieuTrinh)
    ds = _phan_trang(query.order_by(BuoiTap.ThoiGianBatDau.desc(), BuoiTap.MaBuoiTap), trang, soDong, response).all()
    kq = _ket_qua_theo_buoi(db, [b.MaBuoiTap for b in ds])
    nn = _ten_nguoi_nha(db, ds)
    return [_buoi_dict(b, kq.get(b.MaBuoiTap, []), nn) for b in ds]


# ================================================================== BÁC SĨ
class ChiTietReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    MaBaiTap: str = Field(min_length=1, max_length=10)
    Ben: str = Field(pattern="^(Trai|Phai)$")
    SoHiep: int = Field(ge=1, le=10)
    SoLanMoiHiep: int = Field(ge=1, le=50)
    TanSuatTuan: int = Field(ge=1, le=7)
    GhiChu: Optional[str] = Field(default=None, max_length=255)


def _kiem_tra_chi_tiet(ds: List[ChiTietReq]) -> None:
    khoa = set()
    for c in ds:
        if (c.MaBaiTap, c.Ben) in khoa:
            raise HTTPException(status_code=422, detail="Bài tập %s (bên %s) bị chọn hai lần" % (c.MaBaiTap, c.Ben))
        khoa.add((c.MaBaiTap, c.Ben))


def _kiem_tra_ngay(bat_dau: datetime.date, ket_thuc: datetime.date, kiem_qua_khu: bool) -> None:
    if ket_thuc < bat_dau:
        raise HTTPException(status_code=422, detail="Ngày kết thúc phải sau hoặc bằng ngày bắt đầu")
    if (ket_thuc - bat_dau).days > TOI_DA_NGAY_LIEU_TRINH:
        raise HTTPException(status_code=422, detail="Liệu trình tối đa %d ngày" % TOI_DA_NGAY_LIEU_TRINH)
    if kiem_qua_khu and bat_dau < bay_gio_vn().date():
        raise HTTPException(status_code=422, detail="Ngày bắt đầu không được ở quá khứ")


def _them_chi_tiet(db: Session, ma_lt: str, ds: List[ChiTietReq]) -> None:
    ma_bai = {c.MaBaiTap for c in ds}
    co = {m for (m,) in db.query(BaiTap.MaBaiTap).filter(BaiTap.MaBaiTap.in_(ma_bai), BaiTap.TrangThai.is_(True))}
    thieu = sorted(ma_bai - co)
    if thieu:
        raise HTTPException(status_code=422, detail="Bài tập %s không tồn tại hoặc đã tắt" % thieu[0])
    for c in ds:
        db.add(ChiTietLieuTrinh(MaLieuTrinh=ma_lt, MaBaiTap=c.MaBaiTap, Ben=c.Ben, SoHiep=c.SoHiep, SoLanMoiHiep=c.SoLanMoiHiep,
                                TanSuatTuan=c.TanSuatTuan, GhiChu=(c.GhiChu or "").strip() or None))


class LieuTrinhReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    MaBenhNhan: str = Field(min_length=1, max_length=10)
    MucTieu: Optional[str] = Field(default=None, max_length=500)
    NgayBatDau: datetime.date
    NgayKetThuc: datetime.date
    ChiTiet: List[ChiTietReq] = Field(min_length=1, max_length=10)
    KichHoat: bool = False  # true: bắt đầu thực hiện ngay sau khi lập


class LieuTrinhSuaReq(BaseModel):
    """Sửa liệu trình đang ở bản nháp. Không đổi bệnh nhân. ChiTiet (nếu gửi) thay toàn bộ danh sách bài tập."""
    model_config = ConfigDict(extra="forbid")
    MucTieu: Optional[str] = Field(default=None, max_length=500)
    NgayBatDau: Optional[datetime.date] = None
    NgayKetThuc: Optional[datetime.date] = None
    ChiTiet: Optional[List[ChiTietReq]] = Field(default=None, min_length=1, max_length=10)


class DoiTrangThaiReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    TrangThai: str = Field(pattern="^(DangThucHien|HoanThanh|Huy)$")


def _lieu_trinh_cua_toi(db: Session, bs: BacSi, ma: str, khoa: bool = False) -> LieuTrinhPhucHoi:
    q = db.query(LieuTrinhPhucHoi).filter(LieuTrinhPhucHoi.MaLieuTrinh == ma, LieuTrinhPhucHoi.MaBacSi == bs.MaBacSi)
    lt = (q.with_for_update() if khoa else q).first()
    if lt is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy liệu trình")
    return lt


def _chi_tiet_day_du(db: Session, lt: LieuTrinhPhucHoi) -> dict:
    ct, tk = _chi_tiet_theo_lieu_trinh(db, [lt.MaLieuTrinh]), _thong_ke_buoi(db, [lt.MaLieuTrinh])
    ten_bn = db.query(BenhNhan.HoTen).filter(BenhNhan.MaBenhNhan == lt.MaBenhNhan).scalar()
    return _lieu_trinh_dict(lt, ct.get(lt.MaLieuTrinh, []), tk, ten_bn=ten_bn)


def _bs_duoc_lap_lieu_trinh(bs: BacSi = Depends(get_current_doctor)) -> BacSi:
    """Chỉ bác sĩ được quản trị cấp quyền 'Tập tại nhà' (BacSi.TapTaiNha) mới lập/sửa/kích hoạt liệu trình. Xem và kết thúc liệu trình đã có thì không cần."""
    if not bs.TapTaiNha:
        raise HTTPException(status_code=403, detail="Tài khoản của bạn chưa được cấp quyền lập liệu trình tập tại nhà. Liên hệ quản trị viên.")
    return bs


@bac_si.post("/plans")
def lap_lieu_trinh(req: LieuTrinhReq, bs: BacSi = Depends(_bs_duoc_lap_lieu_trinh), db: Session = Depends(get_db)):
    """Lập liệu trình cho bệnh nhân CÓ lượt đã duyệt với bác sĩ này. Mặc định ở bản nháp (sửa được); KichHoat=true để bắt đầu ngay."""
    _kiem_tra_ngay(req.NgayBatDau, req.NgayKetThuc, kiem_qua_khu=True)
    _kiem_tra_chi_tiet(req.ChiTiet)
    if not _co_quyen_benh_nhan(db, bs, req.MaBenhNhan):
        raise HTTPException(status_code=404, detail="Không tìm thấy bệnh nhân")
    ma = tao_ma("LT")
    db.add(LieuTrinhPhucHoi(MaLieuTrinh=ma, MaBenhNhan=req.MaBenhNhan, MaBacSi=bs.MaBacSi, MucTieu=(req.MucTieu or "").strip() or None,
                            NgayBatDau=req.NgayBatDau, NgayKetThuc=req.NgayKetThuc, TrangThai="Nhap", NgayTao=bay_gio_vn()))
    db.flush()
    _them_chi_tiet(db, ma, req.ChiTiet)
    db.flush()
    if req.KichHoat:
        db.query(LieuTrinhPhucHoi).filter(LieuTrinhPhucHoi.MaLieuTrinh == ma).update({"TrangThai": "DangThucHien"})
    db.commit()
    return {"message": "Đã lập liệu trình", "MaLieuTrinh": ma, "TrangThai": "DangThucHien" if req.KichHoat else "Nhap"}


@bac_si.get("/plans")
def ds_lieu_trinh(response: Response, maBenhNhan: Optional[str] = Query(default=None, max_length=10), trangThai: Optional[str] = Query(default=None, max_length=20),
                  trang: int = Query(default=1, ge=1), soDong: int = Query(default=20, ge=1, le=100), bs: BacSi = Depends(get_current_doctor),
                  db: Session = Depends(get_db)):
    """Liệu trình do tôi lập, mới nhất trước. Tổng số dòng ở tiêu đề X-Tong-So."""
    if trangThai and trangThai not in ("Nhap", "DangThucHien", "HoanThanh", "Huy"):
        raise HTTPException(status_code=422, detail="Trạng thái không hợp lệ")
    query = db.query(LieuTrinhPhucHoi, BenhNhan.HoTen).join(BenhNhan, BenhNhan.MaBenhNhan == LieuTrinhPhucHoi.MaBenhNhan).filter(LieuTrinhPhucHoi.MaBacSi == bs.MaBacSi)
    if maBenhNhan:
        query = query.filter(LieuTrinhPhucHoi.MaBenhNhan == maBenhNhan)
    if trangThai:
        query = query.filter(LieuTrinhPhucHoi.TrangThai == trangThai)
    rows = _phan_trang(query.order_by(LieuTrinhPhucHoi.NgayTao.desc(), LieuTrinhPhucHoi.MaLieuTrinh), trang, soDong, response).all()
    ma = [lt.MaLieuTrinh for lt, _ in rows]
    ct, tk = _chi_tiet_theo_lieu_trinh(db, ma), _thong_ke_buoi(db, ma)
    return [_lieu_trinh_dict(lt, ct.get(lt.MaLieuTrinh, []), tk, ten_bn=ten) for lt, ten in rows]


@bac_si.get("/plans/{ma_lieu_trinh}")
def chi_tiet_lieu_trinh(ma_lieu_trinh: str, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Chi tiết liệu trình của tôi: bài tập, thống kê, TỔNG HỢP kết quả từng bài (cộng dồn các buổi) và 20 buổi gần nhất."""
    lt = _lieu_trinh_cua_toi(db, bs, ma_lieu_trinh)
    d = _chi_tiet_day_du(db, lt)
    ten = dict(db.query(BaiTap.MaBaiTap, BaiTap.TenBaiTap))
    d["TongHop"] = [{"MaBaiTap": ma, "TenBaiTap": ten.get(ma), "Ben": ben, "SoLanDat": int(dat or 0), "SoLanSai": int(sai or 0),
                     "GocLonNhat": float(lon) if lon is not None else None, "GocNhoNhat": float(nho) if nho is not None else None}
                    for ma, ben, dat, sai, lon, nho in (db.query(KetQuaBaiTap.MaBaiTap, KetQuaBaiTap.Ben, func.sum(KetQuaBaiTap.SoLanDat), func.sum(KetQuaBaiTap.SoLanSai),
                                                                 func.max(KetQuaBaiTap.GocLonNhat), func.min(KetQuaBaiTap.GocNhoNhat))
                                                        .join(BuoiTap, BuoiTap.MaBuoiTap == KetQuaBaiTap.MaBuoiTap).filter(BuoiTap.MaLieuTrinh == lt.MaLieuTrinh, BuoiTap.NguoiTap == "BanThan", BuoiTap.VoHieu.is_(False))
                                                        .group_by(KetQuaBaiTap.MaBaiTap, KetQuaBaiTap.Ben).order_by(KetQuaBaiTap.MaBaiTap, KetQuaBaiTap.Ben))]
    buoi = db.query(BuoiTap).filter(BuoiTap.MaLieuTrinh == lt.MaLieuTrinh).order_by(BuoiTap.ThoiGianBatDau.desc(), BuoiTap.MaBuoiTap).limit(20).all()
    kq = _ket_qua_theo_buoi(db, [b.MaBuoiTap for b in buoi])
    nn = _ten_nguoi_nha(db, buoi)
    d["BuoiTap"] = [_buoi_dict(b, kq.get(b.MaBuoiTap, []), nn) for b in buoi]
    return d


@bac_si.put("/plans/{ma_lieu_trinh}")
def sua_lieu_trinh(ma_lieu_trinh: str, req: LieuTrinhSuaReq, bs: BacSi = Depends(_bs_duoc_lap_lieu_trinh), db: Session = Depends(get_db)):
    """Sửa liệu trình khi còn là bản nháp. Đã bắt đầu thì không sửa (muốn đổi: hủy và lập liệu trình mới)."""
    lt = _lieu_trinh_cua_toi(db, bs, ma_lieu_trinh, khoa=True)
    if lt.TrangThai != "Nhap":
        raise HTTPException(status_code=409, detail="Liệu trình đã bắt đầu hoặc kết thúc, không sửa được")
    bat_dau, ket_thuc = req.NgayBatDau or lt.NgayBatDau, req.NgayKetThuc or lt.NgayKetThuc
    _kiem_tra_ngay(bat_dau, ket_thuc, kiem_qua_khu=req.NgayBatDau is not None)
    if req.ChiTiet is not None:
        _kiem_tra_chi_tiet(req.ChiTiet)
    if "MucTieu" in req.model_fields_set:
        lt.MucTieu = (req.MucTieu or "").strip() or None
    lt.NgayBatDau, lt.NgayKetThuc = bat_dau, ket_thuc
    db.flush()
    if req.ChiTiet is not None:
        db.query(ChiTietLieuTrinh).filter(ChiTietLieuTrinh.MaLieuTrinh == lt.MaLieuTrinh).delete(synchronize_session=False)
        db.flush()
        _them_chi_tiet(db, lt.MaLieuTrinh, req.ChiTiet)
    db.commit()
    return {"message": "Đã cập nhật liệu trình", "MaLieuTrinh": lt.MaLieuTrinh}


class XuLyBuoiReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    Hanh: Literal["VoHieu", "XacNhan", "KhoiPhuc"]
    LyDo: Optional[str] = Field(default=None, max_length=200)


@bac_si.put("/sessions/{ma_buoi}/review")
def xu_ly_buoi_tap(ma_buoi: str, req: XuLyBuoiReq, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Bác sĩ xem lại buổi tập (do người khác tập hoặc bị cảnh báo dáng người): VoHieu = không tính vào tiến độ; XacNhan = đúng là bệnh nhân (bỏ cảnh báo);
    KhoiPhuc = tính lại buổi đã vô hiệu. Chỉ với buổi thuộc liệu trình do chính bác sĩ lập."""
    buoi = (db.query(BuoiTap).join(LieuTrinhPhucHoi, LieuTrinhPhucHoi.MaLieuTrinh == BuoiTap.MaLieuTrinh)
            .filter(BuoiTap.MaBuoiTap == ma_buoi.strip(), LieuTrinhPhucHoi.MaBacSi == bs.MaBacSi).with_for_update(of=BuoiTap).first())
    if buoi is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy buổi tập")
    ly_do = " ".join((req.LyDo or "").split()) or None
    if req.Hanh == "VoHieu":
        if not ly_do:
            raise HTTPException(status_code=422, detail="Cần nhập lý do vô hiệu hóa buổi tập")
        if buoi.VoHieu:
            raise HTTPException(status_code=409, detail="Buổi tập này đã bị vô hiệu hóa")
        buoi.VoHieu = True
        if buoi.ChiSoCoThe is not None:   # buổi này có thể đã góp vào mẫu chuẩn: xóa mẫu, các buổi hợp lệ SAU này sẽ học lại
            lt = db.get(LieuTrinhPhucHoi, buoi.MaLieuTrinh)
            db.query(MauCoThe).filter(MauCoThe.MaBenhNhan == lt.MaBenhNhan).delete(synchronize_session=False)
    elif req.Hanh == "XacNhan":
        if not buoi.CanhBaoNguoiTap:
            raise HTTPException(status_code=409, detail="Buổi tập này không có cảnh báo cần xác nhận")
        buoi.CanhBaoNguoiTap = False
    else:
        if not buoi.VoHieu:
            raise HTTPException(status_code=409, detail="Buổi tập này chưa bị vô hiệu hóa")
        buoi.VoHieu = False
    buoi.LyDoXuLy, buoi.MaBacSiXuLy, buoi.NgayXuLy = ly_do or ("Bác sĩ " + ("xác nhận đúng bệnh nhân" if req.Hanh == "XacNhan" else "khôi phục buổi tập")), bs.MaBacSi, bay_gio_vn()
    db.commit()
    return {"message": "Đã cập nhật buổi tập", "MaBuoiTap": buoi.MaBuoiTap, "VoHieu": buoi.VoHieu, "CanhBaoNguoiTap": buoi.CanhBaoNguoiTap}


@bac_si.put("/plans/{ma_lieu_trinh}/status")
def doi_trang_thai_lieu_trinh(ma_lieu_trinh: str, req: DoiTrangThaiReq, bs: BacSi = Depends(get_current_doctor), db: Session = Depends(get_db)):
    """Nhap -> DangThucHien | Huy;  DangThucHien -> HoanThanh | Huy. Liệu trình đã kết thúc (HoanThanh, Huy) không đổi nữa."""
    if req.TrangThai == "DangThucHien" and not bs.TapTaiNha:   # giao liệu trình cho bệnh nhân cần quyền; hoàn thành/hủy liệu trình đã có thì không
        raise HTTPException(status_code=403, detail="Tài khoản của bạn chưa được cấp quyền lập liệu trình tập tại nhà. Liên hệ quản trị viên.")
    lt = _lieu_trinh_cua_toi(db, bs, ma_lieu_trinh, khoa=True)
    hop_le = {"Nhap": ("DangThucHien", "Huy"), "DangThucHien": ("HoanThanh", "Huy")}.get(lt.TrangThai, ())
    if req.TrangThai not in hop_le:
        raise HTTPException(status_code=409, detail="Không chuyển liệu trình từ %s sang %s được" % (lt.TrangThai, req.TrangThai))
    if req.TrangThai == "DangThucHien" and lt.NgayKetThuc < bay_gio_vn().date():
        raise HTTPException(status_code=409, detail="Ngày kết thúc đã qua, hãy sửa ngày trước khi bắt đầu")
    lt.TrangThai = req.TrangThai
    db.commit()
    return {"message": "Đã cập nhật trạng thái", "MaLieuTrinh": lt.MaLieuTrinh, "TrangThai": lt.TrangThai}


# ================================================================== QUẢN TRỊ: DANH MỤC BÀI TẬP
class GocReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    Khop: str = Field(pattern="^(KHUYU|VAI|GOI|HONG|THAN)$")
    GocMucTieu: float = Field(ge=0, le=180)
    DungSai: float = Field(gt=0, le=60)
    LoiNhac: Optional[str] = Field(default=None, max_length=100)


class PhaReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    TenPha: str = Field(min_length=1, max_length=50)
    ThoiGianGiuGiay: int = Field(default=0, ge=0, le=60)
    Goc: List[GocReq] = Field(min_length=1, max_length=5)


_DUONG_DAN_VIDEO = r"^https?://[^\s\"'<>\\]+$"


class BaiTapReq(BaseModel):
    """Tạo bài tập. Pha đánh số từ 1 theo thứ tự trong danh sách: pha 1 = tư thế bắt đầu, pha 2 = tư thế mục tiêu."""
    model_config = ConfigDict(extra="forbid")
    TenBaiTap: str = Field(min_length=1, max_length=100)
    MoTa: Optional[str] = Field(default=None, max_length=1000)
    VideoHuongDan: Optional[str] = Field(default=None, max_length=500, pattern=_DUONG_DAN_VIDEO)
    NhomCo: Optional[str] = Field(default=None, max_length=50)
    MucDo: str = Field(default="De", pattern="^(De|TrungBinh|Kho)$")
    GocNhin: str = Field(pattern="^(Truoc|Nghieng)$")
    KhopChinh: str = Field(pattern="^(KHUYU|VAI|GOI|HONG)$")
    ChongChiDinh: Optional[str] = Field(default=None, max_length=500)
    Pha: List[PhaReq] = Field(min_length=2, max_length=6)
    KichHoat: bool = False


class BaiTapSuaReq(BaseModel):
    """Sửa bài tập. Thông tin mô tả sửa tự do. KhopChinh, GocNhin hoặc Pha chỉ sửa được khi bài tập đang TẮT và chưa dùng trong liệu trình nào."""
    model_config = ConfigDict(extra="forbid")
    TenBaiTap: Optional[str] = Field(default=None, min_length=1, max_length=100)
    MoTa: Optional[str] = Field(default=None, max_length=1000)
    VideoHuongDan: Optional[str] = Field(default=None, max_length=500, pattern=_DUONG_DAN_VIDEO)
    NhomCo: Optional[str] = Field(default=None, max_length=50)
    MucDo: Optional[str] = Field(default=None, pattern="^(De|TrungBinh|Kho)$")
    GocNhin: Optional[str] = Field(default=None, pattern="^(Truoc|Nghieng)$")
    KhopChinh: Optional[str] = Field(default=None, pattern="^(KHUYU|VAI|GOI|HONG)$")
    ChongChiDinh: Optional[str] = Field(default=None, max_length=500)
    Pha: Optional[List[PhaReq]] = Field(default=None, min_length=2, max_length=6)


class BatTatReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: bool


def _kiem_tra_pha(khop_chinh: str, pha: List[PhaReq]) -> None:
    """Báo lỗi dễ hiểu trước khi CSDL (RB-50) kiểm lại: mỗi khớp một góc mỗi pha; pha 1 và 2 có góc khớp chính, hai góc cách nhau ít nhất 5 độ."""
    for i, p in enumerate(pha, 1):
        khop = [g.Khop for g in p.Goc]
        if len(set(khop)) != len(khop):
            raise HTTPException(status_code=422, detail="Pha %d có hai góc cho cùng một khớp" % i)
    g12 = []
    for i in (0, 1):
        g = next((g for g in pha[i].Goc if g.Khop == khop_chinh), None)
        if g is None:
            raise HTTPException(status_code=422, detail="Pha %d phải có góc mục tiêu cho khớp chính (%s)" % (i + 1, khop_chinh))
        g12.append(g.GocMucTieu)
    if abs(g12[0] - g12[1]) < 5:
        raise HTTPException(status_code=422, detail="Góc khớp chính của pha 1 và pha 2 phải cách nhau ít nhất 5 độ")


def _them_pha(db: Session, ma: str, pha: List[PhaReq]) -> None:
    for i, p in enumerate(pha, 1):
        db.add(PhaBaiTap(MaBaiTap=ma, ThuTuPha=i, TenPha=p.TenPha.strip(), ThoiGianGiuGiay=p.ThoiGianGiuGiay))
    db.flush()
    for i, p in enumerate(pha, 1):
        for g in p.Goc:
            db.add(GocMucTieu(MaBaiTap=ma, ThuTuPha=i, Khop=g.Khop, GocMucTieu=g.GocMucTieu, DungSai=g.DungSai, LoiNhac=(g.LoiNhac or "").strip() or None))
    db.flush()


def _bai_tap_hoac_404(db: Session, ma: str, khoa: bool = False) -> BaiTap:
    q = db.query(BaiTap).filter(BaiTap.MaBaiTap == ma)
    bt = (q.with_for_update() if khoa else q).first()
    if bt is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy bài tập")
    return bt


def _da_dung(db: Session, ma: str) -> bool:
    return (db.query(ChiTietLieuTrinh.MaBaiTap).filter(ChiTietLieuTrinh.MaBaiTap == ma).first() is not None
            or db.query(KetQuaBaiTap.MaBaiTap).filter(KetQuaBaiTap.MaBaiTap == ma).first() is not None)


@quan_tri.get("/exercises")
def ds_bai_tap_quan_tri(trangThai: Optional[bool] = None, db: Session = Depends(get_db)):
    """Toàn bộ bài tập (cả bài đang tắt), kèm pha, góc và cờ DaDung (đã nằm trong liệu trình hoặc có kết quả)."""
    query = db.query(BaiTap.MaBaiTap)
    if trangThai is not None:
        query = query.filter(BaiTap.TrangThai == trangThai)
    ma = [m for (m,) in query.order_by(BaiTap.MaBaiTap)]
    bai = _nap_bai_tap(db, ma)
    dung = {m for (m,) in db.query(ChiTietLieuTrinh.MaBaiTap).filter(ChiTietLieuTrinh.MaBaiTap.in_(ma)).distinct()} if ma else set()
    dung |= {m for (m,) in db.query(KetQuaBaiTap.MaBaiTap).filter(KetQuaBaiTap.MaBaiTap.in_(ma)).distinct()} if ma else set()
    return [dict(bai[m], DaDung=m in dung) for m in ma if m in bai]


@quan_tri.post("/exercises")
def them_bai_tap(req: BaiTapReq, db: Session = Depends(get_db)):
    """Thêm bài tập. Luôn tạo ở trạng thái TẮT, thêm pha và góc, rồi mới bật (KichHoat=true) để CSDL kiểm tra đủ pha và góc (RB-50)."""
    _kiem_tra_pha(req.KhopChinh, req.Pha)
    if db.query(BaiTap.MaBaiTap).filter(func.lower(BaiTap.TenBaiTap) == req.TenBaiTap.strip().lower()).first():
        raise HTTPException(status_code=409, detail="Đã có bài tập trùng tên")
    ma = tao_ma("BT")
    db.add(BaiTap(MaBaiTap=ma, TenBaiTap=req.TenBaiTap.strip(), MoTa=req.MoTa, VideoHuongDan=req.VideoHuongDan, NhomCo=req.NhomCo, MucDo=req.MucDo,
                  GocNhin=req.GocNhin, KhopChinh=req.KhopChinh, ChongChiDinh=req.ChongChiDinh, TrangThai=False))
    db.flush()
    _them_pha(db, ma, req.Pha)
    if req.KichHoat:
        db.query(BaiTap).filter(BaiTap.MaBaiTap == ma).update({"TrangThai": True})
    db.commit()
    return {"message": "Đã thêm bài tập", "MaBaiTap": ma, "TrangThai": req.KichHoat}


@quan_tri.put("/exercises/{ma_bai_tap}")
def sua_bai_tap(ma_bai_tap: str, req: BaiTapSuaReq, db: Session = Depends(get_db)):
    bt = _bai_tap_hoac_404(db, ma_bai_tap, khoa=True)
    doi_cau_truc = req.Pha is not None or req.KhopChinh is not None or req.GocNhin is not None
    if doi_cau_truc:
        if bt.TrangThai:
            raise HTTPException(status_code=409, detail="Hãy tắt bài tập trước khi sửa khớp chính, góc nhìn, pha hoặc góc")
        if _da_dung(db, ma_bai_tap):
            raise HTTPException(status_code=409, detail="Bài tập đã dùng trong liệu trình, không sửa pha và góc; hãy tạo bài tập mới")
    if req.TenBaiTap is not None:
        ten = req.TenBaiTap.strip()
        if db.query(BaiTap.MaBaiTap).filter(func.lower(BaiTap.TenBaiTap) == ten.lower(), BaiTap.MaBaiTap != ma_bai_tap).first():
            raise HTTPException(status_code=409, detail="Đã có bài tập trùng tên")
        bt.TenBaiTap = ten
    for cot in ("MoTa", "VideoHuongDan", "NhomCo", "ChongChiDinh"):
        if cot in req.model_fields_set:
            setattr(bt, cot, (getattr(req, cot) or "").strip() or None)
    if req.MucDo is not None:
        bt.MucDo = req.MucDo
    if req.KhopChinh is not None:
        bt.KhopChinh = req.KhopChinh
    if req.GocNhin is not None:
        bt.GocNhin = req.GocNhin
    if req.Pha is not None:
        _kiem_tra_pha(bt.KhopChinh, req.Pha)
        db.query(GocMucTieu).filter(GocMucTieu.MaBaiTap == ma_bai_tap).delete(synchronize_session=False)
        db.query(PhaBaiTap).filter(PhaBaiTap.MaBaiTap == ma_bai_tap).delete(synchronize_session=False)
        db.flush()
        _them_pha(db, ma_bai_tap, req.Pha)
    db.commit()
    return {"message": "Đã cập nhật bài tập", "MaBaiTap": ma_bai_tap}


@quan_tri.put("/exercises/{ma_bai_tap}/status")
def bat_tat_bai_tap(ma_bai_tap: str, req: BatTatReq, db: Session = Depends(get_db)):
    """Bật/tắt bài tập. Bật chỉ thành công khi đủ pha và góc (CSDL kiểm tra, RB-50). Tắt không ảnh hưởng liệu trình đang có bài này."""
    bt = _bai_tap_hoac_404(db, ma_bai_tap, khoa=True)
    bt.TrangThai = req.status
    db.commit()
    return {"message": "Đã cập nhật", "MaBaiTap": ma_bai_tap, "TrangThai": bt.TrangThai}


@quan_tri.delete("/exercises/{ma_bai_tap}")
def xoa_bai_tap(ma_bai_tap: str, db: Session = Depends(get_db)):
    """Xóa bài tập CHƯA dùng. Đã dùng trong liệu trình hoặc có kết quả thì không xóa, hãy tắt."""
    bt = _bai_tap_hoac_404(db, ma_bai_tap, khoa=True)
    if _da_dung(db, ma_bai_tap):
        raise HTTPException(status_code=409, detail="Bài tập đã được dùng, không xóa được. Hãy tắt bài tập.")
    try:
        db.query(GocMucTieu).filter(GocMucTieu.MaBaiTap == ma_bai_tap).delete(synchronize_session=False)
        db.query(PhaBaiTap).filter(PhaBaiTap.MaBaiTap == ma_bai_tap).delete(synchronize_session=False)
        db.delete(bt)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Bài tập đã được dùng, không xóa được. Hãy tắt bài tập.")
    return {"message": "Đã xóa bài tập"}
