#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import os, time, re, statistics, requests, json, csv
from datetime import datetime
from playwright.sync_api import sync_playwright

# Cloudflare يحجب User-Agent الافتراضي لـ python-requests (403)، فنرسل User-Agent متصفح
_BROWSER_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
requests.utils.default_user_agent = lambda name="python-requests": _BROWSER_UA

# حمّل المتغيرات المحلية عند التشغيل على الجهاز
_env_file = os.path.join(os.path.dirname(__file__), ".env.local")
if os.path.exists(_env_file):
    for _line in open(_env_file):
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip())

BASE_DIR = os.path.dirname(__file__)

def load_runtime_config():
    path = os.path.join(BASE_DIR, "runtime_config.json")
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)

def save_history(today, now_str, data_kharj, apt_avg, std_avg, updated, total, data_majma=None, apt_avg_mj=0, std_avg_mj=0):
    path = os.path.join(BASE_DIR, "data", "history.csv")
    is_new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if is_new:
            w.writerow(["date","time","apt_avg","studio_avg","apt_count","studio_count","occ_apt","occ_studio","occ_all","updated","total",
                        "mj_apt_avg","mj_studio_avg","mj_apt_count","mj_studio_count","mj_occ_apt","mj_occ_studio","mj_occ_all"])
        mj = data_majma or {}
        w.writerow([today, now_str, apt_avg, std_avg,
                    len(data_kharj["all_apt"]), len(data_kharj["all_studio"]),
                    data_kharj["occ_apt"], data_kharj["occ_studio"], data_kharj["occ_all"], updated, total,
                    apt_avg_mj, std_avg_mj,
                    len(mj.get("all_apt",[])), len(mj.get("all_studio",[])),
                    mj.get("occ_apt",0), mj.get("occ_studio",0), mj.get("occ_all",0)])

from config import *

MANUAL_RUN = os.environ.get("MANUAL_RUN", "0") == "1"

def send_telegram(msg):
    try:
        requests.post(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
            json={"chat_id": TELEGRAM_CHAT_ID, "text": msg, "parse_mode": "HTML"})
    except: pass

# سلّم الاستراتيجيات بالترتيب من الأعلى للأدنى
STRATEGY_LADDER = ["+30", "+20", "+10", "0", "-10", "-15", "-20", "-30"]

# توافق مع الأسماء القديمة
LEGACY_MAP = {
    "high_plus": "+30", "high": "+20", "mid": "0",
    "low": "-20", "low_extra": "-30",
}

def calc_price(base, strategy):
    # إذا كانت القيمة رقماً نظيفاً (سعر مطلق من override يدوي) استخدمها مباشرة
    try:
        val = float(strategy)
        if val > 100:  # نعتبر أي قيمة أعلى من 100 سعراً مطلقاً لا نسبة
            return round(val)
    except (ValueError, TypeError):
        pass
    strategy = LEGACY_MAP.get(strategy, strategy)
    try:
        pct = int(strategy)
        return round(base * (1 + pct / 100))
    except (ValueError, TypeError):
        return round(base)

def evening_downgrade(strategy):
    strategy = LEGACY_MAP.get(strategy, strategy)
    try:
        idx = STRATEGY_LADDER.index(strategy)
        return STRATEGY_LADDER[min(idx + 1, len(STRATEGY_LADDER) - 1)]
    except ValueError:
        return strategy

PRICE_CAP = 450  # فوق هذا السعر = محجوز فعلياً (صاحب الوحدة رفع السعر لمنع الحجز)

def trimmed_mean(prices, pct=0.10):
    """متوسط مشذّب: نحذف أعلى وأدنى pct% ونأخذ متوسط الباقي."""
    if not prices:
        return 0
    s = sorted(prices)
    cut = max(1, int(len(s) * pct))
    trimmed = s[cut:-cut] if len(s) > cut * 2 else s
    return round(sum(trimmed) / len(trimmed))

