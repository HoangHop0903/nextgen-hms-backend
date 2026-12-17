"""Nhắc hẹn qua email theo QUY TẮC rõ ràng (không dùng AI đoán bệnh). Chỉ quản trị dùng, gắn dưới /admin/reminders.
Hai loại:
- TaiKham : bệnh nhân có ngày tái khám (PhieuKham.NgayTaiKham) trong khoảng [hôm nay - 7, hôm nay + 7] và chưa có lịch hẹn nào sắp tới.
            Thư dịch vụ (không phải quảng cáo): gửi cho tài khoản đang hoạt động có email hợp lệ.
- DinhKy  : lần khám gần nhất đã quá 180 ngày và chưa có lịch hẹn sắp tới. Là thư quảng cáo: CHỈ gửi người đã đồng ý nhận thư quảng cáo.
Thư không nêu bệnh, chuyên khoa hay bác sĩ. Mỗi phiếu khám (TaiKham) / mỗi bệnh nhân mỗi năm (DinhKy) chỉ nhắc MỘT lần (khóa chính của NhatKyNhacHen); và mỗi bệnh nhân không nhận hai thư cùng loại trong 14 ngày (TaiKham) / 180 ngày (DinhKy).
Giành chỗ (trạng thái DangGui) trước khi gửi nên hai lô đồng thời không gửi trùng; gửi lỗi (Loi) hoặc kẹt DangGui quá 6 giờ thì được thử lại.
Trần gửi/ngày dùng chung với thư quảng cáo (hạn mức Gmail)."""
import datetime
import os
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.v1.quang_cao import GIOI_HAN_LO, GIOI_HAN_THU, LO_TOI_DA, TRAN_MOI_NGAY, _che_email, _da_gui_hom_nay, lien_ket_huy
from app.core import thu_dien_tu
from app.core.database import get_db
from app.core.tien_ich import bay_gio_vn
from app.core.xac_thuc import yeu_cau_vai_tro
from app.models.models import TaiKhoan

quan_tri = APIRouter()
LOAI = ("TaiKham", "DinhKy")
NGAY_DINH_KY = 180
BIEN_TAI_KHAM = 7
GIO_CHO_THU_LAI = 6      # thư gửi lỗi / kẹt đang gửi: sau 6 giờ mới được chọn lại (tránh lặp vô hạn khi máy chủ thư hỏng)

_KHONG_CO_LICH_SAP_TOI = """NOT EXISTS (SELECT 1 FROM "DatLichKham" d2 JOIN "LichLamViec" l2 ON l2."MaLichLamViec"=d2."MaLichLamViec"
    JOIN "LichPhongKham" lp2 ON lp2."MaLichPhong"=l2."MaLichPhong"
    WHERE d2."MaBenhNhan"=bn."MaBenhNhan" AND d2."TrangThai" NOT IN ('Đã hủy','Hoàn thành') AND lp2."NgayKham" >= :hom_nay)"""

_SQL_TAI_KHAM = text("""
SELECT DISTINCT ON (bn."MaBenhNhan") pk."MaPhieuKham" AS doi_tuong, bn."MaBenhNhan" AS bn, tk."Email" AS email, pk."NgayTaiKham" AS ngay
FROM "PhieuKham" pk
JOIN "PhieuTiepNhan" pt ON pt."MaPhieuTiepNhan"=pk."MaPhieuTiepNhan" JOIN "DatLichKham" dl ON dl."MaDatLich"=pt."MaDatLich"
JOIN "BenhNhan" bn ON bn."MaBenhNhan"=dl."MaBenhNhan" JOIN "TaiKhoan" tk ON tk."MaTaiKhoan"=bn."MaTaiKhoan"
WHERE pk."NgayTaiKham" BETWEEN :tu AND :den AND bn."TrangThai" AND tk."TrangThai" AND coalesce(tk."Email",'') <> ''
  AND NOT EXISTS (SELECT 1 FROM "NhatKyNhacHen" n WHERE n."Loai"='TaiKham' AND n."MaDoiTuong"=pk."MaPhieuKham" AND (n."TrangThai"='DaGui' OR n."NgayGui" > :cho_lai))
  AND NOT EXISTS (SELECT 1 FROM "NhatKyNhacHen" n2 WHERE n2."Loai"='TaiKham' AND n2."MaBenhNhan"=bn."MaBenhNhan" AND n2."MaDoiTuong" <> pk."MaPhieuKham" AND (n2."TrangThai"='DaGui' OR (n2."TrangThai"='DangGui' AND n2."NgayGui" > :cho_lai)) AND n2."NgayGui" > :gan_tk)
  AND """ + _KHONG_CO_LICH_SAP_TOI + """
ORDER BY bn."MaBenhNhan", pk."NgayTaiKham" """)

