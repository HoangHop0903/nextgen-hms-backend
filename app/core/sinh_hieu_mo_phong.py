"""SINH HIỆU MÔ PHỎNG theo thời gian thực cho đồ án (KHÔNG phải số đo thật, KHÔNG ghi vào CSDL).
Giá trị là hàm thuần của (mã bệnh nhân, thời điểm, chỉ số nền): bác sĩ và admin cùng mở một bệnh nhân thì thấy CÙNG số ở cùng thời điểm, hỏi lại luôn nhất quán.
Chỉ số nền lấy từ lượt khám gần nhất đã lưu của bệnh nhân (mạch, huyết áp, nhiệt độ, nhịp thở, SpO2) để người có chỉ số cao thật sự hiện cao; thiếu thì dùng giá trị người lớn khỏe mạnh.
Biến động: nhịp xoang hô hấp (mạch theo nhịp thở), dao động huyết áp chậm, trôi nhiệt độ, thỉnh thoảng một 'cơn' mạch nhanh ngắn kèm huyết áp tăng và SpO2 tụt nhẹ.
Người ỔN ĐỊNH (điểm cảnh báo của chỉ số nền thấp, batOn = 0): số nhích lên xuống vài nhịp mỗi vài giây, quanh chỉ số nền. Người đang TRỞ NẶNG (điểm cao, batOn -> 1): số dao động mạnh và dồn dập
(mạch nhảy hàng chục nhịp, huyết áp và SpO2 tụt/vọt, nhịp thở lúc nhanh lúc chậm, 'cơn' xuất hiện dày và sâu hơn) để thể hiện diễn biến nặng."""
import hashlib
import math
from typing import Optional

KHOANG = {"mach": (35, 190), "tamThu": (70, 230), "tamTruong": (40, 130), "nhipTho": (8, 40), "spo2": (80, 100), "nhietDo": (34.0, 41.0)}
MAC_DINH = {"mach": 76, "tamThu": 120, "tamTruong": 78, "nhipTho": 16, "spo2": 98, "nhietDo": 36.7}


def _hat(ma: str, ten: str) -> float:
    """Số cố định trong [0,1) theo (mã bệnh nhân, tên)."""
    return int(hashlib.sha256((ma + "|" + ten).encode("utf-8")).hexdigest()[:8], 16) / 0x100000000


def _kep(v: float, ten: str) -> float:
    lo, hi = KHOANG[ten]
    return max(lo, min(hi, v))


def do_bat_on(diem: Optional[int]) -> float:
    """Mức bất ổn 0..1 theo điểm cảnh báo sớm của chỉ số nền: <= 3 điểm là ổn định, từ 8 điểm trở lên là bất ổn tối đa."""
    return 0.0 if diem is None else max(0.0, min(1.0, (diem - 3) / 5.0))


def _nhieu(ma: str, ten: str, t: float, chu_ky: float) -> float:
    """Nhiễu mượt trong [-1,1]: nội suy giữa các số cố định theo (mã, tên, ô thời gian), mỗi chu_ky giây đổi hướng một lần."""
    k = math.floor(t / chu_ky)
    a, b = _hat(ma, "%s%d" % (ten, k)) * 2 - 1, _hat(ma, "%s%d" % (ten, k + 1)) * 2 - 1
    x = t / chu_ky - k
    return a + (b - a) * x * x * (3 - 2 * x)


def co_so(mach=None, tam_thu=None, tam_truong=None, nhip_tho=None, spo2=None, nhiet_do=None, bat_on: float = 0.0) -> dict:
    """Chỉ số nền: lấy số đã đo, thiếu thì mặc định; luôn kẹp vào khoảng sinh lý để dữ liệu lạ không làm mô phỏng vô lý."""
    dau = {"mach": mach, "tamThu": tam_thu, "tamTruong": tam_truong, "nhipTho": nhip_tho, "spo2": spo2, "nhietDo": float(nhiet_do) if nhiet_do is not None else None}
    kq = {k: _kep(float(v if v is not None else MAC_DINH[k]), k) for k, v in dau.items()}
    kq["coDuLieuDo"] = sum(1 for v in dau.values() if v is not None)
    kq["batOn"] = max(0.0, min(1.0, float(bat_on)))
    if kq["tamTruong"] >= kq["tamThu"] - 15:
        kq["tamTruong"] = kq["tamThu"] - 15
    return kq


