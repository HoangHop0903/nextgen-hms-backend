"""Khoa học dữ liệu: thống kê bệnh phổ biến, xu hướng, nhóm tuổi/giới, cảnh báo tăng bất thường, vận hành (CHỈ ĐỌC).
- /admin/analytics/*  : chỉ ADMIN (đã bắt buộc ở app/api/v1/__init__.py).
- /public/benh-thuong-gap : bản tin công khai, CHỈ số liệu thật, đã tổng hợp ẩn danh (làm tròn, ẩn nhóm nhỏ, bỏ bệnh nhạy cảm).

Quy ước: kỳ phân tích = N tuần ĐẦY ĐỦ gần nhất (tuần thứ Hai-Chủ nhật; không tính tuần đang diễn ra để so sánh công bằng) so với N tuần ngay trước đó.
Dữ liệu minh họa (bảng ThongKeMau) chỉ được gộp khi quản trị bật gopMau và luôn bị gắn cờ gopMau trong kết quả; không bao giờ dùng cho bản tin công khai."""
import datetime
import math
from collections import defaultdict
from typing import Optional

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.tien_ich import bay_gio_vn

quan_tri = APIRouter()
cong_khai = APIRouter()

NHOM_TUOI = ("0-14", "15-29", "30-44", "45-59", "60+")
SO_TUAN_CHO_PHEP = (4, 8, 13, 26, 52)
TOI_THIEU_CONG_KHAI = 5          # nhóm dưới 5 ca không công bố (tránh suy ra từng người)
NHOM_NHAY_CAM = ("Ung bướu", "Tâm thần", "Khám sức khỏe", "Triệu chứng")   # không đưa lên bản tin công khai
LOI_KHUYEN = {
    "Hô hấp / Tai mũi họng": "Giữ ấm cổ và ngực, rửa tay thường xuyên, đeo khẩu trang nơi đông người. Đi khám sớm nếu sốt cao, ho kéo dài hoặc khó thở.",
    "Da liễu": "Giữ da sạch và khô thoáng, tránh gãi và các chất gây kích ứng đã biết. Đi khám nếu nổi mẩn lan rộng hoặc ngứa kéo dài.",
    "Tiêu hóa": "Ăn chín uống sôi, rửa tay trước khi ăn, uống đủ nước. Đi khám nếu đau bụng dữ dội, nôn nhiều hoặc đi ngoài ra máu.",
    "Mắt": "Không dụi mắt, rửa tay sạch, không dùng chung khăn. Đi khám nếu đỏ mắt kèm đau, nhìn mờ hoặc nhiều ghèn.",
    "Răng hàm mặt": "Đánh răng sau bữa ăn, dùng chỉ nha khoa, khám răng định kỳ 6 tháng một lần.",
    "Tim mạch": "Đo huyết áp định kỳ, ăn giảm muối, vận động đều đặn. Gọi cấp cứu 115 nếu đau ngực dữ dội, khó thở đột ngột.",
    "Nội tiết": "Ăn uống cân đối, hạn chế đường, vận động thường xuyên và kiểm tra đường huyết định kỳ.",
    "Cơ xương khớp": "Vận động nhẹ nhàng đều đặn, giữ tư thế đúng khi làm việc, tránh mang vác nặng đột ngột.",
    "Thần kinh": "Ngủ đủ giấc, hạn chế cà phê buổi tối, giữ nếp sinh hoạt đều đặn. Đi khám nếu đau đầu dữ dội hoặc kéo dài.",
    "Huyết học": "Ăn đủ chất sắt (thịt đỏ, rau xanh đậm), khám sức khỏe định kỳ khi thấy mệt mỏi, da xanh.",
    "Tiết niệu": "Uống đủ nước, không nhịn tiểu. Đi khám nếu tiểu buốt, tiểu máu hoặc đau vùng thắt lưng.",
}
LOI_KHUYEN_CHUNG = "Khám sức khỏe định kỳ và đi khám sớm khi có dấu hiệu bất thường."
LUU_Y_THAT = "Số liệu tổng hợp ẩn danh từ các lượt khám tại bệnh viện, chỉ mang tính tham khảo, không thay thế tư vấn của bác sĩ."
LUU_Y_MINH_HOA = "Đây là số liệu minh họa của bản trình diễn, không phải thống kê thật của bệnh viện. Chỉ mang tính tham khảo, không thay thế tư vấn của bác sĩ."