_SQL_DINH_KY = text("""
SELECT bn."MaBenhNhan" || ':' || :nam AS doi_tuong, bn."MaBenhNhan" AS bn, tk."Email" AS email, max(pk."NgayKham")::date AS ngay
FROM "PhieuKham" pk
JOIN "PhieuTiepNhan" pt ON pt."MaPhieuTiepNhan"=pk."MaPhieuTiepNhan" JOIN "DatLichKham" dl ON dl."MaDatLich"=pt."MaDatLich"
JOIN "BenhNhan" bn ON bn."MaBenhNhan"=dl."MaBenhNhan" JOIN "TaiKhoan" tk ON tk."MaTaiKhoan"=bn."MaTaiKhoan"
WHERE bn."TrangThai" AND tk."TrangThai" AND bn."NhanQuangCao" AND coalesce(tk."Email",'') <> ''
  AND NOT EXISTS (SELECT 1 FROM "NhatKyNhacHen" n WHERE n."Loai"='DinhKy' AND n."MaDoiTuong"=bn."MaBenhNhan" || ':' || :nam AND (n."TrangThai"='DaGui' OR n."NgayGui" > :cho_lai))
  AND NOT EXISTS (SELECT 1 FROM "NhatKyNhacHen" n2 WHERE n2."Loai"='DinhKy' AND n2."MaBenhNhan"=bn."MaBenhNhan" AND n2."MaDoiTuong" <> bn."MaBenhNhan" || ':' || :nam AND (n2."TrangThai"='DaGui' OR (n2."TrangThai"='DangGui' AND n2."NgayGui" > :cho_lai)) AND n2."NgayGui" > :gan_dk)
  AND """ + _KHONG_CO_LICH_SAP_TOI + """
GROUP BY bn."MaBenhNhan", tk."Email" HAVING max(pk."NgayKham") < :moc ORDER BY bn."MaBenhNhan" """)


def ung_vien(db: Session, loai: str, gioi_han: Optional[int] = None) -> list:
    """Danh sách (doi_tuong, ma_bn, email, ngay) đủ điều kiện nhắc ngay bây giờ; email sai định dạng bị loại."""
    now = bay_gio_vn(); hom_nay = now.date()
    if loai == "TaiKham":
        rows = db.execute(_SQL_TAI_KHAM, {"tu": hom_nay - datetime.timedelta(days=BIEN_TAI_KHAM), "den": hom_nay + datetime.timedelta(days=BIEN_TAI_KHAM), "hom_nay": hom_nay,
                                          "cho_lai": now - datetime.timedelta(hours=GIO_CHO_THU_LAI), "gan_tk": now - datetime.timedelta(days=14)}).all()
    else:
        rows = db.execute(_SQL_DINH_KY, {"nam": str(now.year), "moc": now - datetime.timedelta(days=NGAY_DINH_KY), "hom_nay": hom_nay,
                                         "cho_lai": now - datetime.timedelta(hours=GIO_CHO_THU_LAI), "gan_dk": now - datetime.timedelta(days=NGAY_DINH_KY)}).all()
    kq = [(r.doi_tuong, r.bn, r.email.strip(), r.ngay) for r in rows if thu_dien_tu._EMAIL.match((r.email or "").strip())]
    return kq[:gioi_han] if gioi_han else kq


def _loai(v: str) -> str:
    if v not in LOAI:
        raise HTTPException(status_code=422, detail="Loại nhắc không hợp lệ")
    return v


def _goc(request: Request) -> str:
    return os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/") or str(request.base_url).rstrip("/")


def _dung(loai: str, email: str, ngay, request: Request, ma_bn: str, thu_thu: bool = False):
    if loai == "TaiKham":
        return thu_dien_tu.dung_thu_nhac_tai_kham(email, ngay)
    huy = ("%s/api/v1/public/email/unsubscribe?t=thu-nghiem" % _goc(request)) if thu_thu else lien_ket_huy(request, ma_bn)
    return thu_dien_tu.dung_thu_nhac_dinh_ky(email, huy, thu_thu=thu_thu)


@quan_tri.get("/audience")
def khan_gia(db: Session = Depends(get_db)):
    """Số người sẽ được nhắc nếu gửi ngay bây giờ (đã loại người đã nhắc, đã có lịch hẹn sắp tới, email sai)."""
    da_gui = _da_gui_hom_nay(db)
    return {"taiKham": len(ung_vien(db, "TaiKham")), "dinhKy": len(ung_vien(db, "DinhKy")), "tranMoiNgay": TRAN_MOI_NGAY, "daGuiHomNay": da_gui,
            "guiThuDuoc": thu_dien_tu._cau_hinh() is not None, "ngayDinhKy": NGAY_DINH_KY, "bienTaiKham": BIEN_TAI_KHAM}


@quan_tri.get("/preview")
def xem_truoc(request: Request, loai: str = Query(...)):
    _loai(loai)
    m = _dung(loai, "xem-truoc@example.com", bay_gio_vn().date() + datetime.timedelta(days=3), request, "BN0000000", thu_thu=True)
    return {"tieuDe": m["Subject"], "html": m.get_body(preferencelist=("html",)).get_content()}


