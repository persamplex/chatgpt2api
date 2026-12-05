# اجرای نسخه Docker

روی Docker Engine و Compose، از پوشهٔ ریپو یک کلید بسازید و سرویس را بالا بیاورید. دستور ساخت کلید را فقط در نصب اول اجرا کنید.

```bash
(umask 077; test -e .env || printf 'W2A_API_KEYS=%s\n' "$(openssl rand -hex 32)" > .env)
docker compose up -d --build
```

یا پس از انتشار عمومی بسته، نسخهٔ آماده را بدون build بالا بیاورید.

```bash
WEB2API_IMAGE=ghcr.io/persamplex/chatgpt2api:edge docker compose up -d --no-build --pull always
```

اگر دسترسی به GHCR ندارید، artifact به نام `chatgpt-web2api-amd64` را از [Build container](https://github.com/persamplex/chatgpt2api/actions/workflows/container.yml) دانلود و ZIP آن را باز کنید. ایمیج را با این دو دستور بالا بیاورید.

```bash
docker load -i chatgpt-web2api-amd64.tar.gz
docker compose up -d --no-build
```

`W2A_API_KEYS` یک کلید یا چند کلید با جداکنندهٔ ویرگول می‌گیرد. درخواست‌ها با `Authorization: Bearer …` احراز هویت می‌شوند. کلیدها همگی به یک نشست مرورگر وصل‌اند.

## ورود اول

از کامپیوتر خودتان به VPS تونل بزنید و لینک ورود را باز کنید.

```bash
ssh -N -o ExitOnForwardFailure=yes -L 6080:127.0.0.1:6080 -L 8080:127.0.0.1:8080 USER@SERVER
```

[پنجرهٔ ورود Chrome](http://127.0.0.1:6080/vnc.html?autoconnect=1&resize=scale)

رمز موقت پنجره را روی سرور با دستور زیر بخوانید، سپس در خودِ صفحهٔ ChatGPT وارد شوید.

```bash
docker compose exec -T web2api cat /data/.login/password
```

بعد از ورود، noVNC بسته می‌شود و API روی `http://127.0.0.1:8080/v1` بالا می‌آید. پروفایل در volume می‌ماند. برای ورود دوباره، فایل وضعیت را پاک کنید و کانتینر را ری‌استارت کنید. از `docker compose down -v` برای آپدیت استفاده نکنید، چون volume پروفایل را حذف می‌کند.

```bash
docker compose exec -T web2api rm -f /data/.authenticated
docker compose restart web2api
```

اگر Chromium در لاگ صراحتاً به‌خاطر sandbox یا namespace بالا نیامد، ابتدا امکان sandbox را در تنظیمات میزبان بررسی کنید. روی میزبان اختصاصی می‌شود `W2A_CHROME_NO_SANDBOX=1` را در `.env` گذاشت. در این حالت sandbox داخلی Chromium غیرفعال می‌شود. Compose از کاربر غیر root، شبکهٔ جدا و پورت‌های محدود به loopback میزبان استفاده می‌کند. کنترل مرورگر را عمومی نکنید.

## تغییر selectorها و به‌روزرسانی کد

ورود در پنجرهٔ واقعی ChatGPT انجام می‌شود و به selectorهای فرم ورود وابسته نیست. فایل JSON گروه‌های زیر را برای بخش ارسال و خواندن پاسخ می‌پذیرد.

| گروه | فیلدها |
| --- | --- |
| `composer` | `editor`، `fallback` |
| `send` | `test_id`، `label`، `form_submit` |
| `turn` | `root`، `state`، `user`، `assistant` |

فقط کلیدهایی را که لازم است در `deploy/selectors.override.json` بگذارید. بقیه از پیش‌فرض برنامه خوانده می‌شوند. نمونه

```json
{
  "composer": {
    "editor": "[contenteditable=true][role=textbox]"
  }
}
```

با فایل override کانتینر را دوباره بسازید یا recreate کنید. این فایل بدون rebuild ایمیج، در شروع فرآیند خوانده می‌شود.

```bash
docker compose -f compose.yaml -f deploy/compose.selectors.yaml up -d --force-recreate
```

اگر ساختار داده، مشخصات نوبت یا پروتکل وب تغییر کند، منطق Python را در ریپو آپدیت و ایمیج را دوباره build کنید. برای به‌روزرسانی نسخهٔ آماده از دستور `--pull always` بالا استفاده کنید. در هر دو حالت volume پروفایل و `.env` ثابت می‌مانند.
