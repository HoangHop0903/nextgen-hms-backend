"""Nhận biết người tập: tỷ lệ cơ thể (chiều dài các đoạn xương chia cho chiều dài thân) đo từ khung xương trong trình duyệt.
Chỉ lưu SỐ, không lưu ảnh hay video. So với mẫu chuẩn của bệnh nhân theo góc nhìn; lệch nhiều thì CẢNH BÁO cho bác sĩ xem (không tự khóa).
Đây là tín hiệu hỗ trợ, không phải xác thực danh tính: người nhà cùng vóc dáng vẫn có thể lọt, nên buổi tập luôn có khai báo 'ai tập' và bác sĩ quyết định."""
from typing import Dict, Optional

KHOA = ("sw", "ua", "fa", "th", "sh", "hw")     # vai rộng, cánh tay trên, cẳng tay, đùi, cẳng chân, hông rộng (đều chia chiều dài thân)
TOI_THIEU_KHUNG = 15                            # số khung hình hợp lệ tối thiểu để tin chỉ số của một buổi
BUOI_CHUAN_TOI_THIEU = 2                        # cần ít nhất 2 buổi tự tập hợp lệ làm mẫu chuẩn trước khi cảnh báo
NGUONG_LECH = 0.22                              # độ lệch tương đối trung bình vượt ngưỡng này thì cảnh báo
TOI_THIEU_KHOA_SO_SANH = 3                      # cần ít nhất 3 chỉ số chung để so


def hop_le(chi_so: Optional[Dict[str, float]]) -> Optional[Dict[str, float]]:
    """Giữ các khóa biết, ép về số trong khoảng hợp lý; trả None nếu không đủ tin cậy."""
    if not chi_so:
        return None
    r = {}
    for k in KHOA:
        v = chi_so.get(k)
        if isinstance(v, (int, float)) and 0.05 <= float(v) <= 3.0:
            r[k] = round(float(v), 4)
    n = chi_so.get("n")
    if not isinstance(n, (int, float)) or n < TOI_THIEU_KHUNG or len(r) < TOI_THIEU_KHOA_SO_SANH:
        return None
    r["n"] = int(n)
    return r


def do_lech(chi_so: Dict[str, float], mau: Dict[str, float]) -> Optional[float]:
    """Độ lệch tương đối trung bình |x - m| / m trên các khóa chung; None nếu quá ít khóa chung."""
    chung = [k for k in KHOA if k in chi_so and k in mau and mau[k]]
    if len(chung) < TOI_THIEU_KHOA_SO_SANH:
        return None
    return round(sum(abs(chi_so[k] - mau[k]) / mau[k] for k in chung) / len(chung), 3)


def cap_nhat_mau(mau: Optional[Dict[str, float]], chi_so: Dict[str, float]) -> Dict[str, float]:
    """Mẫu chuẩn = trung bình động (buổi đầu nặng ký hơn, về sau tối đa 20%) của các buổi hợp lệ. Lưu thêm 'so_buoi'."""
    if not mau:
        r = {k: chi_so[k] for k in KHOA if k in chi_so}
        r["so_buoi"] = 1
        return r
    so = int(mau.get("so_buoi", 1))
    w = max(1.0 / (so + 1), 0.2) if so >= 1 else 1.0
    r = {}
    for k in KHOA:
        if k in chi_so and k in mau:
            r[k] = round(mau[k] * (1 - w) + chi_so[k] * w, 4)
        elif k in chi_so:
            r[k] = chi_so[k]
        elif k in mau:
            r[k] = mau[k]
    r["so_buoi"] = so + 1
    return r


def danh_gia(chi_so: Optional[Dict[str, float]], mau: Optional[Dict[str, float]]) -> dict:
    """Trả {'canh_bao': bool, 'do_lech': float|None, 'cap_nhat_mau': bool}. Chưa có mẫu đủ buổi thì chỉ học mẫu, không cảnh báo."""
    cs = hop_le(chi_so)
    if cs is None:
        return {"canh_bao": False, "do_lech": None, "cap_nhat_mau": False, "chi_so": None}
    if not mau or int(mau.get("so_buoi", 0)) < BUOI_CHUAN_TOI_THIEU:
        return {"canh_bao": False, "do_lech": do_lech(cs, mau) if mau else None, "cap_nhat_mau": True, "chi_so": cs}
    d = do_lech(cs, mau)
    if d is None:
        return {"canh_bao": False, "do_lech": None, "cap_nhat_mau": False, "chi_so": cs}
    canh = d > NGUONG_LECH
    return {"canh_bao": canh, "do_lech": d, "cap_nhat_mau": not canh, "chi_so": cs}
