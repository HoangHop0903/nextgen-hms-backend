"""Xác thực bằng Face ID / vân tay (passkey, WebAuthn) cho bệnh nhân. KHUYẾN KHÍCH, không bắt buộc.

Máy chủ chỉ lưu khóa CÔNG KHAI và chỉ biết "thiết bị này đã được mở khóa bằng sinh trắc"; không nhận, không lưu khuôn mặt hay vân tay.
Quy trình: đăng ký (một lần mỗi thiết bị): options -> trình duyệt tạo khóa -> verify. Dùng: options -> trình duyệt ký -> verify
nhận mã xác thực 30 phút -> gửi kèm khi bắt đầu buổi tập (POST /patient/therapy/sessions, trường XacThucToken)."""
import datetime
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from webauthn import (generate_authentication_options, generate_registration_options, options_to_json, verify_authentication_response,
                      verify_registration_response)
from webauthn.helpers.exceptions import InvalidAuthenticationResponse, InvalidRegistrationResponse
from webauthn.helpers.structs import (AuthenticatorAttachment, AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor, ResidentKeyRequirement,
                                      UserVerificationRequirement)

import json

from app.api.v1.patient_portal import get_current_patient
from app.core import passkey as pk
from app.core.database import get_db
from app.core.gioi_han import GioiHan
from app.core.tien_ich import bay_gio_vn, tao_ma
from app.models.models import BenhNhan, TaiKhoan
from app.models.xac_thuc import KhoaXacThuc

benh_nhan = APIRouter()
GIOI_HAN = GioiHan(toi_da=20, cua_so_giay=10 * 60)   # đếm riêng theo (thao tác, tài khoản): chống thử dồn dập


def _gioi_han(thao_tac: str, ma_tk: str):
    k = thao_tac + ":" + ma_tk
    GIOI_HAN.chan_neu_vuot(k); GIOI_HAN.ghi(k)


def _khoa_cua_toi(db: Session, ma_tk: str):
    return db.query(KhoaXacThuc).filter(KhoaXacThuc.MaTaiKhoan == ma_tk, KhoaXacThuc.DaThuHoi.is_(False)).order_by(KhoaXacThuc.NgayTao).all()


def _dong(k: KhoaXacThuc) -> dict:
    return {"MaKhoa": k.MaKhoa, "TenThietBi": k.TenThietBi, "NgayTao": k.NgayTao, "LanDungCuoi": k.LanDungCuoi}


@benh_nhan.get("/passkey")
def ds_khoa(bn: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    """Các thiết bị đã đăng ký xác thực của chính bệnh nhân (không lộ khóa)."""
    return [_dong(k) for k in _khoa_cua_toi(db, bn.MaTaiKhoan)]


@benh_nhan.post("/passkey/register/options")
def dang_ky_tuy_chon(request: Request, bn: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    _gioi_han("dang_ky_tuy_chon", bn.MaTaiKhoan)
    origin, rp_id = pk.origin_hop_le(request)
    co = _khoa_cua_toi(db, bn.MaTaiKhoan)
    if len(co) >= pk.TOI_DA_KHOA_MOI_TAI_KHOAN:
        raise HTTPException(status_code=409, detail="Đã đăng ký tối đa %d thiết bị. Hãy gỡ bớt một thiết bị cũ." % pk.TOI_DA_KHOA_MOI_TAI_KHOAN)
    tk = db.get(TaiKhoan, bn.MaTaiKhoan)
    ch = pk.tao_challenge()
    opts = generate_registration_options(
        rp_id=rp_id, rp_name="NextGen HMS", user_id=bn.MaTaiKhoan.encode(), user_name=tk.TenDangNhap, user_display_name=bn.HoTen, challenge=ch,
        authenticator_selection=AuthenticatorSelectionCriteria(authenticator_attachment=AuthenticatorAttachment.PLATFORM,
                                                               resident_key=ResidentKeyRequirement.PREFERRED, user_verification=UserVerificationRequirement.REQUIRED),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=pk.tu_b64(k.IdThongTin)) for k in co])
    return {"options": json.loads(options_to_json(opts)), "token": pk.ky_challenge(bn.MaTaiKhoan, "reg", ch, origin, rp_id)}


class DangKyReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=10, max_length=2000)
    credential: Dict[str, Any]
    TenThietBi: Optional[str] = Field(default=None, max_length=60)


