"""Ký và xác minh tham số VNPay (HMAC-SHA512, phiên bản 2.1.0)."""
import hashlib
import hmac
import urllib.parse


class vnpay:
    def __init__(self):
        self.requestData = {}
        self.responseData = {}

    @staticmethod
    def _chuoi_ky(du_lieu: dict, chi_vnp: bool = False) -> str:
        cap = []
        for k, v in sorted(du_lieu.items()):
            if chi_vnp and not str(k).startswith('vnp_'):
                continue
            cap.append(str(k) + '=' + urllib.parse.quote_plus(str(v)))
        return '&'.join(cap)

    def get_mac(self, secret_key, data):
        return hmac.new(secret_key.encode('utf-8'), data.encode('utf-8'), hashlib.sha512).hexdigest()

    def get_payment_url(self, vnpay_payment_url, secret_key):
        chuoi = self._chuoi_ky(self.requestData)
        return vnpay_payment_url + "?" + chuoi + '&vnp_SecureHash=' + self.get_mac(secret_key, chuoi)

    def validate_response(self, secret_key) -> bool:
        """Đúng chỉ khi có vnp_SecureHash và khớp chữ ký tính lại (so sánh thời gian hằng). Không sửa responseData."""
        if not secret_key:
            return False
        nhan = self.responseData.get('vnp_SecureHash')
        if not nhan or not isinstance(nhan, str):
            return False
        du_lieu = {k: v for k, v in self.responseData.items() if k not in ('vnp_SecureHash', 'vnp_SecureHashType')}
        tinh_lai = self.get_mac(secret_key, self._chuoi_ky(du_lieu, chi_vnp=True))
        return hmac.compare_digest(nhan.lower().encode('utf-8'), tinh_lai.encode('utf-8'))