# SQL lấy số ca THẬT theo tuần / bệnh / nhóm tuổi / giới tính từ phiếu khám. Chỉ phiếu có mã ICD.
_SQL_THAT = text("""
SELECT date_trunc('week', pk."NgayKham")::date AS tuan, pk."MaICD" AS ma,
       CASE WHEN date_part('year', age(pk."NgayKham", bn."NgaySinh")) < 15 THEN '0-14'
            WHEN date_part('year', age(pk."NgayKham", bn."NgaySinh")) < 30 THEN '15-29'
            WHEN date_part('year', age(pk."NgayKham", bn."NgaySinh")) < 45 THEN '30-44'
            WHEN date_part('year', age(pk."NgayKham", bn."NgaySinh")) < 60 THEN '45-59' ELSE '60+' END AS nt,
       bn."GioiTinh" AS gt, count(*) AS so
FROM "PhieuKham" pk
JOIN "PhieuTiepNhan" pt ON pt."MaPhieuTiepNhan" = pk."MaPhieuTiepNhan"
JOIN "DatLichKham" dl ON dl."MaDatLich" = pt."MaDatLich"
JOIN "BenhNhan" bn ON bn."MaBenhNhan" = dl."MaBenhNhan"
WHERE pk."MaICD" IS NOT NULL AND pk."NgayKham" >= :tu AND pk."NgayKham" < :den
GROUP BY 1, 2, 3, 4""")
_SQL_MAU = text('SELECT "Tuan" AS tuan, "MaICD" AS ma, "NhomTuoi" AS nt, "GioiTinh" AS gt, "SoCa" AS so FROM "ThongKeMau" WHERE "Tuan" >= :tu AND "Tuan" < :den')
_SQL_ICD = text('SELECT "MaICD" AS ma, "TenBenh" AS ten, "Nhom" AS nhom FROM "ICD10"')


def thu_hai(d: datetime.date) -> datetime.date:
    return d - datetime.timedelta(days=d.weekday())


def khoang(so_tuan: int, hom_nay: Optional[datetime.date] = None):
    """(đầu kỳ, hết kỳ [không gồm], đầu kỳ trước). Kỳ = so_tuan tuần đầy đủ gần nhất."""
    cuoi = thu_hai(hom_nay or bay_gio_vn().date())          # thứ Hai của tuần đang diễn ra = mốc hết kỳ
    dau = cuoi - datetime.timedelta(weeks=so_tuan)
    return dau, cuoi, dau - datetime.timedelta(weeks=so_tuan)


def lay_ca(db: Session, tu: datetime.date, den: datetime.date, gop_mau: bool) -> list:
    """Danh sách (tuan, ma, nt, gt, so) trong [tu, den). Dữ liệu minh họa chỉ gộp khi gop_mau."""
    p = {"tu": datetime.datetime.combine(tu, datetime.time.min), "den": datetime.datetime.combine(den, datetime.time.min)}
    kq = [tuple(r) for r in db.execute(_SQL_THAT, p).all()]
    if gop_mau:
        kq += [tuple(r) for r in db.execute(_SQL_MAU, {"tu": tu, "den": den}).all()]
    return kq


