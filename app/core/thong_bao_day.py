"""Thông báo đẩy Web Push (RFC 8030 + VAPID RFC 8292 + mã hóa nội dung aes128gcm RFC 8291), chỉ dùng thư viện đã có (cryptography, PyJWT, requests).

Biến môi trường: VAPID_PRIVATE_KEY (32 byte, base64url, BÍ MẬT), VAPID_PUBLIC_KEY (65 byte, base64url), VAPID_SUBJECT (mailto: hoặc https:, mặc định lấy từ MAIL_USER).
Không cấu hình thì mọi hàm gửi im lặng không làm gì. Gửi thư báo lỗi KHÔNG BAO GIỜ làm hỏng nghiệp vụ: lỗi chỉ ghi nhật ký.
Nội dung thông báo hiện trên màn hình khóa nên KHÔNG đưa tên, SĐT hay bệnh lý của bệnh nhân vào.
Gửi sau khi giao dịch cơ sở dữ liệu ĐÃ commit: hàm xep_hang() chỉ xếp hàng vào session.info, sự kiện after_commit mới gửi thật."""
import base64
import json
import logging
import os
import re
import struct
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

import jwt
import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import event
from sqlalchemy.orm import Session

log = logging.getLogger("thong_bao_day")
HOST_DUOC_PHEP = ("fcm.googleapis.com", "updates.push.services.mozilla.com", "push.services.mozilla.com", "web.push.apple.com")
HAU_TO_DUOC_PHEP = (".push.apple.com", ".notify.windows.com")           # máy chủ đẩy của Apple (web.push.apple.com, ...) và Microsoft
KICH_THUOC_TOI_DA = 3000                                                 # byte nội dung trước mã hóa (bản ghi 4096 byte)
HAN_GIAY = 60                                                            # TTL: thông báo cũ hơn ngần này giây thì máy chủ đẩy bỏ đi (ca SOS không nên báo muộn)


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def b64u_giai(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def endpoint_hop_le(url: str) -> bool:   # chống SSRF: chỉ máy chủ đẩy của hãng trình duyệt; đăng ký chuyển tài khoản theo endpoint là bí mật của thiết bị (chấp nhận rủi ro thấp)
    """Chỉ nhận địa chỉ máy chủ đẩy của các hãng trình duyệt lớn (chống để người dùng bắt máy chủ gọi tới địa chỉ nội bộ / tùy ý)."""
    if not isinstance(url, str) or not url or len(url) > 500 or any(ord(c) < 33 or ord(c) > 126 for c in url):
        return False
    try:
        u = urllib.parse.urlsplit(url)
        host, cong = (u.hostname or "").lower(), u.port
    except ValueError:
        return False
    if os.environ.get("PUSH_THU_NGHIEM") == "1" and u.scheme == "http" and host == "127.0.0.1":     # chỉ bật trên máy thử cục bộ
        return True
    if u.username or u.password or u.fragment or not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)*", host) or u.netloc.lower() not in (host, host + ":443", host + ":80"):   # tên máy chỉ gồm chữ thường, số, chấm, gạch ngang: chặn "\\", "%", ";", "@" (trình phân tích của requests hiểu khác urlsplit)
        return False
    try:
        from urllib3.util import parse_url
        p3 = parse_url(url)
        if (p3.host or "").lower() != host:                      # hai bộ phân tích phải thấy CÙNG một máy chủ
            return False
    except Exception:
        return False
    if u.scheme != "https" or cong not in (None, 443):
        return False
    return host in HOST_DUOC_PHEP or any(host.endswith(h) for h in HAU_TO_DUOC_PHEP)


def khoa_hop_le(p256dh: str, auth: str) -> bool:
    try:
        p, a = b64u_giai(p256dh), b64u_giai(auth)
        if len(p) != 65 or p[0] != 4 or len(a) != 16:
            return False
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), p)
        return True
    except Exception:
        return False


def ma_hoa(du_lieu: bytes, ua_public: bytes, auth: bytes, as_private: Optional[ec.EllipticCurvePrivateKey] = None, salt: Optional[bytes] = None) -> bytes:
    """Mã hóa nội dung theo RFC 8291 (aes128gcm). as_private và salt chỉ truyền khi kiểm bằng vector của RFC."""
    if len(du_lieu) > KICH_THUOC_TOI_DA:
        raise ValueError("Nội dung thông báo quá dài")
    as_private = as_private or ec.generate_private_key(ec.SECP256R1())
    as_public = as_private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    ecdh = as_private.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public))
    ikm = HKDF(hashes.SHA256(), 32, auth, b"WebPush: info\x00" + ua_public + as_public).derive(ecdh)
    salt = salt or os.urandom(16)
    cek = HKDF(hashes.SHA256(), 16, salt, b"Content-Encoding: aes128gcm\x00").derive(ikm)
    nonce = HKDF(hashes.SHA256(), 12, salt, b"Content-Encoding: nonce\x00").derive(ikm)
    return salt + struct.pack(">IB", 4096, len(as_public)) + as_public + AESGCM(cek).encrypt(nonce, du_lieu + b"\x02", None)


