from fastapi import APIRouter, Depends
from .auth import router as auth_router
from .patient_portal import router as patient_portal_router
from .doctor_portal import router as doctor_portal_router
from .staff_portal import router as staff_portal_router
from .admin_portal import router as admin_portal_router
from .bai_viet import cong_khai as bai_viet_cong_khai_router, quan_tri as bai_viet_quan_tri_router
from app.core.xac_thuc import yeu_cau_vai_tro

api_router = APIRouter()
api_router.include_router(auth_router, prefix="/auth", tags=["Auth"])
api_router.include_router(patient_portal_router, prefix="/patient", tags=["Patient Portal"])
api_router.include_router(doctor_portal_router, prefix="/doctor", tags=["Doctor Portal"])
api_router.include_router(staff_portal_router, prefix="/staff", tags=["Staff Portal"])
# Toàn bộ API quản trị bắt buộc đăng nhập bằng tài khoản ADMIN
api_router.include_router(admin_portal_router, prefix="/admin", tags=["Admin Portal"], dependencies=[Depends(yeu_cau_vai_tro("ADMIN"))])
api_router.include_router(bai_viet_quan_tri_router, prefix="/admin/bai-viet", tags=["Admin Bai Viet"], dependencies=[Depends(yeu_cau_vai_tro("ADMIN"))])
# API công khai, chỉ đọc, không cần đăng nhập
api_router.include_router(bai_viet_cong_khai_router, prefix="/public", tags=["Public"])
