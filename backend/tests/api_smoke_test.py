"""API smoke tests for the operations service (roles, approval gate, shelters, Home-Watch, reports).
Run a FRESH backend first:  OPS_DB_PATH=/tmp/ops_test.db uvicorn app.main:app --port 8000
Then:  OPS_DB_PATH=/tmp/ops_test.db python tests/api_smoke_test.py   (exit code 1 if any check fails)
"""
import json, urllib.request, urllib.error, io, uuid
B="http://localhost:8000"
def call(method, path, body=None, user=None, files=None, form=None):
    h={}
    if user: h["X-User-Id"]=user
    data=None
    if files is not None:
        bd=uuid.uuid4().hex; parts=[]
        for k,v in (form or {}).items(): parts.append(f'--{bd}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        for k,(fn,b) in files.items(): parts.append(f'--{bd}\r\nContent-Disposition: form-data; name="{k}"; filename="{fn}"\r\nContent-Type: image/jpeg\r\n\r\n'.encode()+b+b"\r\n")
        parts.append(f'--{bd}--\r\n'.encode()); data=b"".join(parts); h["Content-Type"]=f"multipart/form-data; boundary={bd}"
    elif body is not None:
        data=json.dumps(body).encode(); h["Content-Type"]="application/json"
    r=urllib.request.Request(B+path,data=data,method=method,headers=h)
    try:
        with urllib.request.urlopen(r) as x: return x.status, json.loads(x.read())
    except urllib.error.HTTPError as e:
        try: return e.code, json.loads(e.read())
        except Exception: return e.code, None
FAILS=[]
def ok(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ")+name, extra)
    if not cond: FAILS.append(name)
    return cond
from PIL import Image
def img(color=(40,90,160)):
    b=io.BytesIO(); Image.new("RGB",(64,64),color).save(b,"JPEG"); return b.getvalue()

s,_=call("POST","/api/agents/run",{}); ok("anon cannot run agents", s==401, s)
s,_=call("POST","/api/agents/run",{},"u-ayesha"); ok("citizen cannot run agents", s==403, s)
s,r=call("POST","/api/agents/run",{"force_level":"Severe","city_ids":["sukkur","lahore"]},"u-farhan"); ok("officer runs agents", s==200, (s, r if s!=200 else [(x['city'],x['result']) for x in r['results']], r.get('engine') if s==200 else ''))
drafts=call("GET","/api/alerts/drafts?status=pending",None,"u-farhan")[1]; ok("drafts pending", len(drafts)>=1, len(drafts))
d=drafts[0]; print(d["title_en"],"|",d["title_ur"]); print(d["body_en"]); print(d["body_ur"])
s,r=call("POST",f"/api/alerts/drafts/{d['id']}/send",{}, "u-farhan"); ok("unapproved send BLOCKED", s==403, (s,r))
s,r=call("POST",f"/api/alerts/drafts/{d['id']}/approve",{}, "u-bilal"); ok("volunteer cannot approve", s==403)
s,r=call("PATCH",f"/api/alerts/drafts/{d['id']}",{"body_en":"hi"},"u-farhan"); ok("edit that breaks rules reports failure", s==200 and not r["checks_pass"], r.get("checks_pass"))
s,r=call("POST",f"/api/alerts/drafts/{d['id']}/approve",{}, "u-farhan"); ok("approve of failing draft refused", s==422, (s,r))
s,r=call("PATCH",f"/api/alerts/drafts/{d['id']}",{"body_en":f"Flood risk in {d['city_name']} is SEVERE ({int(round(d['probability']*100))}%). Move to a shelter now. Rescue 1122.","body_ur":d["body_ur"]},"u-farhan"); ok("valid edit passes", s==200 and r["checks_pass"], r)
s,r=call("POST",f"/api/alerts/drafts/{d['id']}/approve",{}, "u-farhan"); ok("approve sends", s==200 and r.get("sent"), r)
s,r=call("GET","/api/alerts/banners"); ok("banner live", any(b["id"]==d["id"] for b in r), len(r))
s,r=call("GET","/api/alerts/inbox",None,"u-imran"); ok("citizen inbox gets alert", s==200 and len(r)>=1 and r[0]["body"], r[0]["body"][:60] if r else r)
d2=drafts[1] if len(drafts)>1 else None
if d2:
    s,r=call("POST",f"/api/alerts/drafts/{d2['id']}/reject",{"reason":"Duplicate of PMD notice"},"u-farhan"); ok("reject works", s==200)
    s,r=call("POST",f"/api/alerts/drafts/{d2['id']}/send",{},"u-farhan"); ok("rejected send BLOCKED", s==403)
# DB-level gate: raw SQL
import sqlite3, os; c=sqlite3.connect(os.environ.get("OPS_DB_PATH","/tmp/ops_test.db"))
try: c.execute("insert into deliveries(draft_id,channel,status,created_at) values(?,?,?,?)",(d2["id"] if d2 else "x","in_app","sent","now")); ok("DB trigger blocks raw insert", False)
except Exception as e: ok("DB trigger blocks raw insert", "APPROVAL_GATE" in str(e), e)
finally: c.rollback(); c.close()
s,r=call("POST","/api/metrics/selftest",{}, "u-farhan"); ok("selftest", s==200 and r["unapproved_blocked"]==12, r)
hh={"size":5,"elderly":1,"disabled":0,"children":2,"vehicle":False,"livestock":0}
# shelters
s,r=call("GET","/api/shelters",None,"u-farhan"); tok=r[0]["token"]; ok("shelters with tokens for officer", s==200 and tok, len(r))
s,r=call("POST",f"/api/checkin/{tok}",{"people":3},"u-ayesha"); ok("checkin", s==200, r)
s,r=call("POST",f"/api/checkin/{tok}",{"people":3},"u-ayesha"); ok("double checkin refused", s==409)
s,r=call("POST",f"/api/checkin/{tok}",{"people":3},None); ok("anon checkin refused", s==401)
s,r=call("POST",f"/api/checkout/{tok}",{},"u-ayesha"); ok("checkout", s==200, r)
sid=call("GET","/api/shelters")[1][0]["id"]
s,r=call("POST",f"/api/shelters/{sid}/condition",{"kind":"water_out"},"u-sana"); ok("unverified volunteer refused", s==403)
s,r=call("POST",f"/api/shelters/{sid}/condition",{"kind":"water_out","note":"tank empty"},"u-bilal"); ok("verified volunteer reports", s==200)
# home-watch
s,r=call("POST","/api/patrols",{"home_id":"h-2","lat":27.6911,"lon":68.8805,"status":"ok"},"u-sana"); ok("unverified patrol refused", s==403)
s,r=call("POST","/api/patrols",{"home_id":"h-2","lat":27.70,"lon":68.90,"status":"ok"},"u-bilal"); ok("far patrol flagged", s==200 and r["ok"] is False, r)
s,r=call("POST","/api/patrols",{"home_id":"h-2","lat":27.6912,"lon":68.8806,"status":"ok","note":"Door locked"},"u-bilal"); ok("good patrol", s==200 and r["ok"], r)
s,r=call("POST","/api/patrols",{"home_id":"h-2","lat":27.6912,"lon":68.8806},"u-bilal"); ok("rate limited", s==429)
s,r=call("GET","/api/homes/h-2/patrols",None,"u-imran"); ok("owner sees only geo-ok", s==200 and all(x["geo_ok"] for x in r) and len(r)==1, len(r))
s,r=call("GET","/api/homes/h-2/patrols",None,"u-ayesha"); ok("other citizen refused", s==403)
# reports
s,r=call("POST","/api/reports",None,"u-ayesha",files={"file":("a.jpg",img())},form={"lat":27.7,"lon":68.86,"description":"water in street"}); print("report1",s,r.get("verdict"),r.get("score"),r.get("hard_failures"),r.get("cnn"))
s,r=call("POST","/api/reports",None,"u-imran",files={"file":("a.jpg",img())},form={"lat":27.7,"lon":68.86}); print("dup",s,r.get("verdict"),r.get("hard_failures"))
s,r=call("POST","/api/reports",None,"u-imran",files={"file":("b.jpg",img((200,10,10)))},form={"lat":27.7,"lon":68.86,"taken_at":"2020-01-01T00:00:00Z"}); print("old",s,r.get("verdict"),r.get("hard_failures"))
s,r=call("GET","/api/reports/evaluation"); print(json.dumps(r)[:400])
s,r=call("GET","/api/metrics"); 
for m in r: print(m["id"],m["status"],m["measured"][:160])
s,r=call("GET","/api/admin/summary",None,"u-asjid"); print(r)
s,r=call("PATCH","/api/admin/users/u-sana",{"volunteer_verified":True},"u-farhan"); ok("officer verifies volunteer", s==200)
s,r=call("PATCH","/api/admin/users/u-sana",{"role":"admin"},"u-farhan"); ok("officer cannot change roles", s==403)

# citizen photos (staff only)
s,rs=call("GET","/api/reports",None,"u-farhan"); ok("staff list has reporter label and photo flag", s==200 and rs and rs[0].get("reporter_role") and rs[0].get("has_photo"), rs[0].get("reporter") if rs else None)
rid=rs[0]["id"]
s,r=call("GET","/api/reports",None,"u-ayesha"); ok("citizen list hides reporter identity", s==200 and all(x["reporter"]=="Citizen" and "reporter_email" not in x for x in r))
def raw(path,user=None):
    h={"X-User-Id":user} if user else {}
    try:
        with urllib.request.urlopen(urllib.request.Request(B+path,headers=h)) as x: return x.status, x.read()
    except urllib.error.HTTPError as e: return e.code, b""
st,_=raw(f"/api/reports/{rid}/photo"); ok("photo needs sign-in", st==401, st)
st,_=raw(f"/api/reports/{rid}/photo","u-ayesha"); ok("citizen cannot open photos", st==403, st)
st,b=raw(f"/api/reports/{rid}/photo","u-farhan"); ok("officer can open the photo", st==200 and b[:2]==b"\xff\xd8", st)
s,r=call("POST",f"/api/reports/{rid}/photo-check",{"p_flood":0.93,"verdict":"flood"},"u-ayesha"); ok("citizen cannot save a photo check", s==403, s)
s,r=call("POST",f"/api/reports/{rid}/photo-check",{"p_flood":0.93,"verdict":"flood"},"u-farhan"); ok("officer saves a photo check", s==200, r)
s,r=call("GET","/api/extent"); ok("extent map lists flooded photo points", s==200 and r["count"]>=1, r.get("count"))
import sys
print("\n%d failed" % len(FAILS), FAILS)
sys.exit(1 if FAILS else 0)