def con(ma: str, t: float, b: float = 0.0) -> float:
    """Mức 'cơn' mạch nhanh trong [0,1]. Người ổn định: chu kỳ ~6 phút, ~55% chu kỳ có cơn 20-40 giây. Người bất ổn (b -> 1): chu kỳ ~2,5 phút, ~90% chu kỳ có cơn, dài hơn."""
    chu_ky = 360.0 - 210.0 * b
    k = math.floor(t / chu_ky)
    if _hat(ma, "con%d" % k) < 0.45 - 0.35 * b:
        return 0.0
    dai = (20.0 + 20.0 * _hat(ma, "dai%d" % k)) * (1.0 + 0.5 * b)
    bat_dau = _hat(ma, "bd%d" % k) * max(1.0, chu_ky - dai - 5.0)
    x = (t - k * chu_ky - bat_dau) / dai
    return math.sin(math.pi * x) ** 2 if 0.0 <= x <= 1.0 else 0.0


def do(ma: str, nen: dict, t: float) -> dict:
    """Sinh hiệu tại thời điểm t (giây từ mốc Unix). Số nguyên (nhiệt độ 1 chữ số thập phân), luôn nằm trong khoảng sinh lý."""
    ph = lambda ten: 2 * math.pi * _hat(ma, ten)
    b = nen.get("batOn", 0.0)
    n = lambda ten, ck: _nhieu(ma, ten, t, ck)
    c = con(ma, t, b)
    tho = math.sin(2 * math.pi * t / (60.0 / max(8.0, nen["nhipTho"])) + ph("pt"))               # nhịp thở thật => mạch dao động theo (nhịp xoang hô hấp)
    mach = (nen["mach"] + 2.0 * tho + 2.0 * math.sin(2 * math.pi * t / 19.0 + ph("m1")) + 3.0 * math.sin(2 * math.pi * t / 140.0 + ph("m2"))
            + 2.2 * n("hr1", 2.5) + b * (8.0 * n("hr2", 1.3) + 11.0 * n("hr3", 9.0)) + 11.0 * (1.0 + 1.9 * b) * c)
    tam_thu = (nen["tamThu"] + 3.0 * math.sin(2 * math.pi * t / 41.0 + ph("b1")) + 4.0 * math.sin(2 * math.pi * t / 190.0 + ph("b2")) + 1.5 * tho
               + 2.0 * n("sb1", 2.7) + b * (9.0 * n("sb2", 1.7) + 12.0 * n("sb3", 11.0)) + 6.0 * (1.0 + 1.8 * b) * c)
    tam_truong = (nen["tamTruong"] + 2.0 * math.sin(2 * math.pi * t / 37.0 + ph("d1")) + 2.5 * math.sin(2 * math.pi * t / 170.0 + ph("d2"))
                  + 1.2 * n("db1", 2.9) + b * (5.0 * n("db2", 1.9) + 7.0 * n("db3", 12.0)) + 3.0 * (1.0 + 1.5 * b) * c)
    nhip_tho = (nen["nhipTho"] + 0.8 * math.sin(2 * math.pi * t / 53.0 + ph("r1")) + 0.6 * math.sin(2 * math.pi * t / 17.0 + ph("r2"))
                + 0.8 * n("rr1", 3.1) + b * (3.0 * n("rr2", 2.0) + 3.0 * n("rr3", 8.0)) + 3.0 * (1.0 + b) * c)
    spo2 = (nen["spo2"] + 0.6 * math.sin(2 * math.pi * t / 29.0 + ph("o1")) + 0.4 * math.sin(2 * math.pi * t / 11.0 + ph("o2"))
            + 0.7 * n("ox1", 3.3) + b * (2.2 * n("ox2", 3.0) + 1.8 * n("ox3", 12.0)) - 1.3 * (1.0 + 1.7 * b) * c)
    nhiet = nen["nhietDo"] + 0.08 * math.sin(2 * math.pi * t / 420.0 + ph("t1")) + 0.04 * math.sin(2 * math.pi * t / 61.0 + ph("t2")) + b * 0.3 * n("tp1", 45.0) + 0.15 * (1.0 + b) * c
    tt = _kep(tam_thu, "tamThu")
    td = min(_kep(tam_truong, "tamTruong"), tt - 15)
    return {"mach": int(round(_kep(mach, "mach"))), "tamThu": int(round(tt)), "tamTruong": int(round(td)), "nhipTho": int(round(_kep(nhip_tho, "nhipTho"))),
            "spo2": int(round(min(100.0, _kep(spo2, "spo2")))), "nhietDo": round(_kep(nhiet, "nhietDo"), 1)}


GIAY_XAU_DAN = 12.0   # thời gian chỉ số xấu từ mức nền đến mức nguy kịch
DICH = {"mach": 152.0, "spo2": 84.0, "nhipTho": 30.0, "tamThu": 82.0, "tamTruong": 48.0, "nhietDo": 38.9}


