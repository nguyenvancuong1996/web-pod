# POD Atelier - Django POD E-commerce

Tài liệu tổng quan source code và hướng dẫn chạy dự án local.

## 1) Tổng quan

Đây là dự án website bán hàng Print-on-Demand (POD) dùng Django, có:
- Catalog sản phẩm + biến thể (Size/Color)
- Giỏ hàng, checkout, order timeline
- Thanh toán Stripe (kèm chế độ fake payment cho local)
- Fulfillment queue/history để gửi đơn sang xưởng (Printful/Printify)
- Auth: đăng ký/login, OTP email, profile, sessions, wishlist, review

## 2) Tech stack

- Backend: Django 5.1.x
- Database: PostgreSQL
- Cache/Broker: Redis
- Async jobs: Celery + Celery Beat
- Admin UI: django-unfold
- Frontend: Django Templates + HTMX + Tailwind
- Payments: Stripe
- POD providers: Printful / Printify

## 3) Cấu trúc source chính

- `core/`: settings, urls, middleware, celery config
- `products/`: models sản phẩm, biến thể, review, wishlist, catalog/detail views
- `cart/`: session cart, checkout submit, shipping quote
- `orders/`: order models, webhook, tasks fulfillment, admin order/fulfillment queue
- `customer_auth/`: register/login/OTP/profile/password/sessions
- `services/`: `stripe_service.py`, `pod_service.py`
- `templates/`: giao diện user + admin custom pages
- `scripts/`: script start/stop local

## 4) Chạy source code nhanh (local)

### Cách bạn yêu cầu

```bash
cd /Users/mrnguyen/Downloads/web-pod-python
./scripts/start_django.sh
```

Script này sẽ:
1. Kiểm tra `.venv/bin/python`
2. Chạy `python manage.py check`
3. Start server tại `0.0.0.0:8000 --noreload`

### Stop server

```bash
cd /Users/mrnguyen/Downloads/web-pod-python
./scripts/stop_django.sh
```

## 5) Setup lần đầu (nếu chưa có môi trường)

```bash
cd /Users/mrnguyen/Downloads/web-pod-python
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Sau đó sửa `.env` (bắt buộc đúng DB/Redis), rồi chạy:

```bash
python manage.py migrate
python manage.py create_temp_admin
./scripts/start_django.sh
```

## 6) Chạy hạ tầng PostgreSQL + Redis

### Bằng Docker Compose

```bash
cd /Users/mrnguyen/Downloads/web-pod-python
docker compose up -d db redis
```

Nếu muốn chạy full stack docker (web + worker + beat):

```bash
docker compose up --build
```

## 7) Celery worker / beat (khi chạy local non-docker)

```bash
cd /Users/mrnguyen/Downloads/web-pod-python
source .venv/bin/activate
celery -A core worker -l info -Q default,fulfillment
```

```bash
cd /Users/mrnguyen/Downloads/web-pod-python
source .venv/bin/activate
celery -A core beat -l info
```

## 8) Admin và fulfillment

### Admin tạm (dev)

Tạo/reset bằng command:

```bash
python manage.py create_temp_admin
```

### Màn hình admin quan trọng

- Orders: `/admin/orders/order/`
- Fulfillment Queue: `/admin/orders/order/fulfillment-queue/`
- Fulfillment History: `/admin/orders/order/fulfillment-history/`
- Fulfillment Settings: `/admin/orders/fulfillmentsetting/`

## 9) Luồng fulfillment hiện tại

1. Order thanh toán thành công -> trạng thái `PAID`
2. Vào `Fulfillment Queue` để queue gửi xưởng (hoặc auto submit nếu bật trong setting)
3. Celery task gọi provider API (`services/pod_service.py`)
4. Order chuyển `FULFILLING` -> đồng bộ định kỳ -> `SHIPPED`/`DELIVERED`
5. Lịch sử theo dõi tại `Fulfillment History`

## 10) Biến môi trường quan trọng

- `DATABASE_URL` (PostgreSQL only)
- `REDIS_URL`
- `DJANGO_SECRET_KEY`, `DEBUG`, `APP_ENV`
- Stripe: `STRIPE_PUBLISHABLE_KEY`, `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`
- Local fake payment: `ENABLE_LOCAL_FAKE_PAYMENT=True` (chỉ local/dev)
- Fulfillment: `POD_PROVIDER`, `PRINTFUL_*`, `PRINTIFY_*`

## 11) Troubleshooting nhanh

### UI bị “mất style”
- Kiểm tra internet/CDN (Tailwind/Fonts).
- Hard refresh: `Cmd + Shift + R`.

### Không connect DB
- Kiểm tra Postgres đã chạy chưa (`docker compose ps`).
- Kiểm tra `DATABASE_URL` trong `.env`.

### Không vào được Redis
- Kiểm tra Redis chạy và `REDIS_URL` đúng.

### Stripe báo thiếu API key
- Local offline: bật `ENABLE_LOCAL_FAKE_PAYMENT=True`.
- Prod/test stripe: cấu hình đầy đủ secret key + webhook secret.

---

Nếu cần, có thể tách thêm `README-DEPLOY.md` cho hướng dẫn deploy production (VPS/Render/GCP) riêng.
