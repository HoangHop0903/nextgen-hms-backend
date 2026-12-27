"""Giám sát nguy kịch TỰ ĐỘNG (nguồn sự thật CSDL: sql/45_giam_sat_nguy_kich.sql).

Một ca theo dõi khẩn (GiamSatNguyKich) do ADMIN khởi chạy cho một bệnh nhân ĐÃ cho phép (ViTriBenhNhan.ChoPhep). Khi ca đang chạy, sinh hiệu của bệnh nhân
xấu dần (sinh_hieu_mo_phong.do_nguy_kich). Mỗi lần có người hỏi sinh hiệu, hệ thống chấm điểm cảnh báo sớm; đạt mức Nặng thì ghi nhận PHÁT HIỆN và TỰ tạo yêu cầu cấp cứu
tại VỊ TRÍ ĐIỆN THOẠI gần nhất của bệnh nhân (không quá GIAY_VI_TRI_CU_BN), rồi điều phối đội cứu hộ như yêu cầu thường (cap_cuu.dieu_phoi) và báo điện thoại bệnh nhân.
Chưa có vị trí mới: nhắc bệnh nhân mở ứng dụng; ngay khi điện thoại gửi vị trí, yêu cầu được tạo.

An toàn: chỉ tác động bệnh nhân đã chủ động bật; không tạo ca nếu bệnh nhân đang có yêu cầu cấp cứu thật; ca khẩn tự hết hạn; mọi lần bắt đầu/kết thúc đều ghi nhật ký."""
import datetime
import logging
from typing import Optional

import jwt

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.bac_si_cap_cuu import bao_bac_si
from app.core import thong_bao_day
from app.core.config import settings
from app.core.gioi_han import GioiHan
from app.core.tien_ich import bay_gio_vn, tao_ma
from app.models.cap_cuu import DoiCuuHo, GiamSatNguyKich, LoiMoiCapCuu, ViTriBenhNhan, YeuCauCapCuu
from app.models.models import BenhNhan

log = logging.getLogger(__name__)
GIAY_HET_HAN = 30 * 60          # ca theo dõi khẩn tự hết hạn
GIAY_VI_TRI_CU_BN = 15 * 60     # vị trí điện thoại cũ hơn mức này coi như chưa có
GIAY_TOI_THIEU = 2.0            # chỉ số phải xấu ít nhất ngần này giây mới ghi nhận phát hiện (tránh báo tức thì)
GIOI_HAN_NHAC_VI_TRI = GioiHan(toi_da=1, cua_so_giay=90)     # nhắc bệnh nhân mở ứng dụng: tối đa 1 lần / 90 giây / bệnh nhân
DANG_XU_LY = ("TimBacSi", "DaNhan", "DangDen", "DaDen", "ChuyenVien")
HUY_DUOC = ("TimBacSi", "DaNhan", "DangDen")   # trạng thái còn hủy được khi kết thúc ca khẩn


def ca_dang_chay(db: Session, ma: str, khoa: bool = False) -> Optional[GiamSatNguyKich]:
    """Ca theo dõi khẩn còn hiệu lực (chưa kết thúc, chưa quá GIAY_HET_HAN) của bệnh nhân, hoặc None."""
    han = bay_gio_vn() - datetime.timedelta(seconds=GIAY_HET_HAN)
    q = db.query(GiamSatNguyKich).filter(GiamSatNguyKich.MaBenhNhan == ma, GiamSatNguyKich.KetThuc.is_(None), GiamSatNguyKich.BatDau > han)
    return (q.populate_existing().with_for_update() if khoa else q).first()


def mo_ta_chi_so(v: dict) -> str:
    return "Nhịp tim %d, SpO2 %d%%, nhịp thở %d, huyết áp %d/%d" % (v["mach"], v["spo2"], v["nhipTho"], v["tamThu"], v["tamTruong"])