_SQL_TY_LE_MAU = text("""
SELECT count(*) AS tong, count(*) FILTER (WHERE kl."ChanDoanSoBo" = 'Dữ liệu mẫu') AS mau
FROM "PhieuKham" pk JOIN "PhieuTiepNhan" pt ON pt."MaPhieuTiepNhan" = pk."MaPhieuTiepNhan"
LEFT JOIN "KhamLamSang" kl ON kl."MaPhieuTiepNhan" = pt."MaPhieuTiepNhan"
WHERE pk."MaICD" IS NOT NULL AND pk."NgayKham" >= :tu AND pk."NgayKham" < :den""")


KHOA_MINH_HOA = "thong-ke-minh-hoa"   # CauHinhTrangWeb: '1' = quản trị xác nhận toàn bộ dữ liệu khám hiện tại là dữ liệu mẫu của bản trình diễn


def co_minh_hoa(db: Session) -> bool:
    r = db.execute(text('SELECT "GiaTri" FROM "CauHinhTrangWeb" WHERE "Khoa" = :k'), {"k": KHOA_MINH_HOA}).first()
    return bool(r and r[0] == "1")


def ty_le_mau(db: Session, tu: datetime.date, den: datetime.date) -> float:
    """Tỷ lệ (0..1) phiếu khám trong kỳ thuộc bộ dữ liệu MẪU của bản trình diễn (khám lâm sàng ghi 'Dữ liệu mẫu'). Dùng để báo trung thực khi số liệu chưa phải ca thật."""
    if co_minh_hoa(db):
        return 1.0
    r = db.execute(_SQL_TY_LE_MAU, {"tu": datetime.datetime.combine(tu, datetime.time.min), "den": datetime.datetime.combine(den, datetime.time.min)}).one()
    return round(r.mau / r.tong, 3) if r.tong else 0.0


def thong_tin_icd(db: Session) -> dict:
    return {r.ma: (r.ten, r.nhom) for r in db.execute(_SQL_ICD).all()}


def doi_phan_tram(nay: int, truoc: int) -> Optional[float]:
    """% thay đổi so với kỳ trước; None khi kỳ trước = 0 (không chia cho 0, không bịa số)."""
    return None if truoc <= 0 else round((nay - truoc) * 100.0 / truoc, 1)


def tong_theo(ca: list, vi_tri: int) -> dict:
    d = defaultdict(int)
    for r in ca:
        d[r[vi_tri]] += r[4]
    return d


def phat_hien_tang(chuoi: list, toi_thieu: int = 5) -> Optional[dict]:
    """chuoi = số ca các tuần liên tiếp, phần tử cuối là tuần mới nhất. Cảnh báo khi tuần mới nhất >= toi_thieu, >= 1,5 lần trung bình
    và vượt trung bình + 2 độ lệch chuẩn (độ lệch tối thiểu 1) của các tuần trước. Cần ít nhất 4 tuần trước để so."""
    if len(chuoi) < 5:
        return None
    x, truoc = chuoi[-1], chuoi[:-1]
    tb = sum(truoc) / len(truoc)
    sd = math.sqrt(sum((v - tb) ** 2 for v in truoc) / len(truoc))
    if x >= toi_thieu and x >= 1.5 * tb and x > tb + 2 * max(sd, 1.0):
        return {"tuanNay": x, "trungBinh": round(tb, 1), "doLech": round((x - tb) / max(sd, 1.0), 1)}
    return None


def _kiem_tra_tuan(so_tuan: int) -> int:
    return so_tuan if so_tuan in SO_TUAN_CHO_PHEP else 4