def _fetch_city_prices(city_id, today, tomorrow, headers):
    """يجمع أسعار مدينة واحدة ويرجع dict بنفس صيغة collect_prices."""
    apt_all, studio_all, apt_avail, studio_avail = [], [], [], []
    for page_num in range(1, 33):
        url = (f"https://msapi.gathern.co/search/api/v1/search-units"
               f"?chalet_cats[]=6&chalet_cats[]=7&chalet_cats[]=8&chalet_cats[]=9"
               f"&city={city_id}&checkin={today}&checkout={tomorrow}"
               f"&page={page_num}&orderby=points&lang=ar")
        try:
            r = requests.get(url, headers=headers, timeout=15)
            units = r.json().get("items", [])
        except Exception as e:
            print(f"  خطأ city={city_id} صفحة {page_num}: {e}")
            break
        if not units:
            break
        for u in units:
            try:
                title = (u.get("unit_custom_title") or u.get("chalet_title") or "").strip()
                if "استديو" in title or "استوديو" in title:
                    utype = "studio"
                elif "شقة" in title or "شقه" in title:
                    utype = "apt"
                else:
                    continue
                reviews = int(u.get("total_reviews") or u.get("total_present") or 0)
                if reviews < 3:
                    continue
                price = float(u.get("cancel_price") or u.get("final_price") or 0)
                if price < 80 or price > PRICE_CAP:
                    continue
                is_avail = bool(u.get("isUnitAvailable", True)) and price <= PRICE_CAP
                if utype == "studio":
                    studio_all.append(price)
                    if is_avail: studio_avail.append(price)
                else:
                    apt_all.append(price)
                    if is_avail: apt_avail.append(price)
            except:
                pass
        print(f"  city={city_id} صفحة {page_num}: {len(units)} وحدة")
    apt_booked    = len(apt_all)    - len(apt_avail)
    studio_booked = len(studio_all) - len(studio_avail)
    total_all     = len(apt_all) + len(studio_all)
    total_booked  = apt_booked + studio_booked
    occ_apt    = round(apt_booked    / len(apt_all)    * 100) if apt_all    else 0
    occ_studio = round(studio_booked / len(studio_all) * 100) if studio_all else 0
    occ_all    = round(total_booked  / total_all       * 100) if total_all  else 0
    print(f"  city={city_id}: شقق {len(apt_all)} ({occ_apt}%) | استديوهات {len(studio_all)} ({occ_studio}%)")
    return {
        "all_apt": apt_all, "all_studio": studio_all,
        "avail_apt": apt_avail, "avail_studio": studio_avail,
        "occ_apt": occ_apt, "occ_studio": occ_studio, "occ_all": occ_all,
        "apt_booked": apt_booked, "studio_booked": studio_booked,
        "total_booked": total_booked, "total_all": total_all,
    }


def collect_prices(_page=None):
    """تجمع أسعار السوق من كل المدن المُعرَّفة."""
    from datetime import timezone, timedelta
    print("جمع اسعار المنافسين...")
    ksa_now  = datetime.now(timezone.utc) + timedelta(hours=3)
    today    = ksa_now.strftime("%Y-%m-%d")
    tomorrow = (ksa_now + timedelta(days=1)).strftime("%Y-%m-%d")

    headers = {
        "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15",
        "Accept": "application/json",
        "Referer": "https://gathern.co/",
    }

    # جمع أسعار الخرج والمجمعة
    data_kharj = _fetch_city_prices(CITY_ID, today, tomorrow, headers)
    data_majma = _fetch_city_prices(CITY_ID_MAJMA, today, tomorrow, headers)

    # دمج المدينتين للإحصاء الكلي
    def merge(d1, d2):
        merged = {}
        for k in d1:
            if isinstance(d1[k], list):
                merged[k] = d1[k] + d2[k]
            else:
                t1 = d1["total_all"]; t2 = d2["total_all"]
                merged[k] = round((d1[k]*t1 + d2[k]*t2)/(t1+t2)) if (t1+t2) else 0
        return merged

    combined = merge(data_kharj, data_majma)

    # أضف بيانات كل مدينة منفردة للاستخدام في main()
    combined["kharj"] = data_kharj
    combined["majma"] = data_majma

    # للتوافق مع save_history
    for k in ["occ_apt","occ_studio","occ_all","apt_booked","studio_booked","total_booked","total_all"]:
        combined[k] = data_kharj[k]  # الإحصاء الرئيسي من الخرج

    return combined

# ── Gathern API (بدون متصفح) ────────────────────────────────────────────────

def gathern_get_token():
    """يرجع GB_TOKEN (opaque token طويل الأمد) أو GB_JWT كبديل."""
    token = os.environ.get("GB_TOKEN", "") or os.environ.get("GB_JWT", "")
    return token

def gathern_check_booking(jwt, unit_id, today):
    """يتحقق من حالة الوحدة عبر API — يرجع 'free' أو 'booked_guest' أو 'blocked'."""
    try:
        r = requests.get(
            "https://msapi.gathern.co/pricing/api/v1/pricing/",
            headers={
                "Authorization": f"Bearer {jwt}",
                "Origin": "https://business.gathern.co",
                "Referer": "https://business.gathern.co/",
            },
            params={"unit_id": unit_id, "date": today},
            timeout=15
        )
        if r.status_code == 200:
            data = r.json().get("data", {})
            if data.get("is_busy", 0) == 1:
                return "booked_guest"
            return "free"
    except:
        pass
    return "free"

def gathern_update_price_api(jwt, unit, price, today):
    """يحدّث سعر اليوم على قاذران عبر API مباشرة (بدون Playwright)."""
    unit_id = str(unit["unit_id"])
    name = unit["name"]
    status = gathern_check_booking(jwt, unit["unit_id"], today)
    if status == "booked_guest":
        print(f"  {name}: محجوزة")
        return "booked_guest"
    try:
        r = requests.put(
            "https://msapi.gathern.co/pricing/api/v1/pricing/dates/update",
            headers={
                "Authorization": f"Bearer {jwt}",
                "Content-Type": "application/json",
                "Origin": "https://business.gathern.co",
                "Referer": "https://business.gathern.co/",
            },
            json={"unit_id": unit_id, "dates": {today: price}},
            timeout=20
        )
        if r.status_code == 200 and r.json().get("success"):
            print(f"  {name} -> {price} ر.س ✓")
            return "ok"
        elif r.status_code == 401:
            print(f"  {name}: JWT منتهي")
            return "expired"
        print(f"  {name}: status {r.status_code} {r.text[:100]}")
        return "err"
    except Exception as e:
        print(f"  خطأ {name}: {e}")
        return "err_ex"

