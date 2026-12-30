from fastapi import APIRouter, Depends
from .auth import router as auth_router
from .cap_cuu_bac_si import router as cap_cuu_bac_si_router
from .hoi_chan_video import router as hoi_chan_video_router
from .hoi_chan import bac_si as hoi_chan_bac_si_router, doi as hoi_chan_doi_router
from .goi_thoai import bac_si as goi_bac_si_router, benh_nhan as goi_benh_nhan_router
from .quen_mat_khau import router as quen_mat_khau_router
from .patient_portal import router as patient_portal_router
from .doctor_portal import router as doctor_portal_router
from .staff_portal import router as staff_portal_router
from .admin_portal import router as admin_portal_router
from .admin_bao_cao import router as admin_bao_cao_router
from .admin_benh_ly import router as admin_benh_ly_router
from .ban_sao import benh_nhan as ban_sao_benh_nhan_router, cong_khai as ban_sao_cong_khai_router
from .quang_cao import benh_nhan as quang_cao_benh_nhan_router, cong_khai as quang_cao_cong_khai_router, quan_tri as quang_cao_quan_tri_router
from .tri_lieu import benh_nhan as tri_lieu_benh_nhan_router, bac_si as tri_lieu_bac_si_router, quan_tri as tri_lieu_quan_tri_router, chung as tri_lieu_chung_router
from .bai_viet import cong_khai as bai_viet_cong_khai_router, quan_tri as bai_viet_quan_tri_router
from .anh_ho_so import quan_tri as anh_quan_tri_router, dang_nhap as anh_dang_nhap_router, cong_khai as anh_cong_khai_router
from .trang_web import quan_tri as trang_web_quan_tri_router, cong_khai as trang_web_cong_khai_router
from .can_lam_sang import bac_si as cls_bac_si_router, nhan_vien as cls_nhan_vien_router, quan_tri as cls_quan_tri_router, benh_nhan as cls_benh_nhan_router
from .chuyen_khoa import bac_si as chuyen_khoa_bac_si_router, benh_nhan as chuyen_khoa_benh_nhan_router
from .passkey import benh_nhan as passkey_benh_nhan_router
from .sepay import benh_nhan as sepay_benh_nhan_router, cong_khai as sepay_cong_khai_router, quan_tri as sepay_quan_tri_router
from .danh_gia import benh_nhan as danh_gia_benh_nhan_router, cong_khai as danh_gia_cong_khai_router, quan_tri as danh_gia_quan_tri_router
from .cap_cuu import benh_nhan as cap_cuu_benh_nhan_router, doi as cap_cuu_doi_router, quan_tri as cap_cuu_quan_tri_router
from .thong_bao_day import router as thong_bao_day_router
from .sinh_hieu import bac_si as sinh_hieu_bac_si_router, quan_tri as sinh_hieu_quan_tri_router
from .giam_sat import benh_nhan as giam_sat_benh_nhan_router, quan_tri as giam_sat_quan_tri_router
from .thong_ke_benh import quan_tri as thong_ke_benh_quan_tri_router, cong_khai as thong_ke_benh_cong_khai_router
from .nhac_hen import quan_tri as nhac_hen_quan_tri_router
from app.core.xac_thuc import yeu_cau_vai_tro

