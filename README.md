# Key Giveaway Site

## Run locally
pip install -r requirements.txt
ADMIN_PASSWORD=yourpassword python app.py
Open http://127.0.0.1:5000 (customer) and http://127.0.0.1:5000/admin (admin).

## Deploy
Set environment variables: ADMIN_PASSWORD (required), SECRET_KEY (a long random string).
Run with: gunicorn app:app

## Rules
- Each device (browser cookie) can claim only ONE key, ever, across all products.
- Keys are handed out in order (oldest first).
- Admin can reset a single device or all devices from /admin.
