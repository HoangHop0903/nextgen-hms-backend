# Image chạy backend NextGen HMS trên mọi nền tảng dùng Docker (Hugging Face Spaces, Koyeb, Railway, Fly.io...).
# Cổng lấy từ biến PORT của nền tảng, mặc định 7860 (cổng của Hugging Face Spaces).
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN useradd -m -u 1000 app
WORKDIR /home/app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --chown=app:app . .
USER app
ENV UPLOAD_DIR=/tmp/uploads TRUST_PROXY=1
EXPOSE 7860
CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-7860}"]