@benh_nhan.post("/passkey/register/verify")
def dang_ky_xac_minh(req: DangKyReq, request: Request, bn: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    _gioi_han("dang_ky_xac_minh", bn.MaTaiKhoan)
    origin, _ = pk.origin_hop_le(request)
    ch, rp_id = pk.doc_challenge(req.token, bn.MaTaiKhoan, "reg", origin)
    db.query(TaiKhoan).filter(TaiKhoan.MaTaiKhoan == bn.MaTaiKhoan).with_for_update().first()   # khóa dòng tài khoản: hai đăng ký đồng thời chạy tuần tự, không vượt giới hạn thiết bị
    if len(_khoa_cua_toi(db, bn.MaTaiKhoan)) >= pk.TOI_DA_KHOA_MOI_TAI_KHOAN:
        raise HTTPException(status_code=409, detail="Đã đăng ký tối đa %d thiết bị" % pk.TOI_DA_KHOA_MOI_TAI_KHOAN)
    try:
        kq = verify_registration_response(credential=req.credential, expected_challenge=ch, expected_rp_id=rp_id, expected_origin=origin, require_user_verification=True)
    except (InvalidRegistrationResponse, ValueError, KeyError, TypeError):
        raise HTTPException(status_code=400, detail="Không xác minh được thiết bị. Hãy thử lại và dùng Face ID/vân tay khi được hỏi.")
    id_tt = pk.b64(kq.credential_id)
    if db.query(KhoaXacThuc.MaKhoa).filter(KhoaXacThuc.IdThongTin == id_tt).first():
        raise HTTPException(status_code=409, detail="Thiết bị này đã được đăng ký")
    ten = " ".join((req.TenThietBi or "").split()) or "Thiết bị của tôi"
    k = KhoaXacThuc(MaKhoa=tao_ma("KX"), MaTaiKhoan=bn.MaTaiKhoan, IdThongTin=id_tt, KhoaCongKhai=pk.b64(kq.credential_public_key), SoLanKy=int(kq.sign_count or 0),
                    RpId=rp_id, TenThietBi=ten[:60], NgayTao=bay_gio_vn())
    db.add(k)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Thiết bị này đã được đăng ký")
    return {"message": "Đã đăng ký thiết bị", **_dong(k)}


@benh_nhan.post("/passkey/auth/options")
def xac_thuc_tuy_chon(request: Request, bn: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    _gioi_han("xac_thuc_tuy_chon", bn.MaTaiKhoan)
    origin, rp_id = pk.origin_hop_le(request)
    co = [k for k in _khoa_cua_toi(db, bn.MaTaiKhoan) if k.RpId == rp_id]
    if not co:
        raise HTTPException(status_code=404, detail="Bạn chưa đăng ký Face ID/vân tay trên trang này")
    ch = pk.tao_challenge()
    opts = generate_authentication_options(rp_id=rp_id, challenge=ch, allow_credentials=[PublicKeyCredentialDescriptor(id=pk.tu_b64(k.IdThongTin)) for k in co],
                                           user_verification=UserVerificationRequirement.REQUIRED)
    return {"options": json.loads(options_to_json(opts)), "token": pk.ky_challenge(bn.MaTaiKhoan, "auth", ch, origin, rp_id)}


class XacThucReq(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=10, max_length=2000)
    credential: Dict[str, Any]


@benh_nhan.post("/passkey/auth/verify")
def xac_thuc_xac_minh(req: XacThucReq, request: Request, bn: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    _gioi_han("xac_thuc_xac_minh", bn.MaTaiKhoan)
    origin, _ = pk.origin_hop_le(request)
    ch, rp_id = pk.doc_challenge(req.token, bn.MaTaiKhoan, "auth", origin)
    id_tt = req.credential.get("id") if isinstance(req.credential, dict) else None
    k = db.query(KhoaXacThuc).filter(KhoaXacThuc.IdThongTin == id_tt, KhoaXacThuc.MaTaiKhoan == bn.MaTaiKhoan, KhoaXacThuc.DaThuHoi.is_(False),
                                     KhoaXacThuc.RpId == rp_id).with_for_update().first() if isinstance(id_tt, str) else None
    if k is None:
        raise HTTPException(status_code=400, detail="Thiết bị này chưa được đăng ký cho tài khoản của bạn")
    try:
        kq = verify_authentication_response(credential=req.credential, expected_challenge=ch, expected_rp_id=rp_id, expected_origin=origin,
                                            credential_public_key=pk.tu_b64(k.KhoaCongKhai), credential_current_sign_count=int(k.SoLanKy or 0), require_user_verification=True)
    except (InvalidAuthenticationResponse, ValueError, KeyError, TypeError):
        raise HTTPException(status_code=400, detail="Xác thực không thành công. Hãy thử lại bằng Face ID/vân tay.")
    k.SoLanKy = int(kq.new_sign_count or 0)
    k.LanDungCuoi = bay_gio_vn()
    db.commit()
    return {"message": "Đã xác thực", "XacThucToken": pk.ky_xac_thuc(bn.MaTaiKhoan), "HieuLucPhut": pk.HAN_XAC_THUC_PHUT}


@benh_nhan.delete("/passkey/{ma_khoa}")
def go_khoa(ma_khoa: str, bn: BenhNhan = Depends(get_current_patient), db: Session = Depends(get_db)):
    k = db.get(KhoaXacThuc, ma_khoa)
    if not k or k.MaTaiKhoan != bn.MaTaiKhoan or k.DaThuHoi:
        raise HTTPException(status_code=404, detail="Không tìm thấy thiết bị")
    k.DaThuHoi = True
    db.commit()
    return {"message": "Đã gỡ thiết bị", "MaKhoa": k.MaKhoa}