def do_nguy_kich(ma: str, nen: dict, t: float, giay: float) -> dict:
    """Sinh hiệu khi bệnh nhân diễn biến xấu dần: sau `giay` giây kể từ lúc bắt đầu, mượt từ chỉ số nền (có dao động bình thường) đến mức nguy kịch.
    Hàm thuần của (mã, t, giay); luôn nằm trong khoảng sinh lý."""
    x = max(0.0, min(1.0, giay / GIAY_XAU_DAN))
    f = x * x * (3 - 2 * x)
    v = do(ma, nen, t)
    n = lambda ten, ck: _nhieu(ma, ten, t, ck)
    mach = v["mach"] + (DICH["mach"] - v["mach"]) * f + 3.0 * f * n("nk1", 1.7)
    spo2 = v["spo2"] + (DICH["spo2"] - v["spo2"]) * f + 1.2 * f * n("nk2", 2.3)
    tho = v["nhipTho"] + (DICH["nhipTho"] - v["nhipTho"]) * f + 1.5 * f * n("nk3", 1.9)
    tt = v["tamThu"] + (DICH["tamThu"] - v["tamThu"]) * f + 3.0 * f * n("nk4", 2.9)
    td = v["tamTruong"] + (DICH["tamTruong"] - v["tamTruong"]) * f + 2.0 * f * n("nk5", 3.1)
    nhiet = v["nhietDo"] + (DICH["nhietDo"] - v["nhietDo"]) * f
    tt = _kep(tt, "tamThu"); td = min(_kep(td, "tamTruong"), tt - 15)
    return {"mach": int(round(_kep(mach, "mach"))), "tamThu": int(round(tt)), "tamTruong": int(round(td)), "nhipTho": int(round(_kep(tho, "nhipTho"))),
            "spo2": int(round(min(100.0, _kep(spo2, "spo2")))), "nhietDo": round(_kep(nhiet, "nhietDo"), 1)}


def muc(ten: str, v: float) -> str:
    """Mức từng chỉ số người lớn: 'tot' | 'luu-y' | 'nguy-hiem' (ngưỡng tham khảo, không thay đánh giá của bác sĩ)."""
    b = {"mach": [(50, 59, 101, 120), (0, 49, 121, 999)], "spo2": [(92, 94, 1000, -1), (0, 91, 1000, 1000)], "tamThu": [(90, 99, 140, 159), (0, 89, 160, 999)],
         "nhipTho": [(9, 11, 21, 24), (0, 8, 25, 99)], "nhietDo": [(35.1, 35.9, 37.5, 38.4), (0, 35.0, 38.5, 99)]}[ten]
    lu, ng = b
    if v <= ng[1] or v >= ng[2]:
        return "nguy-hiem"
    if lu[0] <= v <= lu[1] or lu[2] <= v <= lu[3]:
        return "luu-y"
    return "tot"


# ====================================================================== Kiểu APPLE WATCH, ca CHUYỂN NẶNG (dùng cho đội cứu hộ)
# Chỉ những thứ Apple Watch thật sự đo/phát hiện được: nhịp tim, SpO2 (Blood Oxygen), HRV dạng SDNN, nhận định nhịp từ ứng dụng ECG (một đạo trình) và phát hiện té ngã.
# KHÔNG có huyết áp và nhiệt độ cơ thể (Apple Watch không đo trực tiếp). Số là hàm thuần của (mã bệnh nhân, thời điểm): hỏi lại luôn nhất quán, trơn tru, đúng khoảng thực tế.
# Mỗi bệnh nhân rơi vào một trong 4 kịch bản diễn biến nặng (chọn cố định theo mã), giá trị dao động quanh mức đặc trưng và xấu dần rồi giảm nhẹ theo chu kỳ ~4 phút.
KICH_BAN_WATCH = (
    # tên, nhịp tim (nền, biên), SpO2 (nền, biên), HRV ms (nền, biên), nhận định ECG, mức ECG
    {"ten": "Suy hô hấp cấp", "mach": (118, 9), "spo2": (89.0, 2.2), "hrv": (19, 5), "ecg": "Nhịp nhanh xoang", "mucEcg": "luu-y", "nga": 0.25},
    {"ten": "Rung nhĩ đáp ứng thất nhanh", "mach": (146, 11), "spo2": (93.0, 1.5), "hrv": (44, 12), "ecg": "Rung nhĩ", "mucEcg": "nguy-hiem", "nga": 0.2},
    {"ten": "Nhịp chậm kèm ngất", "mach": (40, 3), "spo2": (91.5, 1.5), "hrv": (58, 10), "ecg": "Nhịp chậm", "mucEcg": "nguy-hiem", "nga": 1.0},
    {"ten": "Sốc mất bù", "mach": (136, 8), "spo2": (92.0, 1.8), "hrv": (11, 3), "ecg": "Nhịp nhanh xoang", "mucEcg": "luu-y", "nga": 0.3},
)
KHOANG_WATCH = {"mach": (34, 178), "spo2": (80, 96), "hrv": (6, 80)}


