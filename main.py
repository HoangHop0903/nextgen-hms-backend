import logging
import os
from contextlib import asynccontextmanager

from fastapi.exceptions import RequestValidationError
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.api.v1 import api_router
from app.api.v1.auth import THU_MUC_ANH
from app.core.database import SessionLocal
from app.core.security import MAT_KHAU_KHOA, get_password_hash, mat_khau_hop_le
from app.core.xac_thuc import tai_khoan_tu_token
from app.models.models import TaiKhoan

log = logging.getLogger("nextgen")

DEV_ORIGINS = "http://localhost:3000,http://127.0.0.1:3000,http://localhost:8080,http://127.0.0.1:8080,http://localhost:5500,http://127.0.0.1:5500"
GIOI_HAN_BODY_ANH = 3 * 1024 * 1024  # chặn sớm yêu cầu tải ảnh quá lớn theo Content-Length (ảnh tối đa 2MB, cộng phần đóng gói)


def danh_sach_origin() -> list:
    """CORS_ORIGINS: các địa chỉ giao diện được phép, cách nhau bằng dấu phẩy. Bỏ qua '*' vì không được dùng cùng credentials."""
    ds = [o.strip().rstrip("/") for o in (os.environ.get("CORS_ORIGINS") or DEV_ORIGINS).split(",")]
    return [o for o in ds if o and o != "*"]


def bootstrap_admin():
    """Chỉ đặt mật khẩu admin khi có ADMIN_BOOTSTRAP_PASSWORD: tạo tài khoản 'admin' nếu chưa có, hoặc gán mật khẩu cho admin
    đang ở trạng thái khóa ('!' của dữ liệu mẫu). Không bao giờ ghi đè mật khẩu đã dùng được."""
    mat_khau = os.environ.get("ADMIN_BOOTSTRAP_PASSWORD")
    if not mat_khau:
        return
    if not mat_khau_hop_le(mat_khau):
        log.warning("ADMIN_BOOTSTRAP_PASSWORD không hợp lệ (cần 8 đến 72 byte), bỏ qua")
        return
    db = SessionLocal()
    try:
        admin = db.query(TaiKhoan).filter(TaiKhoan.TenDangNhap == "admin").first()
        if admin is None:
            db.add(TaiKhoan(MaTaiKhoan="TKADMIN", TenDangNhap="admin", MatKhau=get_password_hash(mat_khau), Email=None, VaiTro="ADMIN", TrangThai=True))
            db.commit()
        elif admin.VaiTro == "ADMIN" and admin.MatKhau in MAT_KHAU_KHOA:
            admin.MatKhau = get_password_hash(mat_khau)
            db.commit()
    finally:
        db.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Backend KHÔNG tự tạo/sửa bảng: lược đồ do ThietKeCSDL/sql/01_erd_v2_schema.sql, 02_erd_v2_rules.sql, 03_bai_viet.sql quản lý.
    try:
        bootstrap_admin()
    except Exception:
        log.exception("Không khởi tạo được tài khoản admin")
    yield


app = FastAPI(title="NextGen HMS API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=danh_sach_origin(),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
    expose_headers=["X-Tong-So", "X-Trang", "X-So-Dong"],
)


@app.middleware("http")
async def chan_anh_qua_lon(request: Request, call_next):
    anh_bs = request.method == "POST" and ("/admin/doctor-photo/" in request.url.path or "/admin/photo/" in request.url.path or "/admin/trang-anh/" in request.url.path)   # ảnh bác sĩ đã được trình duyệt thu nhỏ: chặn sớm trên 1 MB
    if request.method == "POST" and (request.url.path.endswith("/auth/upload-avatar") or anh_bs):
        try:
            if int(request.headers.get("content-length", "0")) > (1_000_000 if anh_bs else GIOI_HAN_BODY_ANH):
                return JSONResponse(status_code=413, content={"detail": "Ảnh quá lớn" + (" (quá lớn sau khi thu nhỏ)" if anh_bs else " (tối đa 2MB)")})
        except ValueError:
            return JSONResponse(status_code=400, content={"detail": "Content-Length không hợp lệ"})
    return await call_next(request)


def _la_noi_bo(request: Request) -> bool:
    """Người gọi là ADMIN/NHANVIEN hợp lệ (xác thực lại bằng token, phiên riêng vì phiên của yêu cầu đã lỗi)."""
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        return False
    db = SessionLocal()
    try:
        return (tai_khoan_tu_token(auth[7:].strip(), db).VaiTro or "").strip().upper() in ("ADMIN", "NHANVIEN")
    except Exception:
        return False
    finally:
        db.close()


@app.exception_handler(RequestValidationError)
async def loi_dau_vao(request: Request, exc: RequestValidationError):
    """422 gọn: bỏ 'input'/'ctx' (có thể chứa NaN/Infinity làm hỏng việc trả JSON và lặp lại dữ liệu người dùng gửi)."""
    chi_tiet = [{"loc": list(e.get("loc", [])), "msg": str(e.get("msg", "")), "type": e.get("type", "")} for e in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": chi_tiet})


@app.exception_handler(DBAPIError)
async def loi_co_so_du_lieu(request: Request, exc: DBAPIError):
    """Quy tắc nghiệp vụ của CSDL (trigger RAISE 'RB-xx: ...') trả 409 kèm lý do; vi phạm ràng buộc khác trả 409 chung; còn lại 500 không lộ chi tiết."""
    diag = getattr(getattr(exc, "orig", None), "diag", None)
    thong_bao = (getattr(diag, "message_primary", None) or "")
    if thong_bao.startswith("RB-"):
        # Mã quy tắc nội bộ và nội dung (có thể kèm giá) chỉ cho quản trị/nhân viên xem; người khác chỉ nhận thông báo chung.
        if _la_noi_bo(request):
            return JSONResponse(status_code=409, content={"detail": thong_bao})
        return JSONResponse(status_code=409, content={"detail": "Thao tác không hợp lệ"})
    if isinstance(exc, IntegrityError):
        return JSONResponse(status_code=409, content={"detail": "Dữ liệu bị trùng hoặc vi phạm ràng buộc của cơ sở dữ liệu"})
    log.error("Lỗi cơ sở dữ liệu: %s", exc.__class__.__name__)
    return JSONResponse(status_code=500, content={"detail": "Lỗi cơ sở dữ liệu"})


os.makedirs(THU_MUC_ANH, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=THU_MUC_ANH), name="uploads")

app.include_router(api_router, prefix="/api/v1")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/")
def root():
    return {"message": "NextGen HMS API"}
