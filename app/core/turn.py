"""Máy chủ STUN/TURN cho các cuộc gọi trong web (gọi thoại SOS, video hội chẩn).

Ưu tiên Cloudflare Realtime TURN: đặt CF_TURN_KEY_ID và CF_TURN_API_TOKEN (khóa bí mật, CHỈ ở máy chủ) thì mỗi lần cần sẽ xin mật khẩu TẠM.
Không có thì dùng TURN cố định (TURN_URLS, TURN_USERNAME, TURN_CREDENTIAL); không có nữa thì chỉ STUN (hai mạng khác nhau có thể không nối được)."""
import logging
import os

import requests

log = logging.getLogger(__name__)
HAN_GIAY = 4 * 3600       # mật khẩu tạm sống ngần này
STUN = {"urls": ["stun:stun.l.google.com:19302"]}


def _cloudflare():
    khoa, bi_mat = os.environ.get("CF_TURN_KEY_ID", "").strip(), os.environ.get("CF_TURN_API_TOKEN", "").strip()
    if not (khoa.isalnum() and bi_mat):
        return None
    try:
        r = requests.post("https://rtc.live.cloudflare.com/v1/turn/keys/%s/credentials/generate-ice-servers" % khoa,
                          headers={"Authorization": "Bearer " + bi_mat}, json={"ttl": HAN_GIAY}, timeout=5)
        r.raise_for_status()
        ds = []
        for m in r.json()["iceServers"]:
            urls = [u for u in m.get("urls", []) if ":53?" not in u and not u.endswith(":53")]   # trình duyệt chặn cổng 53, để lại chỉ làm chậm
            if urls:
                ds.append({k: (urls if k == "urls" else m[k]) for k in ("urls", "username", "credential") if k in m})
        return ds if any("credential" in m for m in ds) else None
    except Exception as e:   # không ghi nội dung lỗi: có thể chứa địa chỉ kèm khóa
        log.warning("Không lấy được TURN từ Cloudflare: %s", e.__class__.__name__)
        return None


def may_chu_ice() -> dict:
    ds = _cloudflare()
    if ds:
        return {"iceServers": ds, "coTrungChuyen": True}
    urls = [u.strip() for u in os.environ.get("TURN_URLS", "").split(",") if u.strip()]
    ten, mk = os.environ.get("TURN_USERNAME", "").strip(), os.environ.get("TURN_CREDENTIAL", "").strip()
    co = bool(urls and ten and mk)
    return {"iceServers": [STUN] + ([{"urls": urls, "username": ten, "credential": mk}] if co else []), "coTrungChuyen": co}
