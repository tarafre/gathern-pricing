import os, requests, json
tok = os.environ.get("GB_TOKEN","")
URL = "https://msapi.gathern.co/pricing/api/v1/pricing/dates/update"
G = "https://msapi.gathern.co/pricing/api/v1/pricing/"
import datetime
today = (datetime.datetime.utcnow()+datetime.timedelta(hours=3)).strftime("%Y-%m-%d")
uid = "242505"
H0 = {"Authorization": f"Bearer {tok}", "Origin": "https://business.gathern.co", "Referer": "https://business.gathern.co/"}
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
r = requests.get(G, headers=H0, params={"unit_id":uid,"date":today}, timeout=20)
print("A GET python-UA:", r.status_code, r.text[:120].replace("\n"," "))
cur = None
try: cur = int(float(r.json()["data"]["price"]))
except Exception: pass
r2 = requests.get(G, headers={**H0,"User-Agent":UA,"Accept":"application/json"}, params={"unit_id":uid,"date":today}, timeout=20)
print("B GET browser-UA:", r2.status_code, r2.text[:120].replace("\n"," "))
if cur is None:
    try: cur = int(float(r2.json()["data"]["price"]))
    except Exception: cur = None
print("current price:", cur)
if cur:
    for label,h in [("C PUT python-UA",{**H0,"Content-Type":"application/json"}),
                    ("D PUT browser-UA",{**H0,"Content-Type":"application/json","User-Agent":UA,"Accept":"application/json, text/plain, */*","Accept-Language":"ar,en;q=0.9","sec-fetch-site":"same-site","sec-fetch-mode":"cors","sec-fetch-dest":"empty"})]:
        r3 = requests.put(URL, headers=h, json={"unit_id":uid,"dates":{today:cur}}, timeout=20)
        print(label, r3.status_code, r3.text[:120].replace("\n"," "))
# E: real chromium
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    pg = b.new_context(user_agent=UA).new_page()
    try:
        resp = pg.goto("https://business.gathern.co/login", timeout=45000)
        print("E goto:", resp.status if resp else None)
    except Exception as e:
        print("E goto err:", e)
    res = pg.evaluate("""async ([tok,uid,today,cur])=>{
      const r = await fetch('https://msapi.gathern.co/pricing/api/v1/pricing/dates/update',{method:'PUT',headers:{'Authorization':'Bearer '+tok,'Content-Type':'application/json'},body:JSON.stringify({unit_id:uid,dates:{[today]:cur}})});
      return r.status+' '+(await r.text()).slice(0,120)}""", [tok,uid,today,cur or 134])
    print("E PUT in-browser:", res)
    b.close()