def _vi_tri_con_moi(db: Session, ma: str) -> Optional[ViTriBenhNhan]:
    vt = db.get(ViTriBenhNhan, ma)
    if vt is None or not vt.ChoPhep or vt.ViDo is None or vt.KinhDo is None or vt.CapNhat is None:
        return None
    return vt if (bay_gio_vn() - vt.CapNhat).total_seconds() <= GIAY_VI_TRI_CU_BN else None


GIAY_HAN_TOKEN = 30 * 60        # nút "Tôi không sao" trên thông báo dùng được trong ngần này thời gian


def tao_token_huy(ma_yc: str, ma_bn: str) -> str:
    """Mã ký số cho nút "Tôi không sao" trên thông báo đẩy (thông báo không có phiên đăng nhập). Chỉ hủy được ĐÚNG yêu cầu này của đúng bệnh nhân này, hết hạn sau
    GIAY_HAN_TOKEN giây. Khóa ký tách khỏi khóa đăng nhập nên không dùng làm token đăng nhập được."""
    return jwt.encode({"yc": ma_yc, "bn": ma_bn, "m": "khong-sao", "exp": datetime.datetime.utcnow() + datetime.timedelta(seconds=GIAY_HAN_TOKEN)},
                      settings.SECRET_KEY + ":khong-sao", algorithm="HS256")


def doc_token_huy(token: str) -> Optional[tuple]:
    """(mã yêu cầu, mã bệnh nhân) nếu mã hợp lệ và chưa hết hạn, ngược lại None."""
    try:
        d = jwt.decode(token, settings.SECRET_KEY + ":khong-sao", algorithms=["HS256"], options={"require": ["exp", "yc", "bn"]})
        return (d["yc"], d["bn"]) if d.get("m") == "khong-sao" and isinstance(d["yc"], str) and isinstance(d["bn"], str) else None
    except jwt.PyJWTError:
        return None


def _bao_benh_nhan(db: Session, ma: str, tieu_de: str, noi_dung: str, nhom: str, them: Optional[dict] = None) -> None:
    tk = db.query(BenhNhan.MaTaiKhoan).filter(BenhNhan.MaBenhNhan == ma).scalar()
    if tk:
        nd = {"t": tieu_de, "n": noi_dung, "u": "/benh-nhan/cap-cuu.html", "g": nhom, "r": True}
        if them:
            nd.update(them)
        thong_bao_day.xep_hang(db, tk, nd)


def tao_ca(db: Session, ma: str, row: GiamSatNguyKich) -> str:
    """Tạo yêu cầu cấp cứu cho ca theo dõi khẩn đã phát hiện. Gọi khi ĐÃ khóa dòng row. Trả: 'da_tao' | 'da_co' | 'thieu_vi_tri'. Người gọi tự commit."""
    from app.api.v1.cap_cuu import dieu_phoi          # nạp muộn: cap_cuu cũng nạp các mô-đun cùng nhóm
    vt = _vi_tri_con_moi(db, ma)
    if vt is None:
        try:
            GIOI_HAN_NHAC_VI_TRI.chan_neu_vuot(ma); GIOI_HAN_NHAC_VI_TRI.ghi(ma)
            _bao_benh_nhan(db, ma, "Cần vị trí của bạn để gọi cấp cứu", "Hệ thống phát hiện chỉ số nguy kịch. Hãy mở ứng dụng và cho phép định vị để gọi đội cứu hộ ngay.", "bn-nk-vt-" + ma)
        except Exception:                               # nhắc quá dày: bỏ qua lần này
            pass
        return "thieu_vi_tri"
    co = db.query(YeuCauCapCuu).filter(YeuCauCapCuu.MaBenhNhan == ma, YeuCauCapCuu.TrangThai.in_(DANG_XU_LY)).first()
    if co is not None:
        row.MaYeuCau = co.MaYeuCau
        return "da_co"
    bay_gio = bay_gio_vn()
    yc = YeuCauCapCuu(MaYeuCau=tao_ma("CC"), MaBenhNhan=ma, ViDo=vt.ViDo, KinhDo=vt.KinhDo, DoChinhXac=vt.DoChinhXac,
                      MoTa=("Tự động phát hiện nguy kịch: " + (row.ThongSo or ""))[:300], TrangThai="TimBacSi", NgayTao=bay_gio, BatDauTim=bay_gio)
    try:
        with db.begin_nested():
            db.add(yc)
            db.flush()
    except IntegrityError:                              # vừa có yêu cầu khác cùng lúc
        return "da_co"
    dieu_phoi(db, yc)
    bao_bac_si(db, yc, "SOS: hệ thống phát hiện ca nguy kịch", "Mở trang Cấp cứu để xem và nhận tư vấn.")
    row.MaYeuCau, row.TuTao = yc.MaYeuCau, True
    _bao_benh_nhan(db, ma, "Cảnh báo sinh hiệu bất thường", "Hệ thống phát hiện chỉ số sinh hiệu của bạn có bất thường và đã gọi đội cứu hộ gần nhất đến vị trí của bạn.",
                   "bn-nk-" + yc.MaYeuCau, {"a": "khong-sao", "k": tao_token_huy(yc.MaYeuCau, ma)})   # không đưa số đo vào thông báo (hiện trên màn hình khóa); "k" = mã cho nút Tôi không sao
    log.warning("GIAM_SAT tao yeu cau %s cho %s", yc.MaYeuCau, ma)
    return "da_tao"