api_router = APIRouter()
api_router.include_router(auth_router, prefix="/auth", tags=["Auth"])
api_router.include_router(hoi_chan_bac_si_router, prefix="/doctor/consult", tags=["Consult Room"])
api_router.include_router(hoi_chan_video_router, prefix="/doctor/consult", tags=["Consult Video"])
api_router.include_router(hoi_chan_doi_router, prefix="/rescue/consult", tags=["Consult Room"])
api_router.include_router(cap_cuu_bac_si_router, prefix="/doctor/emergency", tags=["Doctor Emergency"])
api_router.include_router(goi_bac_si_router, prefix="/doctor/emergency", tags=["SOS Call"])
api_router.include_router(goi_benh_nhan_router, prefix="/patient/emergency", tags=["SOS Call"])
api_router.include_router(quen_mat_khau_router, prefix="/auth", tags=["Auth"])
api_router.include_router(patient_portal_router, prefix="/patient", tags=["Patient Portal"])
api_router.include_router(doctor_portal_router, prefix="/doctor", tags=["Doctor Portal"])
api_router.include_router(cls_bac_si_router, prefix="/doctor", tags=["Doctor CLS"])
api_router.include_router(staff_portal_router, prefix="/staff", tags=["Staff Portal"])
api_router.include_router(cls_nhan_vien_router, prefix="/staff", tags=["Staff CLS"])
# Toàn bộ API quản trị bắt buộc đăng nhập bằng tài khoản ADMIN
api_router.include_router(admin_portal_router, prefix="/admin", tags=["Admin Portal"], dependencies=[Depends(yeu_cau_vai_tro("ADMIN"))])
api_router.include_router(admin_bao_cao_router, prefix="/admin/reports", tags=["Admin Reports"], dependencies=[Depends(yeu_cau_vai_tro("ADMIN"))])
api_router.include_router(admin_benh_ly_router, prefix="/admin/clinical", tags=["Admin Clinical"], dependencies=[Depends(yeu_cau_vai_tro("ADMIN"))])
api_router.include_router(quang_cao_benh_nhan_router, prefix="/patient", tags=["Patient Marketing"])
api_router.include_router(quang_cao_quan_tri_router, prefix="/admin/campaigns", tags=["Admin Campaigns"], dependencies=[Depends(yeu_cau_vai_tro("ADMIN"))])
api_router.include_router(quang_cao_cong_khai_router, prefix="/public", tags=["Public"])
api_router.include_router(ban_sao_benh_nhan_router, prefix="/patient", tags=["Patient Records Email"])
api_router.include_router(ban_sao_cong_khai_router, prefix="/public", tags=["Public"])
api_router.include_router(chuyen_khoa_bac_si_router, prefix="/doctor", tags=["Doctor Referral"])
api_router.include_router(chuyen_khoa_benh_nhan_router, prefix="/patient", tags=["Patient Referral"])
api_router.include_router(passkey_benh_nhan_router, prefix="/patient", tags=["Patient Passkey"])
api_router.include_router(cap_cuu_benh_nhan_router, prefix="/patient/emergency", tags=["Patient Emergency"])
api_router.include_router(sinh_hieu_bac_si_router, prefix="/doctor", tags=["Doctor Vitals"])
api_router.include_router(sinh_hieu_quan_tri_router, prefix="/admin", tags=["Admin Vitals"])
api_router.include_router(giam_sat_benh_nhan_router, prefix="/patient/auto-emergency", tags=["Patient Auto Emergency"])
api_router.include_router(giam_sat_quan_tri_router, prefix="/admin", tags=["Admin Auto Emergency"])
api_router.include_router(thong_ke_benh_quan_tri_router, prefix="/admin/analytics", tags=["Admin Analytics"], dependencies=[Depends(yeu_cau_vai_tro("ADMIN"))])
api_router.include_router(thong_ke_benh_cong_khai_router, prefix="/public", tags=["Public"])
api_router.include_router(nhac_hen_quan_tri_router, prefix="/admin/reminders", tags=["Admin Reminders"], dependencies=[Depends(yeu_cau_vai_tro("ADMIN"))])
api_router.include_router(thong_bao_day_router, prefix="/push", tags=["Push"])
api_router.include_router(cap_cuu_doi_router, prefix="/rescue", tags=["Rescue Team"])
api_router.include_router(cap_cuu_quan_tri_router, prefix="/admin/rescue", tags=["Admin Rescue"], dependencies=[Depends(yeu_cau_vai_tro("ADMIN"))])
api_router.include_router(danh_gia_benh_nhan_router, prefix="/patient", tags=["Patient Reviews"])
api_router.include_router(danh_gia_quan_tri_router, prefix="/admin/reviews", tags=["Admin Reviews"], dependencies=[Depends(yeu_cau_vai_tro("ADMIN"))])
api_router.include_router(cls_quan_tri_router, prefix="/admin", tags=["Admin CLS"], dependencies=[Depends(yeu_cau_vai_tro("ADMIN"))])
api_router.include_router(tri_lieu_quan_tri_router, prefix="/admin/therapy", tags=["Admin Therapy"], dependencies=[Depends(yeu_cau_vai_tro("ADMIN"))])
api_router.include_router(cls_benh_nhan_router, prefix="/patient", tags=["Patient CLS"])
api_router.include_router(tri_lieu_benh_nhan_router, prefix="/patient/therapy", tags=["Patient Therapy"])
api_router.include_router(tri_lieu_bac_si_router, prefix="/doctor/therapy", tags=["Doctor Therapy"])
api_router.include_router(tri_lieu_chung_router, prefix="/therapy", tags=["Therapy"])
api_router.include_router(bai_viet_quan_tri_router, prefix="/admin/bai-viet", tags=["Admin Bai Viet"], dependencies=[Depends(yeu_cau_vai_tro("ADMIN"))])
api_router.include_router(anh_quan_tri_router, prefix="/admin", tags=["Admin Photo"], dependencies=[Depends(yeu_cau_vai_tro("ADMIN"))])
api_router.include_router(trang_web_quan_tri_router, prefix="/admin", tags=["Admin Web Settings"], dependencies=[Depends(yeu_cau_vai_tro("ADMIN"))])
api_router.include_router(anh_dang_nhap_router, tags=["Photo"])
# API công khai, chỉ đọc, không cần đăng nhập
api_router.include_router(bai_viet_cong_khai_router, prefix="/public", tags=["Public"])
api_router.include_router(danh_gia_cong_khai_router, prefix="/public", tags=["Public"])
api_router.include_router(sepay_cong_khai_router, prefix="/public", tags=["Public"])
api_router.include_router(sepay_benh_nhan_router, prefix="/patient", tags=["Patient Portal"])
api_router.include_router(sepay_quan_tri_router, prefix="/admin", tags=["Admin Portal"], dependencies=[Depends(yeu_cau_vai_tro("ADMIN"))])
api_router.include_router(anh_cong_khai_router, prefix="/public", tags=["Public"])
api_router.include_router(trang_web_cong_khai_router, prefix="/public", tags=["Public"])
