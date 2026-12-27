"""MỘT NGUỒN sinh hiệu mô phỏng cho MỌI màn hình (quản trị, bác sĩ, bác sĩ trực cấp cứu, đội cứu hộ): cùng bệnh nhân, cùng lúc thì cùng số.
Đang khẩn (có ca theo dõi khẩn HOẶC có yêu cầu cấp cứu đang xử lý) thì mọi màn hình cùng thấy chỉ số xấu; hết khẩn thì cùng trở về mức nền. Chỉ ĐỌC CSDL."""
import datetime
import time

from sqlalchemy.orm import Session

from app.core import giam_sat, sinh_hieu_mo_phong as mp
from app.models.cap_cuu import YeuCauCapCuu
from app.models.models import DatLichKham, KhamLamSang, PhieuTiepNhan

BUOC_GIAY = 3      # số đổi theo nhịp 3 giây: các màn hỏi lệch nhau đôi chút vẫn nhận cùng một bộ số


def con_lai() -> float:
    """Số giây đến lúc bộ số đổi: trình duyệt hẹn lần hỏi kế đúng lúc đó, để các màn đặt cạnh nhau đổi số cùng lúc."""
    return round(BUOC_GIAY - time.time() % BUOC_GIAY, 2)


def hien_tai(db: Session, ma: str):
    """Trả (mốc Unix, chỉ số nền, giá trị, điểm cảnh báo, ca theo dõi khẩn hoặc None)."""
    from app.api.v1.admin_benh_ly import tinh_diem            # nạp muộn để core không kéo cả tầng API lúc khởi động
    dong = (db.query(KhamLamSang).join(PhieuTiepNhan, PhieuTiepNhan.MaPhieuTiepNhan == KhamLamSang.MaPhieuTiepNhan)
            .join(DatLichKham, DatLichKham.MaDatLich == PhieuTiepNhan.MaDatLich).filter(DatLichKham.MaBenhNhan == ma)
            .order_by(KhamLamSang.NgayCapNhat.desc()).limit(5).all())
    d = next((x for x in dong if sum(v is not None for v in (x.Mach, x.HuyetApTamThu, x.NhietDo, x.NhipTho, x.SpO2)) >= 3), dong[0] if dong else None)
    nen = mp.co_so(d.Mach, d.HuyetApTamThu, d.HuyetApTamTruong, d.NhipTho, d.SpO2, d.NhietDo) if d else mp.co_so()
    diem_nen = tinh_diem(nen["mach"], nen["tamThu"], nen["nhietDo"], nen["nhipTho"], nen["spo2"])["tong"]
    nen["batOn"] = mp.do_bat_on(diem_nen)          # người có chỉ số nền xấu => số dao động bất ổn (diễn biến nặng); người ổn định => chỉ nhích vài nhịp
    thuc = time.time()
    t = thuc - thuc % BUOC_GIAY
    ca = giam_sat.ca_dang_chay(db, ma)             # ca theo dõi khẩn đang chạy: sinh hiệu xấu dần (core/giam_sat.py)
    tu = ca.BatDau if ca is not None else None
    if tu is None:                                 # người bệnh đang có yêu cầu cấp cứu (tự bấm SOS): cũng là ca nặng
        yc = db.query(YeuCauCapCuu.NgayTao).filter(YeuCauCapCuu.MaBenhNhan == ma, YeuCauCapCuu.TrangThai.in_(giam_sat.DANG_XU_LY)).first()
        tu = yc[0] - datetime.timedelta(seconds=mp.GIAY_XAU_DAN) if yc else None      # tự bấm SOS: nặng ngay, không chạy đoạn "xấu dần"
    if tu is None:
        v = mp.do(ma, nen, t)
    else:
        luc = datetime.datetime.utcfromtimestamp(t) + datetime.timedelta(hours=7)      # giờ VN đúng tại mốc t: mọi màn tính ra cùng số giây
        v = mp.do_nguy_kich(ma, nen, t, max(0.0, (luc - tu).total_seconds()))
    return t, nen, v, tinh_diem(v["mach"], v["tamThu"], v["nhietDo"], v["nhipTho"], v["spo2"]), ca
