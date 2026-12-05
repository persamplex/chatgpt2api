# ChatGPT-Web2API

پراکسی محلی سازگار با API کلاینت OpenAI که از طریق Chrome DevTools Protocol یا CDP به تب ChatGPT واردشده وصل می‌شود. کلاینت‌ها به آدرس `http://127.0.0.1:8080/v1` وصل می‌شوند.

## Docker روی VPS

[راهنمای Docker](deploy/DOCKER.md) کلید API از env، پروفایل دائمی Chrome، ورود تحت وب و تغییر selectorها را پوشش می‌دهد.

## اجرای دائمی روی سرور لینوکس

[راهنمای نصب روی VPS](deploy/README.md) با یک دستور نصب می‌کند و لینک موقت ورود به ChatGPT و دستور اتصال ایجنت را چاپ می‌کند.

## نصب و به‌روزرسانی با یک دستور

برای Windows با Python 3.13 و Google Chrome، این دستور را در PowerShell اجرا کنید. همین دستور برای نصب اولیه و دریافت نسخهٔ جدید هم استفاده می‌شود. نصب مستقیماً از آرشیو شاخهٔ اصلی انجام می‌شود و به Git یا کپی دستی در `site-packages` نیاز ندارد.

```powershell
py -3.13 -m pip install --upgrade "https://github.com/persamplex/chatgpt2api/archive/refs/heads/main.zip"
```

برای آپدیت ابتدا سرویس باز را با Ctrl+C متوقف کنید. بعد از نصب، نسخه و مسیر ماژول را بررسی کنید.

```powershell
py -3.13 -c "import chatgpt_web2api as app; print(app.__version__, app.__file__)"
```

## راه‌اندازی و تست

```powershell
py -3.13 -m chatgpt_web2api start --host 127.0.0.1 --port 8080 --cdp-port 9222
```

اگر Chrome ورود به حساب خواست، در پنجرهٔ همان مرورگر وارد شوید. سرویس را در یک پنجره باز نگه دارید و در پنجرهٔ دوم تست کنید.

```powershell
Invoke-RestMethod http://127.0.0.1:8080/health
(Invoke-RestMethod http://127.0.0.1:8080/v1/models).data
$body = @{model='auto'; messages=@(@{role='user'; content='What is 8+7?'}); stream=$false} | ConvertTo-Json -Depth 6
$result = Invoke-RestMethod http://127.0.0.1:8080/v1/chat/completions -Method Post -ContentType 'application/json' -Body $body -TimeoutSec 120
$result.choices[0].message.content
```

کلاینت OpenAI را با `base_url="http://127.0.0.1:8080/v1"` و در حالت محلی بدون احراز هویت با `api_key="not-needed"` تنظیم کنید. اگر `W2A_API_KEYS` را تنظیم کرده‌اید، کلید محلی را به کلاینت بدهید. برای جلوگیری از ارسال دوبارهٔ درخواست توسط SDK پس از خطا، `max_retries=0` بگذارید.

| مسیر | کاربرد |
| --- | --- |
| `POST /v1/chat/completions` | فرستادن پیام و دریافت JSON یا SSE با `stream=true` |
| `GET /v1/models` | دریافت فهرست مدل‌ها و نام مجازی `gpt_shadow` |
| `GET /v1/projects` | دریافت پروژه‌های قابل دسترسی در نشست مرورگر |
| `GET /health` | بررسی وضعیت سرویس برای عیب‌یابی |

### حالت موقت و کلیپ‌بورد

مدل مجازی `gpt_shadow` درخواست را با مدل فعال ChatGPT در Temporary Chat می‌فرستد. درخواست‌های پیاپی این مدل در همان صفحهٔ موقت فعال زمینهٔ مشترک دارند. این حالت همراه شناسهٔ صریح گفتگو یا پروژه قابل استفاده نیست. برای تنظیم حالت موقت به‌عنوان پیش‌فرض سرویس، پیش از راه‌اندازی `$env:W2A_TEMPORARY_CHAT = "1"` را تنظیم کنید.

در ویندوز، ورود پیام با کلیپ‌بورد و یک Ctrl+V انجام می‌شود و محتوای قبلی کلیپ‌بورد جایگزین می‌شود. اگر رابط ChatGPT متن بلند را به پیوست تبدیل کند و برنامه کنترل پیوست را تشخیص دهد، دستور خواندن فایل و پاسخ دادن را کنار آن اضافه می‌کند. مسیر پیوست و اجرای کامل استریم در حالت موقت روی Windows هنوز تأیید زنده نشده‌اند.

## اجزای پروژه