@quan_tri.post("/test")
def gui_thu(request: Request, loai: str = Query(...), db: Session = Depends(get_db), tk: TaiKhoan = Depends(yeu_cau_vai_tro("ADMIN"))):
    """Gửi bản thử tới email của chính quản trị (không đụng danh sách khách, không ghi nhật ký)."""
    _loai(loai)
    GIOI_HAN_THU.chan_neu_vuot(tk.MaTaiKhoan); GIOI_HAN_THU.ghi(tk.MaTaiKhoan)
    e = (tk.Email or "").strip()
    if not thu_dien_tu._EMAIL.match(e):
        raise HTTPException(status_code=422, detail="Tài khoản quản trị chưa có email hợp lệ để nhận thư thử")
    if thu_dien_tu._cau_hinh() is None:
        raise HTTPException(status_code=503, detail="Chưa cấu hình email gửi thư (MAIL_USER, MAIL_APP_PASSWORD)")
    if not thu_dien_tu.gui_nhieu([_dung(loai, e, bay_gio_vn().date() + datetime.timedelta(days=3), request, "BN0000000", thu_thu=True)])[0]:
        raise HTTPException(status_code=502, detail="Không gửi được thư thử, vui lòng kiểm tra cấu hình email")
    return {"message": "Đã gửi thư thử tới " + _che_email(e)}


@quan_tri.post("/send")
def gui_lo(request: Request, loai: str = Query(...), db: Session = Depends(get_db), tk: TaiKhoan = Depends(yeu_cau_vai_tro("ADMIN"))):
    """Gửi một lô (tối đa LO_TOI_DA thư). Gọi lặp lại tới khi conLai = 0. Giành chỗ trong NhatKyNhacHen trước khi gửi nên hai lô đồng thời không gửi trùng. Hiếm: nếu tiến trình chết SAU khi thư đã đi nhưng TRƯỚC khi ghi DaGui (hoặc SMTP báo lỗi muộn), sau 6 giờ người đó có thể nhận lại một thư nhắc (chấp nhận được với thư nhắc)."""
    _loai(loai)
    GIOI_HAN_LO.chan_neu_vuot(tk.MaTaiKhoan); GIOI_HAN_LO.ghi(tk.MaTaiKhoan)
    if thu_dien_tu._cau_hinh() is None:
        raise HTTPException(status_code=503, detail="Chưa cấu hình email gửi thư (MAIL_USER, MAIL_APP_PASSWORD)")
    if db.bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext('quang-cao-gui'))"))   # cùng khóa với thư quảng cáo: trần ngày dùng chung
    con_tran = TRAN_MOI_NGAY - _da_gui_hom_nay(db)
    if con_tran <= 0:
        db.rollback()
        return {"daGui": 0, "loi": 0, "conLai": len(ung_vien(db, loai)), "tamDung": "Đã chạm trần %d thư trong ngày. Tiếp tục vào ngày mai." % TRAN_MOI_NGAY}
    thu, giu = [], []
    for doi_tuong, ma_bn, email, ngay in ung_vien(db, loai, min(LO_TOI_DA, con_tran)):
        now = bay_gio_vn()
        r = db.execute(text('INSERT INTO "NhatKyNhacHen" ("Loai","MaDoiTuong","MaBenhNhan","NgayGui","TrangThai") VALUES (:l,:d,:b,:n,\'DangGui\') '
                            'ON CONFLICT ("Loai","MaDoiTuong") DO UPDATE SET "TrangThai"=\'DangGui\', "NgayGui"=:n WHERE "NhatKyNhacHen"."TrangThai" <> \'DaGui\' AND "NhatKyNhacHen"."NgayGui" <= :cho RETURNING 1'),
                       {"l": loai, "d": doi_tuong, "b": ma_bn, "n": now, "cho": now - datetime.timedelta(hours=GIO_CHO_THU_LAI)}).first()
        if r:
            giu.append(doi_tuong); thu.append(_dung(loai, email, ngay, request, ma_bn))
    db.commit()   # nhả khóa; các dòng đã giành chỗ ở trạng thái DangGui (đã tính vào trần ngày) cho tới khi gửi xong
    kq = thu_dien_tu.gui_nhieu(thu) if thu else []
    for doi_tuong in giu:
        db.execute(text('UPDATE "NhatKyNhacHen" SET "TrangThai"=:t, "NgayGui"=:n WHERE "Loai"=:l AND "MaDoiTuong"=:d AND "TrangThai"=\'DangGui\''),
                   {"t": "DaGui" if kq and kq[giu.index(doi_tuong)] else "Loi", "n": bay_gio_vn(), "l": loai, "d": doi_tuong})
    db.commit()
    return {"daGui": sum(1 for x in kq if x), "loi": sum(1 for x in kq if not x), "conLai": len(ung_vien(db, loai)), "tamDung": None}
