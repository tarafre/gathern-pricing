import os, requests, json
requests.utils.default_user_agent = lambda name='x': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
tok = os.environ.get("GB_TOKEN","")
URL = "https://msapi.gathern.co/pricing/api/v1/pricing/dates/update"
G = "https://msapi.gathern.co/pricing/api/v1/pricing/"
import datetime
today = (datetime.datetime.utcnow()+datetime.timedelta(hours=3)).strftime("%Y-%m-%d")
uid = "242505"
H0 = {"Authorization": f"Bearer {tok}", "Origin": "https://business.gathern.co", "Referer": "https://business.gathern.co/"}
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
r = requests.get(G, headers=H0, params={"unit_id":uid,"date":today}, timeout=20)
print("A GET patched-default-UA:", r.status_code, r.text[:120].replace("\n"," "))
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
    for label,h in [("C PUT patched-default-UA",{**H0,"Content-Type":"application/json"}),
                    ("D PUT browser-UA",{**H0,"Content-Type":"application/json","User-Agent":UA,"Accept":"application/json, text/plain, */*","Accept-Language":"ar,en;q=0.9","sec-fetch-site":"same-site","sec-fetch-mode":"cors","sec-fetch-dest":"empty"})]:
        r3 = requests.put(URL, headers=h, json={"unit_id":uid,"dates":{today:cur}}, timeout=20)
        print(label, r3.status_code, r3.text[:120].replace("\n"," "))