def kich_ban_watch(ma: str) -> dict:
    return KICH_BAN_WATCH[int(_hat(ma, "kbw") * len(KICH_BAN_WATCH)) % len(KICH_BAN_WATCH)]


def muc_watch(ten: str, v: float) -> str:
    """Mức từng chỉ số kiểu Apple Watch (ngưỡng tham khảo người lớn, không thay đánh giá của bác sĩ)."""
    if ten == "mach":
        return "nguy-hiem" if (v >= 121 or v <= 44) else ("luu-y" if (v >= 101 or v <= 54) else "tot")
    if ten == "spo2":
        return "nguy-hiem" if v <= 91 else ("luu-y" if v <= 94 else "tot")
    if ten == "hrv":
        return "nguy-hiem" if v <= 15 else ("luu-y" if v <= 25 else "tot")
    raise KeyError(ten)


def do_watch_nang(ma: str, t: float) -> dict:
    """Sinh hiệu kiểu Apple Watch của một ca CHUYỂN NẶNG tại thời điểm t (giây Unix). Trả dạng tương thích khung sinh hiệu ở giao diện (giaTri, muc, mucChung, batOn)."""
    kb = kich_ban_watch(ma)
    ph = lambda ten: 2 * math.pi * _hat(ma, ten)
    n = lambda ten, ck: _nhieu(ma, ten, t, ck)
    xau = 0.5 + 0.5 * math.sin(2 * math.pi * t / 240.0 + ph("xau"))          # 0..1: lúc xấu hơn / đỡ hơn, chu kỳ ~4 phút (trơn)
    c = con(ma, t, 1.0)                                                      # cơn xấu đột ngột (ngắn)
    m0, mb = kb["mach"]
    mach = m0 + mb * (0.55 * (xau - 0.5) * 2 + 0.6 * n("w1", 2.4) + 0.35 * math.sin(2 * math.pi * t / 7.0 + ph("w2"))) + (0.6 * mb) * c * (1 if m0 > 90 else -0.5)
    if kb["ecg"] == "Rung nhĩ":                                              # rung nhĩ: nhịp rất không đều, nhảy theo từng vài giây
        mach += 4.0 * n("af", 2.2)
    s0, sb = kb["spo2"]
    spo2 = s0 + sb * (-0.6 * (xau - 0.5) * 2 + 0.5 * n("w3", 3.7) + 0.2 * math.sin(2 * math.pi * t / 13.0 + ph("w4"))) - 1.4 * c
    h0, hb = kb["hrv"]
    hrv = h0 + hb * (0.7 * n("w5", 6.0) - 0.5 * (xau - 0.5) * 2) - 2.0 * c
    nga_gan = kb["nga"] >= 1.0 or _hat(ma, "nga") < kb["nga"]
    phut_nga = int(3 + 12 * _hat(ma, "ngap")) if nga_gan else None
    v = {"mach": int(round(max(KHOANG_WATCH["mach"][0], min(KHOANG_WATCH["mach"][1], mach)))), "spo2": int(round(max(KHOANG_WATCH["spo2"][0], min(KHOANG_WATCH["spo2"][1], spo2)))),
         "hrv": int(round(max(KHOANG_WATCH["hrv"][0], min(KHOANG_WATCH["hrv"][1], hrv)))), "nhipEcg": kb["ecg"], "teNga": nga_gan, "phutSauTeNga": phut_nga}
    muc_ = {"mach": muc_watch("mach", v["mach"]), "spo2": muc_watch("spo2", v["spo2"]), "hrv": muc_watch("hrv", v["hrv"]), "nhipEcg": kb["mucEcg"], "teNga": "nguy-hiem" if nga_gan else "tot"}
    return {"nguon": "AppleWatch", "kichBan": kb["ten"], "giaTri": v, "muc": muc_, "mucChung": "Nang", "batOn": 1.0 if kb["ecg"] in ("Rung nhĩ",) else 0.6, "diemChung": None, "batThuong": []}