def _tom_tat_ca(db: Session, ma_yc: Optional[str]) -> Optional[dict]:
    if not ma_yc:
        return None
    yc = db.get(YeuCauCapCuu, ma_yc)
    if yc is None:
        return None
    kq = {"ma": yc.MaYeuCau, "trangThai": yc.TrangThai, "tenDoi": None, "khoangCachKm": None}
    if yc.MaDoi and yc.TrangThai in ("DaNhan", "DangDen", "DaDen", "ChuyenVien"):
        d = db.get(DoiCuuHo, yc.MaDoi)
        if d is not None:
            kq["tenDoi"] = d.TenDoi
            if d.ViDo is not None and d.KinhDo is not None:
                from app.api.v1.cap_cuu import khoang_cach_km
                kq["khoangCachKm"] = round(khoang_cach_km(yc.ViDo, yc.KinhDo, d.ViDo, d.KinhDo), 1)
    return kq


def xu_ly(db: Session, ma: str, chung: dict, v: dict) -> Optional[dict]:
    """Gọi mỗi lần hỏi sinh hiệu. Có ca theo dõi khẩn: chấm điểm, ghi nhận phát hiện, tạo yêu cầu cấp cứu nếu đủ điều kiện. Trả khối 'kichBan' hoặc None. Người gọi tự commit."""
    row = ca_dang_chay(db, ma, khoa=True)
    if row is None:
        return None
    giay = (bay_gio_vn() - row.BatDau).total_seconds()
    if not row.DaPhatHien and chung.get("muc") == "Nang" and giay >= GIAY_TOI_THIEU:
        row.DaPhatHien, row.ThongSo = True, mo_ta_chi_so(v)
        log.warning("GIAM_SAT phat hien nguy kich %s", ma)
    ket_qua = None
    if row.DaPhatHien and row.MaYeuCau is None:
        ket_qua = tao_ca(db, ma, row)
    return {"dangChay": True, "giay": int(giay), "nguyKich": bool(row.DaPhatHien), "thongSo": row.ThongSo,
            "thieuViTri": bool(row.DaPhatHien and row.MaYeuCau is None), "caCapCuu": _tom_tat_ca(db, row.MaYeuCau), "ketQuaTao": ket_qua}


