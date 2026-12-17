"""Dựng tệp Excel (.xlsx) từ các bảng số liệu. Dùng cho báo cáo quản trị. Chỉ ĐỊNH DẠNG dữ liệu được đưa vào, không đọc CSDL.
An toàn: mọi chuỗi được ghi dạng VĂN BẢN (không bao giờ thành công thức, chống 'formula injection' khi mở bằng Excel); tên trang tính được làm sạch."""
import io
import re
import math
from typing import List

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

TOI_DA_DONG = 20000
_CAM_TEN = re.compile(r"[\[\]:*?/\\]")


def _sach(v):
    """Chuỗi: bỏ ký tự điều khiển Excel không chấp nhận (nếu không openpyxl báo lỗi). Số: NaN/vô cực thành ô trống."""
    if isinstance(v, str):
        return ILLEGAL_CHARACTERS_RE.sub("", v)
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return v


def _ten_trang(ten: str, da_dung: set, so: int) -> str:
    t = _CAM_TEN.sub(" ", ten or "").strip().strip("'")[:31] or "Sheet%d" % so
    goc, i = t, 2
    while t.lower() in da_dung:
        hau = " (%d)" % i
        t, i = goc[:31 - len(hau)] + hau, i + 1
    da_dung.add(t.lower())
    return t


def dung_xlsx(sheets: List[dict]) -> bytes:
    """sheets = [{"ten": str, "tieuDe": [str], "dong": [[str|int|float|bool|None]]}]. Trả về nội dung tệp .xlsx.
    Dùng chế độ ghi thẳng (write_only) để 20.000 dòng vẫn nhanh."""
    wb = Workbook(write_only=True)
    da_dung = set()
    for k, sh in enumerate(sheets, 1):
        ws = wb.create_sheet(_ten_trang(sh.get("ten", ""), da_dung, k))
        tieu_de = [_sach(str(x)) for x in sh.get("tieuDe", [])]
        dong = [[_sach(v) for v in r] for r in sh.get("dong", [])]
        tien = [("tiền" in h.lower() or "doanh thu" in h.lower()) for h in tieu_de]
        rong = [min(max(len(h) + 2, 8), 50) for h in tieu_de]
        for r in dong:
            for j, v in enumerate(r):
                if isinstance(v, str) and j < len(rong) and len(v) + 2 > rong[j]:
                    rong[j] = min(len(v) + 2, 50)
        for j, w in enumerate(rong, 1):       # trong chế độ ghi thẳng, cấu hình trang tính phải đặt TRƯỚC khi ghi dòng đầu
            ws.column_dimensions[get_column_letter(j)].width = w
        ws.freeze_panes = "A2"
        if tieu_de and dong:
            ws.auto_filter.ref = "A1:%s%d" % (get_column_letter(len(tieu_de)), len(dong) + 1)
        dau = []
        for h in tieu_de:
            c = WriteOnlyCell(ws, value=h)
            c.data_type = "s"                      # tiêu đề cũng luôn là văn bản
            c.font, c.fill, c.alignment = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="2F5BFF"), Alignment(vertical="center", wrap_text=True)
            dau.append(c)
        ws.append(dau)
        for r in dong:
            hang = []
            for j, v in enumerate(r):
                if isinstance(v, str):
                    c = WriteOnlyCell(ws, value=v)
                    c.data_type = "s"            # luôn là văn bản, kể cả khi bắt đầu bằng = + - @ (chống chèn công thức)
                    hang.append(c)
                elif isinstance(v, (int, float)) and not isinstance(v, bool) and j < len(tien) and tien[j]:
                    c = WriteOnlyCell(ws, value=v)
                    c.number_format = "#,##0"
                    hang.append(c)
                else:
                    hang.append(v)
            ws.append(hang)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