def cau_hinh():
    """(khóa riêng, khóa công khai base64url, subject) hoặc None nếu chưa cấu hình / khóa sai."""
    rieng, cong = os.environ.get("VAPID_PRIVATE_KEY", "").strip(), os.environ.get("VAPID_PUBLIC_KEY", "").strip()
    if not rieng or not cong:
        return None
    try:
        k = ec.derive_private_key(int.from_bytes(b64u_giai(rieng), "big"), ec.SECP256R1())
        pub = k.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        if b64u(pub) != cong:
            log.error("VAPID_PUBLIC_KEY không khớp VAPID_PRIVATE_KEY")
            return None
    except Exception:
        log.error("VAPID_PRIVATE_KEY không hợp lệ")
        return None
    chu_de = os.environ.get("VAPID_SUBJECT", "").strip()
    if not chu_de:
        mail = os.environ.get("MAIL_USER", "").strip()
        chu_de = "mailto:" + mail if mail else os.environ.get("PUBLIC_BASE_URL", "https://nextgen-hms-api.vercel.app").strip()
    return k, cong, chu_de


def khoa_cong_khai() -> Optional[str]:
    c = cau_hinh()
    return c[1] if c else None


def _gui_mot(cfg, endpoint: str, p256dh: str, auth: str, noi_dung: bytes) -> str:
    """Trả 'ok', 'het' (đăng ký không còn hiệu lực: nên xóa) hoặc 'loi'."""
    k, cong, chu_de = cfg
    u = urllib.parse.urlsplit(endpoint)
    token = jwt.encode({"aud": "%s://%s" % (u.scheme, u.netloc), "exp": int(time.time()) + 12 * 3600, "sub": chu_de}, k, algorithm="ES256")
    if isinstance(token, bytes):
        token = token.decode()
    body = ma_hoa(noi_dung, b64u_giai(p256dh), b64u_giai(auth))
    r = requests.post(endpoint, data=body, timeout=4, allow_redirects=False, headers={
        "Authorization": "vapid t=%s, k=%s" % (token, cong), "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
        "TTL": str(HAN_GIAY), "Urgency": "high"})
    if r.status_code in (200, 201, 202):
        return "ok"
    if r.status_code in (404, 410):
        return "het"
    log.warning("máy chủ đẩy trả %s", r.status_code)
    return "loi"


def gui_ngay(ds: list) -> dict:
    """ds: danh sách (ma_dang_ky, endpoint, p256dh, auth, noi_dung dict). Trả {'ok': n, 'het': [mã], 'loi': n}. Không bao giờ ném lỗi."""
    kq = {"ok": 0, "het": [], "loi": 0}
    cfg = cau_hinh()
    if not cfg or not ds:
        return kq

    def mot(x):
        try:
            if not endpoint_hop_le(x[1]):
                return x[0], "het"
            return x[0], _gui_mot(cfg, x[1], x[2], x[3], json.dumps(x[4], ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        except Exception as e:                                           # lỗi mạng, khóa hỏng...: chỉ ghi nhật ký
            log.warning("gửi thông báo đẩy lỗi: %s", type(e).__name__)
            return x[0], "loi"
    with ThreadPoolExecutor(max_workers=min(5, len(ds))) as ex:
        for ma, t in ex.map(mot, ds):
            if t == "ok":
                kq["ok"] += 1
            elif t == "het":
                kq["het"].append(ma)
            else:
                kq["loi"] += 1
    return kq


def xep_hang(db: Session, ma_tai_khoan: str, noi_dung: dict) -> None:
    """Xếp một thông báo cho mọi thiết bị của tài khoản; gửi thật SAU khi giao dịch commit. Nội dung: {t: tiêu đề, n: nội dung, u: đường dẫn mở khi bấm, g: nhãn gộp, r: giữ trên màn hình}."""
    if cau_hinh() is None:
        return
    from app.models.cap_cuu import DangKyDay
    for s in db.query(DangKyDay).filter(DangKyDay.MaTaiKhoan == ma_tai_khoan).all():
        db.info.setdefault("day", []).append((s.MaDangKy, s.Endpoint, s.P256dh, s.Auth, noi_dung))


@event.listens_for(Session, "after_commit")
def _sau_commit(session):
    ds = session.info.pop("day", None)
    if not ds:
        return
    kq = gui_ngay(ds)
    if kq["het"]:
        try:
            from app.core.database import SessionLocal
            from app.models.cap_cuu import DangKyDay
            s2 = SessionLocal()
            try:
                s2.query(DangKyDay).filter(DangKyDay.MaDangKy.in_(kq["het"])).delete(synchronize_session=False)
                s2.commit()
            finally:
                s2.close()
        except Exception as e:
            log.warning("không xóa được đăng ký hết hạn: %s", type(e).__name__)


@event.listens_for(Session, "after_rollback")
def _sau_rollback(session):
    session.info.pop("day", None)