# ------------------------------------------------------------------ quản trị
@quan_tri.get("/overview")
def tong_quan(response: Response, soTuan: int = Query(4), gopMau: bool = Query(False), db: Session = Depends(get_db)):
    """Bệnh phổ biến trong kỳ, so với kỳ trước, và theo nhóm bệnh."""
    response.headers["Cache-Control"] = "no-store"
    n = _kiem_tra_tuan(soTuan); dau, cuoi, dau_truoc = khoang(n)
    ca_nay, ca_truoc = lay_ca(db, dau, cuoi, gopMau), lay_ca(db, dau_truoc, dau, gopMau)
    icd = thong_tin_icd(db); nay, truoc = tong_theo(ca_nay, 1), tong_theo(ca_truoc, 1)
    tong, tong_truoc = sum(nay.values()), sum(truoc.values())
    top = [{"maICD": m, "tenBenh": icd.get(m, (m, ""))[0], "nhom": icd.get(m, ("", ""))[1], "soCa": s, "tyLe": round(s * 100.0 / tong, 1) if tong else 0,
            "soCaTruoc": truoc.get(m, 0), "thayDoi": doi_phan_tram(s, truoc.get(m, 0))} for m, s in sorted(nay.items(), key=lambda x: (-x[1], x[0]))[:10]]
    nhom_nay, nhom_truoc = defaultdict(int), defaultdict(int)
    for m, s in nay.items():
        nhom_nay[icd.get(m, ("", "Khác"))[1] or "Khác"] += s
    for m, s in truoc.items():
        nhom_truoc[icd.get(m, ("", "Khác"))[1] or "Khác"] += s
    nhom = [{"nhom": g, "soCa": s, "soCaTruoc": nhom_truoc.get(g, 0), "thayDoi": doi_phan_tram(s, nhom_truoc.get(g, 0))} for g, s in sorted(nhom_nay.items(), key=lambda x: (-x[1], x[0]))]
    return {"soTuan": n, "tuNgay": dau, "denNgay": cuoi - datetime.timedelta(days=1), "truocTuNgay": dau_truoc, "gopMau": gopMau,
            "tongCa": tong, "tongCaTruoc": tong_truoc, "thayDoiTong": doi_phan_tram(tong, tong_truoc), "top": top, "theoNhom": nhom,
            "tyLeMau": ty_le_mau(db, dau, cuoi)}


@quan_tri.get("/trend")
def xu_huong(response: Response, soTuan: int = Query(26), nhom: Optional[str] = Query(None, max_length=60), maICD: Optional[str] = Query(None, max_length=10),
             gopMau: bool = Query(False), db: Session = Depends(get_db)):
    """Số ca theo từng tuần (tuần trống = 0) cho toàn bệnh viện, một nhóm bệnh hoặc một bệnh."""
    response.headers["Cache-Control"] = "no-store"
    n = soTuan if soTuan in SO_TUAN_CHO_PHEP else 26
    cuoi = khoang(1)[1]; dau = cuoi - datetime.timedelta(weeks=n)
    icd = thong_tin_icd(db); d = defaultdict(int)
    for tuan, m, _nt, _gt, so in lay_ca(db, dau, cuoi, gopMau):
        if maICD and m != maICD:
            continue
        if nhom and (icd.get(m, ("", ""))[1] or "Khác") != nhom:
            continue
        d[tuan] += so
    tuan = [dau + datetime.timedelta(weeks=i) for i in range(n)]
    return {"soTuan": n, "gopMau": gopMau, "nhom": nhom, "maICD": maICD, "chuoi": [{"tuan": t, "soCa": d.get(t, 0)} for t in tuan]}


@quan_tri.get("/demographics")
def nhan_khau(response: Response, soTuan: int = Query(13), maICD: Optional[str] = Query(None, max_length=10), gopMau: bool = Query(False), db: Session = Depends(get_db)):
    """Phân bố theo nhóm tuổi và giới tính trong kỳ (toàn bệnh viện hoặc một bệnh)."""
    response.headers["Cache-Control"] = "no-store"
    n = _kiem_tra_tuan(soTuan) if soTuan in SO_TUAN_CHO_PHEP else 13; dau, cuoi, _ = khoang(n)
    o = {nt: {"Nam": 0, "Nữ": 0, "Khác": 0} for nt in NHOM_TUOI}
    for _t, m, nt, gt, so in lay_ca(db, dau, cuoi, gopMau):
        if maICD and m != maICD:
            continue
        o[nt][gt if gt in ("Nam", "Nữ") else "Khác"] += so
    return {"soTuan": n, "maICD": maICD, "gopMau": gopMau, "nhomTuoi": [{"nhomTuoi": nt, **o[nt], "tong": sum(o[nt].values())} for nt in NHOM_TUOI]}


