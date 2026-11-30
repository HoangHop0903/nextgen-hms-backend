"""Giới hạn số lần theo cửa sổ thời gian, lưu trong bộ nhớ của tiến trình (đủ cho một máy chủ; chạy nhiều tiến trình
thì mỗi tiến trình đếm riêng)."""
import threading
import time
from collections import defaultdict, deque

from fastapi import HTTPException


class GioiHan:
    def __init__(self, toi_da: int, cua_so_giay: int):
        self.toi_da, self.cua_so = toi_da, cua_so_giay
        self._d = defaultdict(deque)
        self._khoa = threading.Lock()

    def _don(self, key, bay_gio):
        q = self._d.get(key)
        if q is not None:
            while q and q[0] <= bay_gio - self.cua_so:
                q.popleft()
            if not q:
                del self._d[key]
                return None
        return q

    def con_cho(self, key) -> int:
        """Số giây phải chờ nếu đã chạm giới hạn, 0 nếu còn được phép."""
        with self._khoa:
            bay_gio = time.monotonic()
            q = self._don(key, bay_gio)
            if q is not None and len(q) >= self.toi_da:
                return max(1, int(q[0] + self.cua_so - bay_gio) + 1)
            return 0

    def ghi(self, key) -> None:
        with self._khoa:
            bay_gio = time.monotonic()
            if len(self._d) > 20000:  # chống phình bộ nhớ
                for k in list(self._d.keys()):
                    self._don(k, bay_gio)
                if len(self._d) > 20000:
                    self._d.clear()
            self._d[key].append(bay_gio)

    def xoa(self, key) -> None:
        with self._khoa:
            self._d.pop(key, None)

    def chan_neu_vuot(self, key) -> None:
        cho = self.con_cho(key)
        if cho:
            raise HTTPException(status_code=429, detail="Thao tác quá nhiều lần, vui lòng thử lại sau %d phút" % ((cho + 59) // 60),
                                headers={"Retry-After": str(cho)})


def lay_ip(request) -> str:
    """IP của người gọi. Chỉ tin X-Forwarded-For khi đặt TRUST_PROXY=1 (chạy sau proxy của Render).
    Lấy phần tử CUỐI (proxy của nền tảng nối vào), vì phần tử đầu do chính client tự gửi nên giả được."""
    import os
    if os.environ.get("TRUST_PROXY") == "1":
        xff = request.headers.get("x-forwarded-for", "")
        cuoi = xff.split(",")[-1].strip() if xff else ""
        if cuoi:
            return cuoi
    return request.client.host if request.client else "?"