def _huy_yeu_cau(db: Session, yc: YeuCauCapCuu, ly_do: str) -> None:
    """Hủy một yêu cầu do hệ thống tạo: đóng lời mời đang chờ và báo đội đã nhận/đang đến để khỏi chạy xe vô ích. Gọi khi ĐÃ khóa dòng yêu cầu."""
    doi = db.get(DoiCuuHo, yc.MaDoi) if yc.MaDoi else None
    yc.TrangThai, yc.NgayKetThuc, yc.KetQua = "Huy", bay_gio_vn(), ly_do
    for lm in db.query(LoiMoiCapCuu).filter(LoiMoiCapCuu.MaYeuCau == yc.MaYeuCau, LoiMoiCapCuu.TrangThai == "ChoPhanHoi").all():
        lm.TrangThai = "Huy"
    bao_bac_si(db, yc, "Ca cấp cứu đã được hủy", "Ca do hệ thống phát hiện đã được hủy.")
    if doi is not None:
        thong_bao_day.xep_hang(db, doi.MaTaiKhoan, {"t": "Ca cứu hộ đã được hủy", "n": "Ca vừa nhận đã được hủy (%s). Bạn không cần đến nữa." % ly_do.lower(), "u": "/cuu-ho/tong-quan.html", "g": "sos-" + yc.MaYeuCau, "r": False})


def ket_thuc(db: Session, ma: str, ly_do: str = "Kết thúc theo dõi khẩn") -> bool:
    """Kết thúc ca theo dõi khẩn; hủy yêu cầu cấp cứu do chính hệ thống tạo (nếu còn đang xử lý). Trả True nếu có ca đang chạy. Người gọi tự commit."""
    row = db.query(GiamSatNguyKich).filter(GiamSatNguyKich.MaBenhNhan == ma).with_for_update().first()
    if row is None or row.KetThuc is not None:
        return False
    bay_gio = bay_gio_vn()
    row.KetThuc = bay_gio
    if row.MaYeuCau and row.TuTao:
        yc = db.query(YeuCauCapCuu).filter(YeuCauCapCuu.MaYeuCau == row.MaYeuCau).with_for_update().first()
        if yc is not None and yc.TrangThai in HUY_DUOC:       # đội đã đến nơi hoặc đang chuyển viện (ca đã thật sự diễn ra): không tự hủy
            _huy_yeu_cau(db, yc, ly_do)
    log.warning("GIAM_SAT ket thuc %s (%s)", ma, ly_do)
    return True


def bao_khong_sao(db: Session, ma_bn: str, ma_yc: Optional[str] = None) -> str:
    """Bệnh nhân báo "Tôi không sao" (nhầm lẫn từ thiết bị thông minh): kết thúc ca khẩn và hủy yêu cầu cấp cứu do hệ thống tạo.
    ma_yc: nếu có (từ nút trên thông báo) thì phải đúng yêu cầu do hệ thống tạo của bệnh nhân này. Trả 'da_huy' | 'khong_co' | 'da_den' (đội đã đến nơi/chuyển viện: không hủy được).
    Người gọi tự commit."""
    row = db.query(GiamSatNguyKich).filter(GiamSatNguyKich.MaBenhNhan == ma_bn).with_for_update().first()
    if row is None or not row.TuTao or not row.MaYeuCau or (ma_yc is not None and row.MaYeuCau != ma_yc):
        return "khong_co"
    yc = db.query(YeuCauCapCuu).filter(YeuCauCapCuu.MaYeuCau == row.MaYeuCau).with_for_update().first()
    if yc is None:
        return "khong_co"
    if yc.TrangThai == "Huy":
        return "da_huy"                                  # bấm lặp lại: coi như đã xong
    if yc.TrangThai not in HUY_DUOC:
        return "da_den" if yc.TrangThai in DANG_XU_LY else "khong_co"
    if row.KetThuc is None:
        ket_thuc(db, ma_bn, "Bệnh nhân báo không sao")
    else:                                                # ca khẩn đã kết thúc từ trước nhưng yêu cầu còn: vẫn hủy
        _huy_yeu_cau(db, yc, "Bệnh nhân báo không sao")
    return "da_huy"