@quan_tri.get("/anomalies")
def tang_bat_thuong(response: Response, gopMau: bool = Query(False), db: Session = Depends(get_db)):
    """Bệnh có số ca tuần vừa rồi tăng bất thường so với 8 tuần trước đó."""
    response.headers["Cache-Control"] = "no-store"
    cuoi = khoang(1)[1]; dau = cuoi - datetime.timedelta(weeks=9)
    icd = thong_tin_icd(db); theo = defaultdict(lambda: defaultdict(int))
    for tuan, m, _nt, _gt, so in lay_ca(db, dau, cuoi, gopMau):
        theo[m][tuan] += so
    tuan_ds = [dau + datetime.timedelta(weeks=i) for i in range(9)]
    kq = []
    for m, d in theo.items():
        r = phat_hien_tang([d.get(t, 0) for t in tuan_ds])
        if r:
            kq.append({"maICD": m, "tenBenh": icd.get(m, (m, ""))[0], "nhom": icd.get(m, ("", ""))[1], **r})
    kq.sort(key=lambda x: -x["doLech"])
    return {"gopMau": gopMau, "tuanDanhGia": tuan_ds[-1], "canhBao": kq}


@quan_tri.get("/operations")
def van_hanh(response: Response, soTuan: int = Query(4), db: Session = Depends(get_db)):
    """Vận hành (chỉ số liệu thật): giờ cao điểm, tỷ lệ hủy, chuyên khoa đông nhất, bệnh nhân quay lại."""
    response.headers["Cache-Control"] = "no-store"
    n = _kiem_tra_tuan(soTuan); dau, cuoi, _ = khoang(n); p = {"tu": dau, "den": cuoi}
    gio = db.execute(text("""SELECT date_part('hour', dl."KhungGio")::int AS gio, count(*) AS so FROM "DatLichKham" dl
        JOIN "LichLamViec" l ON l."MaLichLamViec"=dl."MaLichLamViec" JOIN "LichPhongKham" lp ON lp."MaLichPhong"=l."MaLichPhong"
        WHERE lp."NgayKham" >= :tu AND lp."NgayKham" < :den AND dl."TrangThai" <> 'Đã hủy' GROUP BY 1 ORDER BY 1"""), p).all()
    tt = db.execute(text("""SELECT count(*) AS tong, count(*) FILTER (WHERE dl."TrangThai"='Đã hủy') AS huy FROM "DatLichKham" dl
        JOIN "LichLamViec" l ON l."MaLichLamViec"=dl."MaLichLamViec" JOIN "LichPhongKham" lp ON lp."MaLichPhong"=l."MaLichPhong"
        WHERE lp."NgayKham" >= :tu AND lp."NgayKham" < :den"""), p).one()
    khoa = db.execute(text("""SELECT ck."TenChuyenKhoa" AS ten, count(*) AS so FROM "DatLichKham" dl
        JOIN "LichLamViec" l ON l."MaLichLamViec"=dl."MaLichLamViec" JOIN "LichPhongKham" lp ON lp."MaLichPhong"=l."MaLichPhong"
        JOIN "BacSi" b ON b."MaBacSi"=l."MaBacSi" JOIN "ChuyenKhoa" ck ON ck."MaChuyenKhoa"=b."MaChuyenKhoa"
        WHERE lp."NgayKham" >= :tu AND lp."NgayKham" < :den AND dl."TrangThai" <> 'Đã hủy' GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 5"""), p).all()
    qlai = db.execute(text("""SELECT count(*) AS bn, count(*) FILTER (WHERE c >= 2) AS lai FROM (SELECT dl."MaBenhNhan", count(*) AS c FROM "PhieuKham" pk
        JOIN "PhieuTiepNhan" pt ON pt."MaPhieuTiepNhan"=pk."MaPhieuTiepNhan" JOIN "DatLichKham" dl ON dl."MaDatLich"=pt."MaDatLich"
        WHERE pk."NgayKham" >= :tu AND pk."NgayKham" < :den GROUP BY 1) x"""), {"tu": datetime.datetime.combine(dau, datetime.time.min), "den": datetime.datetime.combine(cuoi, datetime.time.min)}).one()
    return {"soTuan": n, "tuNgay": dau, "denNgay": cuoi - datetime.timedelta(days=1),
            "gioCaoDiem": [{"gio": r.gio, "soLich": r.so} for r in gio], "tongLich": tt.tong, "soHuy": tt.huy, "tyLeHuy": round(tt.huy * 100.0 / tt.tong, 1) if tt.tong else None,
            "chuyenKhoaDongNhat": [{"ten": r.ten, "soLich": r.so} for r in khoa],
            "benhNhanKham": qlai.bn, "benhNhanQuayLai": qlai.lai}


class CoMinhHoaReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    minhHoa: bool


@quan_tri.get("/demo-flag")
def doc_co_minh_hoa(response: Response, db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return {"minhHoa": co_minh_hoa(db)}


@quan_tri.put("/demo-flag")
def dat_co_minh_hoa(req: CoMinhHoaReq, db: Session = Depends(get_db)):
    """Quản trị xác nhận dữ liệu khám hiện tại là dữ liệu mẫu: bản tin công khai sẽ ghi rõ 'số liệu minh họa'. Tắt khi bệnh viện chạy bằng số liệu thật."""
    db.execute(text('INSERT INTO "CauHinhTrangWeb" ("Khoa","GiaTri","NgayCapNhat") VALUES (:k,:v,:n) ON CONFLICT ("Khoa") DO UPDATE SET "GiaTri"=:v, "NgayCapNhat"=:n'),
               {"k": KHOA_MINH_HOA, "v": "1" if req.minhHoa else "0", "n": bay_gio_vn()})
    db.commit()
    return {"minhHoa": req.minhHoa}


# ------------------------------------------------------------------ công khai
@cong_khai.get("/benh-thuong-gap")
def benh_thuong_gap(response: Response, db: Session = Depends(get_db)):
    """Bản tin ẩn danh: các bệnh gặp nhiều nhất ở bệnh viện trong 4 tuần đầy đủ gần nhất. CHỈ số liệu thật.
    Làm tròn xuống bội số của 5, bỏ nhóm dưới 5 ca, bỏ nhóm bệnh nhạy cảm. Không có thông tin cá nhân."""
    response.headers["Cache-Control"] = "public, max-age=3600"
    dau, cuoi, _ = khoang(4)
    icd = thong_tin_icd(db); nay = tong_theo(lay_ca(db, dau, cuoi, False), 1)
    ds = []
    for m, s in sorted(nay.items(), key=lambda x: (-x[1], x[0])):
        ten, nhom = icd.get(m, (None, None))
        if not ten or nhom in NHOM_NHAY_CAM or s < TOI_THIEU_CONG_KHAI:
            continue
        ds.append({"tenBenh": ten, "nhom": nhom, "soCaXapXi": s - s % 5, "loiKhuyen": LOI_KHUYEN.get(nhom, LOI_KHUYEN_CHUNG)})
        if len(ds) == 5:
            break
    minh_hoa = ty_le_mau(db, dau, cuoi) >= 0.5
    return {"tuNgay": dau, "denNgay": cuoi - datetime.timedelta(days=1), "danhSach": ds, "minhHoa": minh_hoa,
            "luuY": LUU_Y_MINH_HOA if minh_hoa else LUU_Y_THAT}
