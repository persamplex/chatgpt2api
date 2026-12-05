# اجرای ChatGPT-Web2API روی VPS لینوکس

این سرویس با Python 3.12 به بالا و Chrome یا Chromium روی سرور اجرا می‌شود. systemd آن را بعد از بوت بالا می‌آورد و در صورت خروج با خطا دوباره اجرا می‌کند. پروفایل مرورگر در `/var/lib/chatgpt-web2api/chrome-profile` می‌ماند. API روی `127.0.0.1:8080` و CDP روی loopback سرور است.

هر کلید API به **همان حساب و نشست مرورگر** دسترسی می‌دهد. درخواست‌ها ممکن است زمینهٔ گفتگو را با درخواست قبلی به اشتراک بگذارند، و مسیر پروژه‌ها به پروژه‌های همان حساب دسترسی دارد. کلید را فقط به ایجنت‌های مورد اعتماد بدهید.

## نصب روی Ubuntu 24.04

Python و ابزارهای لازم را نصب کنید. Chrome را از بستهٔ رسمی Google برای Ubuntu amd64 نصب کنید یا اگر مرورگر سازگار دیگری نصب دارید، مسیرش را با `W2A_CHROME_PATH` تنظیم کنید. در مثال‌ها مسیر مرورگر `/usr/bin/google-chrome` است.

```bash
sudo apt update
sudo apt install git python3 python3-venv openssl xauth curl
git clone https://github.com/persamplex/chatgpt2api.git
cd chatgpt2api
sudo useradd --system --user-group --home-dir /var/lib/chatgpt-web2api \
  --shell /usr/sbin/nologin chatgpt-web2api
sudo install -d -o chatgpt-web2api -g chatgpt-web2api -m 0700 /var/lib/chatgpt-web2api
sudo install -d -m 0755 /opt/chatgpt-web2api
sudo python3 -m venv /opt/chatgpt-web2api/venv
sudo /opt/chatgpt-web2api/venv/bin/python -m pip install .
sudo install -m 0644 deploy/chatgpt-web2api.service /etc/systemd/system/
sudo install -m 0600 deploy/chatgpt-web2api.env.example /etc/chatgpt-web2api.env
openssl rand -hex 32
sudoedit /etc/chatgpt-web2api.env
sudo systemctl daemon-reload
```

خروجی OpenSSL را روبه‌روی `W2A_API_KEYS=` قرار دهید. نمونهٔ env را فقط برای نصب اولیه کپی کنید تا کلید قبلی در زمان به‌روزرسانی جایگزین نشود.

## ورود اولیه به Chrome

روی کامپیوتر خودتان X server را فعال کنید. در Linux معمولاً X11 یا Xwayland در دسترس است. در صورت استفاده از macOS یا Windows، به X server محلی نیاز دارید. در SSH سرور باید X11 forwarding فعال باشد.

از پوشهٔ محلی خودتان با `ssh -Y admin@SERVER` وصل شوید. روی سرور دستورهای زیر را اجرا کنید. اگر مرورگر شما مسیر دیگری دارد، همان مسیر را در این مرحله و در env سرویس استفاده کنید.

```bash
sudo systemctl stop chatgpt-web2api
test -n "$DISPLAY"
xauth nlist "$DISPLAY" | sudo -u chatgpt-web2api -H xauth nmerge -
sudo -u chatgpt-web2api -H env DISPLAY="$DISPLAY" /usr/bin/google-chrome \
  --user-data-dir=/var/lib/chatgpt-web2api/chrome-profile \
  https://chatgpt.com
```

در پنجرهٔ Chrome وارد حساب شوید، مطمئن شوید ChatGPT باز می‌شود و مرورگر را کامل ببندید. اگر نشست حساب منقضی شد همین مرحله را تکرار کنید. از یک حساب سیستمی اختصاصی و پروفایل مجزا استفاده کنید.

```bash
sudo systemctl enable --now chatgpt-web2api
sudo journalctl -u chatgpt-web2api -n 50 --no-pager
```

## اتصال ایجنت

روی همان VPS، نشانی پایه `http://127.0.0.1:8080/v1` است. برای ایجنت روی دستگاه دیگر، روی دستگاه ایجنت این تونل را باز نگه دارید.

```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18080:127.0.0.1:8080 admin@SERVER
```

روی دستگاه ایجنت، نشانی پایه `http://127.0.0.1:18080/v1` و کلید همان `W2A_API_KEYS` است. این پیکربندی فقط هدر `Authorization: Bearer …` را می‌پذیرد. پورت‌های 8080 و 9222 را روی فایروال عمومی باز نکنید.

نمونهٔ تست از طریق تونل در Bash

```bash
read -rsp 'API key: ' WEB2API_KEY
echo
curl -fsS -H "Authorization: Bearer $WEB2API_KEY" http://127.0.0.1:18080/health
curl -fsS -H "Authorization: Bearer $WEB2API_KEY" http://127.0.0.1:18080/v1/models
curl -fsS --max-time 120 http://127.0.0.1:18080/v1/chat/completions \
  -H "Authorization: Bearer $WEB2API_KEY" -H 'Content-Type: application/json' \
  -d '{"model":"auto","messages":[{"role":"user","content":"What is 8+7?"}]}'
unset WEB2API_KEY
```

قبل از اولین پاسخ موفق، `/health` ممکن است `starting` برگرداند. برای بررسی اتصال مرورگر، `chrome_running` و `cdp_connected` را هم ببینید.

## به‌روزرسانی

از پوشهٔ ریپو، بعد از checkout نسخهٔ مورد نظر

```bash
sudo /opt/chatgpt-web2api/venv/bin/python -m pip install --upgrade .
sudo install -m 0644 deploy/chatgpt-web2api.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl restart chatgpt-web2api
```