| فایل یا بخش | وظیفه |
| --- | --- |
| `pyproject.toml` و `__init__.py` | بسته‌بندی، وابستگی‌ها، فرمان نصب‌شده و نسخه |
| `__main__.py`، `config.py` و `service.py` | فرمان‌ها، تنظیمات، راه‌اندازی و توقف سرویس |
| `api_server.py` | REST، مدل مجازی، اعتبارسنجی، SSE و مسدود کردن درخواست تکراری پس از شکست |
| `chrome.py`، `cdp_transport.py` و `cdp_driver.py` | اجرای Chrome، اتصال CDP، انتخاب تب و ترتیب ارسال و دریافت |
| `chatgpt_dom.py` و `turn_dom.py` | پیدا کردن کادر و دکمه، Paste، تشخیص پیوست و خواندن نوبت جدید از صفحه |
| `identity_listener.py` و `turn_anchor.py` | اتصال درخواست شبکه و پاسخ به شناسهٔ پیام ارسالی |
| `backend_client.py`، `backend_projection.py` و `completion_detector.py` | تشخیص پایان پاسخ و بازیابی متن نهایی مربوط به همان نوبت |
| `cross_process_lock.py`، `lock_resolver.py` و `tab_registry.py` | قفل مرورگر و مدیریت مالکیت تب |
| `breakers.py` و `resilience.py` | وضعیت خرابی‌های پی‌درپی و رفتار بازیابی |
| `mcp_server.py`، `mcp_driver_pool.py` و `session_key.py` | رابط MCP و مدیریت نشست‌ها |
| `doctor.py`، `doctor_verify.py`، `diagnostics.py` و `ensure.py` | بررسی وضعیت، جمع‌آوری شواهد خطا و بازسنجی |
| `tests/` و `CHANGELOG_FIX.md` | تست‌های بازگشت و تاریخچهٔ تغییرات |

## بخش‌هایی که بیشترین احتمال خرابی دارند

| نشانه در لاگ یا کلاینت | از کجا بررسی کنیم |
| --- | --- |
| اتصال به `9222` برقرار نمی‌شود یا مرورگر دوباره ورود می‌خواهد | وضعیت Chrome، پروفایل مورد استفاده و آدرس CDP در `chrome.py` و `cdp_transport.py` |
| خطای کادر، Paste، پیوست یا دکمهٔ ارسال | selectorها و مسیر بررسی متن در `chatgpt_dom.py`. تغییر رابط وب یا رفتار پیوست روی این قسمت اثر دارد. |
| `send_posts=0` | مسیر POST در DevTools و فیلتر مسیر شبکه در `identity_listener.py`. این عدد فقط درخواست‌های مطابق فیلتر را می‌شمارد. |
| `text_mismatch` یا ارسال بدون تأیید | تطبیق متن و UUID در `identity_listener.py`. وضعیت POST و ظاهر شدن پیام در خود گفتگو را بررسی کنید. |
| پاسخ در Chrome دیده می‌شود ولی API آن را تحویل نمی‌دهد | لاگ `UUID-correlated response lookup`، selectorهای `turn_dom.py` و تشخیص پاسخ نهایی در `completion_detector.py`. حالت موقت ممکن است شناسهٔ گفتگو را در URL نداشته باشد. |
| `Repeated failed request blocked` | محافظ محلی `api_server.py`، که درخواست یکسان را تا پنج دقیقه بعد از شکست مسدود می‌کند. پیش از ارسال دستی دوباره، بررسی کنید پیام قبلی در گفتگو ظاهر شده یا نه. |
| هشدار Model picker | تغییر رابط انتخاب مدل در Chrome. لاگ مشخص می‌کند برنامه با مدل فعال ادامه داده است. |

پراکسی به ساختار رابط و رفتار شبکهٔ ChatGPT وابسته است. برای گزارش خطا، نسخهٔ بسته، سیستم‌عامل، نشانه‌های لاگ و وضعیت درخواست را ثبت کنید. متن گفتگو و اطلاعات ورود را در Issue عمومی قرار ندهید. سرویس را برای استفادهٔ محلی روی `127.0.0.1` نگه دارید.

راهنمای MCP در [guide.md](chatgpt_web2api/guide.md) و جزئیات نسخه‌های قبلی در [CHANGELOG_FIX.md](CHANGELOG_FIX.md) قرار دارند.

## توسعه و انتشار

```powershell
py -3.13 -m pip install -e .
py -3.13 -m unittest discover -s tests
```

برای اجرای تست اختیاری مرورگر، `CHROME_PATH` را روی مسیر فایل اجرایی Chrome تنظیم کنید و دوباره تست‌ها را اجرا کنید. برای انتشار هر تغییر قابل نصب در شاخهٔ `main`، مقدار `__version__` در `chatgpt_web2api/__init__.py` را افزایش دهید تا pip نسخه‌ها را از هم تشخیص دهد.
