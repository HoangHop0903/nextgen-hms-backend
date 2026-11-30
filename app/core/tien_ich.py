"""Tiện ích dùng chung: sinh mã khóa chính, giờ Việt Nam, chuyển dòng CSDL thành dict."""
import datetime
import secrets
import string

_KY_TU = string.ascii_uppercase + string.digits


def tao_ma(tien_to: str, do_dai: int = 10) -> str:
    """Mã ngẫu nhiên dài đúng 10 ký tự (khớp varchar(10)), ví dụ DL7K2M9QX1."""
    return tien_to + "".join(secrets.choice(_KY_TU) for _ in range(do_dai - len(tien_to)))


def bay_gio_vn() -> datetime.datetime:
    """Giờ Việt Nam (UTC+7), không múi giờ, bỏ phần micro giây. Dùng cho ngày đặt, tiếp nhận, thanh toán
    để quy tắc 'ngày tiếp nhận = ngày khám' không lệch ngày khi máy chủ chạy giờ UTC."""
    return (datetime.datetime.utcnow() + datetime.timedelta(hours=7)).replace(microsecond=0)


def ra_dict(doi_tuong) -> dict:
    return {c.key: getattr(doi_tuong, c.key) for c in doi_tuong.__mapper__.column_attrs}