# ── Browser helpers (للـ Airbnb وإتاحة الوحدات) ─────────────────────────────

def on_app(page):
    """هل نحن داخل لوحة التحكم؟ بدون تنقل."""
    return "business.gathern.co/app" in page.url and "/login" not in page.url

def login(page):
    print("تسجيل الدخول...")
    # فحص الجلسة بالانتقال للتقويم
    page.goto("https://business.gathern.co/app/calendar")
    page.wait_for_load_state("domcontentloaded", timeout=30000)
    time.sleep(2)
    if on_app(page):
        print("الجلسة لا تزال نشطة")
        return True

    # نسجّل دخول
    page.goto("https://business.gathern.co/login?redirect=/app")
    page.wait_for_load_state("domcontentloaded", timeout=60000)
    time.sleep(3)
    page.evaluate("""(phone) => {
        const inp = document.querySelector('input[type="tel"]') || document.querySelector('input');
        const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
        setter.call(inp, phone);
        inp.dispatchEvent(new Event('input', {bubbles: true}));
        inp.dispatchEvent(new Event('change', {bubbles: true}));
    }""", GATHERN_PHONE)
    time.sleep(1)
    page.evaluate("""() => {
        const btn = document.querySelector("button[type='submit']") || document.querySelector('button');
        if (btn) btn.click();
    }""")
    time.sleep(4)

    # دخل مباشرة بدون OTP؟
    if on_app(page):
        print("تم تسجيل الدخول مباشرة!")
        return True

    # نحتاج OTP — نبقى على صفحة OTP ولا ننتقل منها
    send_telegram("مطلوب رمز OTP - ارسله هنا مباشرة")
    print(f"انتظار OTP... URL: {page.url}")
    r0 = requests.get(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getUpdates", params={"offset": -1}).json()
    last_id = r0["result"][-1]["update_id"] if r0.get("result") else None

    for _ in range(60):
        time.sleep(5)
        if on_app(page):
            print("تم تسجيل الدخول!")
            return True
        try:
            r = requests.get(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getUpdates", params={"offset": -1}).json()
            updates = r.get("result", [])
            if not updates:
                continue
            update = updates[-1]
            if last_id and update["update_id"] <= last_id:
                continue
            last_msg = update.get("message", {}).get("text", "").strip()
            if last_msg.isdigit() and 4 <= len(last_msg) <= 6:
                last_id = update["update_id"]
                print(f"  OTP: {last_msg} | URL: {page.url}")
                # استخدم JavaScript مباشرة لتجاوز مشكلة React-controlled inputs
                filled = page.evaluate("""(otp) => {
                    const inputs = Array.from(document.querySelectorAll('input')).filter(
                        inp => inp.type === 'text' && inp.placeholder === '*'
                    );
                    const setter = Object.getOwnPropertyDescriptor(
                        window.HTMLInputElement.prototype, 'value'
                    ).set;
                    const digits = otp.split('');
                    if (inputs.length >= digits.length) {
                        digits.forEach((d, i) => {
                            setter.call(inputs[i], d);
                            inputs[i].dispatchEvent(new Event('input', {bubbles: true}));
                            inputs[i].dispatchEvent(new Event('change', {bubbles: true}));
                        });
                        return 'filled:' + inputs.length;
                    }
                    // fallback: single input with full OTP
                    const allInputs = document.querySelectorAll('input');
                    if (allInputs.length > 0) {
                        const inp = allInputs[0];
                        setter.call(inp, otp);
                        inp.dispatchEvent(new Event('input', {bubbles: true}));
                        inp.dispatchEvent(new Event('change', {bubbles: true}));
                        return 'fallback:single';
                    }
                    return 'no-inputs';
                }""", last_msg)
                print(f"  JS fill result: {filled}")
                time.sleep(1)
                # اضغط Submit أو Enter
                submitted = page.evaluate("""() => {
                    const btn = document.querySelector("button[type='submit']")
                        || Array.from(document.querySelectorAll('button'))
                            .find(b => ['تحقق','Verify','تأكيد','دخول','إرسال'].some(t => b.textContent.includes(t)));
                    if (btn) { btn.click(); return 'btn:' + btn.textContent.trim(); }
                    // Enter على آخر input OTP
                    const inputs = Array.from(document.querySelectorAll('input'));
                    if (inputs.length > 0) {
                        inputs[inputs.length-1].dispatchEvent(new KeyboardEvent('keydown', {key:'Enter',bubbles:true}));
                        inputs[inputs.length-1].dispatchEvent(new KeyboardEvent('keyup', {key:'Enter',bubbles:true}));
                        return 'enter';
                    }
                    return 'nothing';
                }""")
                print(f"  JS submit result: {submitted}")
                time.sleep(4)
                if on_app(page):
                    print("تم تسجيل الدخول!")
                    return True
        except Exception as e:
            print(f"خطأ OTP: {e}")
    return on_app(page)

def is_booked(page, today):
    try:
        day = str(int(today.split("-")[2]))
        day_cells = page.locator("#drag-calendar > div").all()
        for cell in day_cells:
            try:
                span = cell.locator("span").first
                if span.inner_text(timeout=1000).strip() == day:
                    booked = cell.locator("[class*='dit1lc'], [class*='1glaw3f']").count()
                    return booked > 0
            except:
                continue
        return False
    except:
        return False

def close_popup(page):
    try:
        page.keyboard.press("Escape")
        time.sleep(0.5)
    except: pass
    try:
        btns = page.locator("button").all()
        for btn in btns:
            txt = btn.inner_text()
            if any(x in txt for x in ["ذكرني", "لاحقا", "اغلق", "×", "X"]):
                btn.click()
                time.sleep(0.5)
                break
    except: pass

def close_dialog(page):
    try:
        page.keyboard.press("Escape")
        time.sleep(0.5)
    except: pass
    try:
        drawer = page.locator(".MuiDrawer-paper").first
        if drawer.is_visible():
            drawer.locator("button").first.click()
            time.sleep(0.5)
    except: pass
    try:
        dialog = page.locator("[role='dialog']").first
        if dialog.is_visible():
            dialog.locator("button").first.click()
            time.sleep(0.5)
    except: pass

def select_unit(page, unit_id, chalet_id):
    try:
        page.goto(f"https://business.gathern.co/app/calendar/unit?chalet={chalet_id}&unit_id={unit_id}")
        page.wait_for_load_state("domcontentloaded", timeout=60000)
        time.sleep(2)
        dropdown = page.locator("div[role='button']:has-text('ترف'), div[role='combobox']").first
        if dropdown.is_visible():
            dropdown.click()
            time.sleep(1)
            option = page.locator(f"li[data-value='{unit_id}'], [role='option']:has-text('{unit_id}')").first
            if option.is_visible():
                option.click()
                time.sleep(2)
                return True
        return True
    except:
        return True

def update_price(page, unit, price, today):
    unit_id = unit["unit_id"]
    name = unit["name"]
    chalet_id = unit["chalet_id"]
    try:
        page.goto(f"https://business.gathern.co/app/calendar/unit?chalet={chalet_id}&unit_id={unit_id}")
        page.wait_for_load_state("domcontentloaded", timeout=60000)
        time.sleep(3)
        close_dialog(page)
        try:
            page.wait_for_selector("#unit-select", timeout=15000)
        except:
            print(f"  {name}: الصفحة ما حمّلت")
            return "err_load"
        current_unit = page.locator("#unit-select").inner_text(timeout=3000).strip()
        unit_num = name.replace("ترف ", "").strip()
        if unit_num not in current_unit:
            select_btn = page.locator("#unit-select")
            select_btn.click()
            option = page.locator(f"[role='option'][data-value='{unit_id}']").first
            try:
                option.wait_for(state="visible", timeout=8000)
                option.click()
                time.sleep(1)
            except:
                print(f"  {name}: ما لقيت الخيار في القائمة")
                page.keyboard.press("Escape")
                return "err_option"
        try:
            page.wait_for_selector("#drag-calendar", timeout=15000)
        except:
            print(f"  {name}: التقويم ما حمّل")
            return "err_calendar"
        day = str(int(today.split("-")[2]))
        day_cells = page.locator("#drag-calendar > div[role='button']").all()
        target_cell = None
        for cell in day_cells:
            try:
                span_text = cell.locator("p span").first.inner_text(timeout=500).strip()
                if span_text == day:
                    target_cell = cell
                    break
            except:
                continue
        if not target_cell:
            print(f"  {name}: ما لقيت اليوم في التقويم")
            return "err_day"
        target_cell.click()
        time.sleep(1.5)
        drawer = page.locator(".MuiDrawer-paper").first
        if not drawer.is_visible():
            print(f"  {name}: الـ drawer ما فتح")
            return "err_drawer"
        guest_booked = drawer.locator("p:has-text('مؤكد حجز'), span:has-text('حجز مؤكد')").count()
        if guest_booked > 0:
            print(f"  {name}: محجوزة بضيف")
            page.keyboard.press("Escape")
            return "booked_guest"
        manual_blocked = drawer.locator("p:has-text('الوحدة مشغولة')").count()
        if manual_blocked > 0:
            print(f"  {name}: مشغولة يدوياً")
            page.keyboard.press("Escape")
            return "blocked_manual"
        pencil = drawer.locator("button.gathern-rtl-zvvl3w").first
        if not pencil.is_visible():
            pencil = drawer.locator("button.MuiIconButton-root").last
        pencil.click()
        try:
            page.wait_for_selector("input.MuiInputBase-inputAdornedEnd", state="visible", timeout=6000)
        except Exception:
            # إذا ما ظهرت خانة السعر = الغالب الشقة محجوزة
            print(f"  {name}: محجوزة (drawer بدون خانة سعر)")
            page.keyboard.press("Escape")
            return "booked"
        price_input = page.locator("input.MuiInputBase-inputAdornedEnd").first
        price_input.click()
        time.sleep(0.3)
        price_input.fill("")
        time.sleep(0.2)
        price_input.fill(str(price))
        time.sleep(0.5)
        current_val = price_input.input_value()
        if current_val != str(price):
            price_input.triple_click()
            time.sleep(0.2)
            price_input.fill(str(price))
            time.sleep(0.3)
        try:
            page.wait_for_selector("button:has-text('تطبيق السعر')", state="visible", timeout=4000)
        except Exception:
            pass
        apply = page.locator("button:has-text('تطبيق السعر')").first
        if not apply.is_visible():
            apply = page.locator("button.MuiButton-containedPrimary").first
        apply.click()
        time.sleep(2)
        print(f"  {name} -> {price} ر.س")
        return "ok"
    except Exception as e:
        print(f"  خطأ {name}: {e}")
        return "err_ex"

# ── نزل API ─────────────────────────────────────────────────────────────────

def nuzul_login():
    """تسجيل الدخول على نزل وإرجاع Bearer token."""
    try:
        r = requests.post(
            "https://nzl-backend.com/api/login",
            json={"mobile_number": NUZUL_PHONE, "password": NUZUL_PASSWORD},
            headers={"Accept": "application/json", "Content-Type": "application/json"},
            timeout=20
        )
        r.raise_for_status()
        data = r.json()
        token = (data.get("token") or data.get("data", {}).get("token")
                 or data.get("access_token") or data.get("data", {}).get("access_token", ""))
        if not token:
            print(f"نزل: ما لقيت token في الرد: {list(data.keys())}")
        return token
    except Exception as e:
        print(f"نزل: فشل تسجيل الدخول: {e}")
        return ""

def nuzul_update_direct_price(token, unit, price, today):
    """يحدّث سعر اليوم على موقع ترف المباشر عبر pricing-rules (لا يمس الأيام الأخرى)."""
    nuzul_id = unit.get("nuzul_id", 0)
    if not nuzul_id:
        return "no_nuzul"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    base = f"https://{NUZUL_BACKEND}/api/properties/{nuzul_id}/pricing-rules"
    today_str = today if isinstance(today, str) else today.strftime("%Y-%m-%d")
    try:
        # اجلب الـ rules الحالية لترى إذا في rule لليوم
        r = requests.get(base, headers=headers, timeout=20)
        if r.status_code != 200:
            print(f"  نزل-direct {unit['name']}: GET rules status {r.status_code}")
            return "err"
        rules = r.json().get("data", [])
        existing = next(
            (rule for rule in rules
             if rule.get("start_date", "").startswith(today_str)
             and rule.get("end_date", "").startswith(today_str)),
            None
        )
        body = {"start_date": today_str, "end_date": today_str, "price": price}
        if existing:
            r2 = requests.put(f"{base}/{existing['id']}", json=body, headers=headers, timeout=20)
        else:
            r2 = requests.post(base, json=body, headers=headers, timeout=20)
        if r2.status_code in (200, 201):
            return "ok"
        print(f"  نزل-direct {unit['name']}: status {r2.status_code} {r2.text[:100]}")
        return "err"
    except Exception as e:
        print(f"  نزل-direct خطأ {unit['name']}: {e}")
        return "err"


def nuzul_update_price(token, unit, price, today):
    """يحدّث سعر اليوم على Airbnb+Booking عبر نزل/Channex."""
    nuzul_id   = unit.get("nuzul_id", 0)
    rate_plan  = unit.get("nuzul_rate_plan", "")
    if not nuzul_id or not rate_plan:
        return "no_nuzul"
    try:
        r = requests.put(
            f"https://{NUZUL_BACKEND}/api/channex/update-restrictions",
            json={
                "property_id": nuzul_id,
                "date_from": today,
                "date_to": today,
                "rate": str(price),
                "channex_rate_plan_id": rate_plan,
            },
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            timeout=20
        )
        if r.status_code == 200:
            return "ok"
        print(f"  نزل {unit['name']}: status {r.status_code}")
        return "err"
    except Exception as e:
        print(f"  نزل خطأ {unit['name']}: {e}")
        return "err"


AIRBNB_SESSION_FILE = os.path.join(BASE_DIR, "airbnb_session_state.json")

def airbnb_login(page):
    """تسجيل الدخول على Airbnb وحفظ الجلسة."""
    print("Airbnb: فحص الجلسة...")
    page.goto("https://www.airbnb.com/hosting/listings", wait_until="domcontentloaded", timeout=60000)
    time.sleep(4)
    if "hosting/listings" in page.url and "login" not in page.url:
        print("Airbnb: الجلسة نشطة")
        return True

    print("Airbnb: تسجيل الدخول...")
    page.goto("https://www.airbnb.com/login", wait_until="domcontentloaded", timeout=60000)
    time.sleep(3)

    # Airbnb قد يعرض "Continue with email" أولاً
    try:
        email_btn = page.locator("button:has-text('Continue with email'), button:has-text('متابعة بالبريد'), a:has-text('email')").first
        if email_btn.count() > 0:
            email_btn.click(timeout=5000)
            time.sleep(2)
    except:
        pass

    # أدخل الإيميل — جرب عدة سيلكتورات
    email_sel = ("input[name='user[email]'], input[name='email'], "
                 "input[type='email'], input[id*='email' i], "
                 "input[placeholder*='email' i], input[placeholder*='phone' i]")
    try:
        email_input = page.locator(email_sel).first
        email_input.wait_for(state="visible", timeout=20000)
        email_input.fill(AIRBNB_EMAIL)
        time.sleep(0.5)
    except Exception as e:
        print(f"Airbnb: ما لقيت حقل الإيميل: {e}")
        return False

    # زر التالي
    try:
        page.locator("button[type='submit'], button:has-text('Continue'), button:has-text('متابعة')").first.click(timeout=8000)
        time.sleep(2)
    except:
        page.keyboard.press("Enter")
        time.sleep(2)

    # أدخل كلمة المرور
    try:
        pwd_input = page.locator("input[type='password']").first
        pwd_input.wait_for(state="visible", timeout=10000)
        pwd_input.fill(AIRBNB_PASSWORD)
        time.sleep(0.5)
        page.locator("button[type='submit']").first.click(timeout=8000)
        time.sleep(4)
    except Exception as e:
        print(f"Airbnb: مشكلة في حقل كلمة المرور: {e}")

    # تحقق من النجاح
    if "hosting" in page.url or page.locator("[data-testid='main-nav']").count() > 0:
        print("Airbnb: تم تسجيل الدخول")
        return True
    # انتظر لو كان فيه 2FA
    send_telegram("⚠️ Airbnb: مطلوب تحقق ثنائي - أكمل يدوياً في المتصفح")
    for _ in range(24):
        time.sleep(5)
        if "hosting" in page.url:
            print("Airbnb: تم تسجيل الدخول بعد التحقق")
            return True
    return False

def airbnb_update_price(page, unit, price, today):
    """يحدث سعر يوم واحد على Airbnb عبر تقويم المضيف."""
    airbnb_id = unit.get("airbnb_id", "")
    name = unit["name"]
    if not airbnb_id:
        return "no_airbnb"
    try:
        url = f"https://www.airbnb.com/hosting/listings/{airbnb_id}/calendar"
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        time.sleep(3)
        # لو أعاد للـ login فالجلسة انتهت
        if "login" in page.url:
            print(f"  Airbnb {name}: الجلسة انتهت")
            return "err_session"
        # ابحث عن تاريخ اليوم في التقويم
        # Airbnb يعرض التاريخ كـ data-testid="calendar-day-YYYY-MM-DD" أو aria-label
        day_cell = page.locator(
            f"[data-testid='calendar-day-{today}'], "
            f"[aria-label*='{today}'], "
            f"td[data-date='{today}']"
        ).first
        try:
            day_cell.wait_for(state="visible", timeout=10000)
            day_cell.click()
            time.sleep(1.5)
        except:
            # جرب البحث بشكل مختلف — رقم اليوم فقط
            day_num = str(int(today.split("-")[2]))
            # تأكد أن الشهر الصح ظاهر أولاً
            month_year = datetime.strptime(today, "%Y-%m-%d").strftime("%B %Y")
            cells = page.locator(f"[role='gridcell']:has-text('{day_num}'), td:has-text('{day_num}')").all()
            clicked = False
            for cell in cells:
                try:
                    lbl = cell.get_attribute("aria-label") or ""
                    if today in lbl or month_year in lbl:
                        cell.click()
                        clicked = True
                        time.sleep(1.5)
                        break
                except:
                    continue
            if not clicked:
                print(f"  Airbnb {name}: ما لقيت التاريخ")
                return "err_day"
        # بعد الضغط على اليوم، يظهر panel لتعديل السعر
        # Airbnb يستخدم input داخل panel/dialog
        price_input = page.locator(
            "input[id*='price'], input[name*='price'], "
            "[data-testid*='price'] input, "
            "input[inputmode='numeric']"
        ).first
        try:
            price_input.wait_for(state="visible", timeout=6000)
        except:
            # ربما الوحدة محجوزة أو ما فتح الـ panel
            print(f"  Airbnb {name}: ما فتح panel السعر")
            page.keyboard.press("Escape")
            return "err_panel"
        price_input.triple_click()
        time.sleep(0.2)
        price_input.fill(str(price))
        time.sleep(0.5)
        # حفظ
        save_btn = page.locator(
            "button:has-text('Save'), button:has-text('حفظ'), "
            "button:has-text('Apply'), button:has-text('تطبيق'), "
            "[data-testid='save-button']"
        ).first
        try:
            save_btn.wait_for(state="visible", timeout=4000)
            save_btn.click()
            time.sleep(2)
            print(f"  Airbnb {name} -> {price} ر.س")
            return "ok"
        except:
            page.keyboard.press("Escape")
            return "err_save"
    except Exception as e:
        print(f"  Airbnb خطأ {name}: {e}")
        return "err_ex"


def release_unit(page, unit, today):
    """يضغط زر 'إتاحة' للوحدات المشغولة يدوياً."""
    unit_id = unit["unit_id"]
    name = unit["name"]
    chalet_id = unit["chalet_id"]
    try:
        page.goto(f"https://business.gathern.co/app/calendar/unit?chalet={chalet_id}&unit_id={unit_id}")
        page.wait_for_load_state("domcontentloaded", timeout=60000)
        time.sleep(3)
        close_dialog(page)
        try:
            page.wait_for_selector("#unit-select", timeout=15000)
        except:
            return "err_load"
        current_unit = page.locator("#unit-select").inner_text(timeout=3000).strip()
        unit_num = name.replace("ترف ", "").strip()
        if unit_num not in current_unit:
            select_btn = page.locator("#unit-select")
            select_btn.click()
            option = page.locator(f"[role='option'][data-value='{unit_id}']").first
            try:
                option.wait_for(state="visible", timeout=8000)
                option.click()
                time.sleep(1)
            except:
                page.keyboard.press("Escape")
                return "err_option"
        try:
            page.wait_for_selector("#drag-calendar", timeout=15000)
        except:
            return "err_calendar"
        day = str(int(today.split("-")[2]))
        day_cells = page.locator("#drag-calendar > div[role='button']").all()
        target_cell = None
        for cell in day_cells:
            try:
                if cell.locator("p span").first.inner_text(timeout=500).strip() == day:
                    target_cell = cell
                    break
            except:
                continue
        if not target_cell:
            return "err_day"
        target_cell.click()
        time.sleep(1.5)
        drawer = page.locator(".MuiDrawer-paper").first
        if not drawer.is_visible():
            return "err_drawer"
        # لو ما عادت مشغولة (ربما تغيرت الحالة) تجاهل
        if drawer.locator("p:has-text('الوحدة مشغولة')").count() == 0:
            page.keyboard.press("Escape")
            return "not_blocked"
        release_btn = drawer.locator("button:has-text('إتاحة')").first
        try:
            release_btn.wait_for(state="visible", timeout=5000)
            release_btn.click()
            time.sleep(2)
            print(f"  {name}: تم الإتاحة ✅")
            return "released"
        except:
            page.keyboard.press("Escape")
            return "err_release"
    except Exception as e:
        print(f"  خطأ إتاحة {name}: {e}")
        return "err_ex"


def main():
    cfg = load_runtime_config()
    start_hour   = cfg.get("start_hour",   START_HOUR)
    end_hour     = cfg.get("end_hour",     END_HOUR)
    evening_hour = cfg.get("evening_hour", EVENING_HOUR)
    overrides    = cfg.get("unit_overrides", {})

    from datetime import timezone, timedelta
    utc_now = datetime.now(timezone.utc)
    ksa_now = utc_now + timedelta(hours=3)
    now = ksa_now
    hour = now.hour
    today = now.strftime("%Y-%m-%d")
    now_str = now.strftime("%H:%M")
    print(f"تشغيل الاداة {now_str} {today}")

    minute = now.minute
    # وضع الإتاحة: 11:50 - 11:59 مساءً بتوقيت السعودية
    is_midnight_release = (hour == 23 and minute >= 50)

    if not MANUAL_RUN and not is_midnight_release and (hour < start_hour or hour > end_hour):
        print(f"خارج ساعات التشغيل ({start_hour}:00 - {end_hour}:00)")
        return

    is_evening = hour >= evening_hour

    # ── Gathern: تجديد الـ JWT وتحديث الأسعار عبر API ──────────────────────
    gathern_jwt = gathern_get_token()
    if not gathern_jwt:
        send_telegram("⚠️ GB_TOKEN غير موجود — أضفه كـ GitHub Secret")
        return

    data = collect_prices()
    if not data["all_apt"] and not data.get("majma", {}).get("all_apt"):
        send_telegram("فشل جمع الاسعار!")
        return

    def city_avgs(city_data):
        a = trimmed_mean(city_data["avail_apt"], pct=0.10) or trimmed_mean(city_data["all_apt"], pct=0.10)
        s = trimmed_mean(city_data["avail_studio"], pct=0.10) or trimmed_mean(city_data["all_studio"], pct=0.10) or a
        return a, s

    apt_avg, std_avg = city_avgs(data["kharj"])
    apt_avg_mj, std_avg_mj = city_avgs(data["majma"])
    print(f"الخرج — شقق: {apt_avg} | استديوهات: {std_avg}")
    print(f"المجمعة — شقق: {apt_avg_mj} | استديوهات: {std_avg_mj}")

    gathern_status = {}
    ok_rows    = []
    skip_rows  = []
    err_rows   = []
    updated_count = 0
    released_count = 0

    mj_auto = set(cfg.get("mj_auto", []))  # وحدات MJ فعّل لها التحديث التلقائي

    for unit in UNITS:
        if unit.get("manual_only") and not MANUAL_RUN:
            # استثناء: لو المستخدم فعّل التحديث التلقائي لهذه الوحدة من الداش بورد
            if unit.get("unit_id") not in mj_auto:
                continue
        if not unit.get("unit_id"):
            continue
        uid = unit["unit_id"]
        utype = unit["type"]
        strategy = overrides.get(uid) or DEFAULT_STRATEGY.get(utype, "0")
        if is_evening:
            strategy = evening_downgrade(strategy)
        # اختر المتوسط حسب مدينة الوحدة
        is_majma = unit.get("city_id") == CITY_ID_MAJMA
        base_apt = apt_avg_mj if is_majma else apt_avg
        base_std = std_avg_mj if is_majma else std_avg
        base = base_std if "استديو" in utype else base_apt
        price = calc_price(base, strategy)
        status = gathern_update_price_api(gathern_jwt, unit, price, today)
        gathern_status[uid] = status
        if status == "ok":
            updated_count += 1
            ok_rows.append((unit, price))
        elif status in ("booked_guest", "blocked_manual"):
            skip_rows.append(f"⏭️ {unit['name']} ← محجوزة")
        elif status == "expired":
            err_rows.append(f"❌ {unit['name']} ← JWT منتهي")
        else:
            err_rows.append(f"❌ {unit['name']} ← {status}")

    save_history(today, now_str, data["kharj"], apt_avg, std_avg, updated_count, len(UNITS),
                 data_majma=data["majma"], apt_avg_mj=apt_avg_mj, std_avg_mj=std_avg_mj)

    # ── Airbnb (Playwright) — فقط لو فيه وحدات بـ airbnb_id ────────────────
    airbnb_units = [u for u in UNITS if u.get("airbnb_id") and not u.get("manual_only")]
    if airbnb_units and not is_midnight_release:
        SESSION_FILE = os.path.join(BASE_DIR, "session_state.json")
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            if os.path.exists(SESSION_FILE):
                context = browser.new_context(storage_state=SESSION_FILE)
            else:
                context = browser.new_context()
            airbnb_page = context.new_page()
            if airbnb_login(airbnb_page):
                for unit in airbnb_units:
                    uid = unit.get("unit_id", "") or unit["name"]
                    utype = unit["type"]
                    strategy = overrides.get(uid) or DEFAULT_STRATEGY.get(utype, "0")
                    if is_evening:
                        strategy = evening_downgrade(strategy)
                    base = std_avg if "استديو" in utype else apt_avg
                    price = calc_price(base, strategy)
                    airbnb_update_price(airbnb_page, unit, price, today)
            try:
                context.storage_state(path=SESSION_FILE)
            except:
                pass
            browser.close()

    # ── نزل (Airbnb + Booking.com) ──────────────────────
    nuzul_ok = {}
    nuzul_err = []

    if NUZUL_PHONE and NUZUL_PASSWORD:
        try:
            nuzul_token = nuzul_login()
            if nuzul_token:
                for unit in UNITS:
                    if unit.get("manual_only") and not MANUAL_RUN:
                        continue
                    uid   = unit.get("unit_id", "") or unit["name"]
                    utype = unit["type"]
                    override_val = overrides.get(uid) or overrides.get(unit["name"])
                    if unit.get("manual_only") and not override_val:
                        continue
                    g_status = gathern_status.get(unit.get("unit_id",""))
                    if g_status in ("booked_guest", "blocked_manual"):
                        continue
                    strategy = override_val or DEFAULT_STRATEGY.get(utype, "0")
                    if is_evening and not unit.get("manual_only"):
                        strategy = evening_downgrade(strategy)
                    base  = std_avg if "استديو" in utype else apt_avg
                    price = calc_price(base, strategy)
                    status = nuzul_update_price(nuzul_token, unit, price, today)
                    direct_status = nuzul_update_direct_price(nuzul_token, unit, price, today)
                    if status == "ok" or direct_status == "ok":
                        nuzul_ok[uid] = price
                    if status == "err":
                        nuzul_err.append(unit["name"])
        except Exception as e:
            print(f"نزل خطأ: {e}")

    # ── بناء الرسالة الموحّدة ──────────────────────────
    time_label = "منتصف الليل - إتاحة" if is_midnight_release else ("مساء" if is_evening else now_str)
    sep = "━━━━━━━━━━━━━━━"

    ok_lines = []
    for unit, price in ok_rows:
        uid = unit.get("unit_id","") or unit["name"]
        nuzul_badge = " 🟡" if uid in nuzul_ok else ""
        suffix = " 🔓" if gathern_status.get(unit.get("unit_id","")) == "released" else ""
        ok_lines.append(f"✅ {unit['name']} ← {price} ر.س{nuzul_badge}{suffix}")

    nz_updated = len(nuzul_ok)
    nz_err_count = len(nuzul_err)

    mj_line = ""
    if apt_avg_mj:
        mj_line = f"المجمعة — شقق: {apt_avg_mj} ر.س | إشغال: {data['majma'].get('occ_all',0)}%\n"
    msg = (
        f"📊 تحديث الأسعار — {time_label}\n{sep}\n"
        f"الخرج — شقق: {apt_avg} ر.س | استديوهات: {std_avg} ر.س\n"
        f"إشغال السوق: {data['occ_all']}% (شقق {data['occ_apt']}% · استديوهات {data['occ_studio']}%)\n"
        f"{mj_line}"
        f"{sep}\n"
        f"🟣 قاذران — متاحة ومحدّثة ({len(ok_lines)})\n"
        + "\n".join(ok_lines)
    )

    if skip_rows:
        msg += f"\n─ ─ ─ ─ ─ ─ ─\n⏭️ محجوزة أو مغلقة ({len(skip_rows)})\n" + "\n".join(skip_rows)

    if err_rows:
        msg += f"\n─ ─ ─ ─ ─ ─ ─\n⚠️ أخطاء ({len(err_rows)})\n" + "\n".join(err_rows)

    if nuzul_err:
        msg += f"\n─ ─ ─ ─ ─ ─ ─\n🟡 نزل أخطاء: " + " · ".join(nuzul_err)

    summary = f"🟣{updated_count}✅"
    if released_count:
        summary += f" 🔓{released_count}"
    summary += f" · 🟡{nz_updated}✅"
    if skip_rows:
        summary += f" · ⏭️{len(skip_rows)}"
    if err_rows or nz_err_count:
        summary += f" · ❌{len(err_rows)+nz_err_count}"

    msg += f"\n{sep}\n{summary}"

    send_telegram(msg)
    print("انتهى التحديث الكامل!")

if __name__ == "__main__":
    main()
