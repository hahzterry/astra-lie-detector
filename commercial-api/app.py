"""Payment-gated report API; no raw clip retention. Single replica, persistent SQLite."""
import os, json, time, hmac, hashlib, secrets, sqlite3, re, asyncio, tempfile, shutil
from pathlib import Path
from urllib.request import Request as URLRequest, urlopen
from urllib.parse import urlencode, urlparse
from fastapi import FastAPI, Request, HTTPException, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from engine import analyze
from contextlib import contextmanager

SECRET=os.getenv("STRIPE_SECRET_KEY","")
PRICE=os.getenv("STRIPE_PRICE_ID","")
WEBHOOK=os.getenv("STRIPE_WEBHOOK_SECRET","")
FRONT=os.getenv("FRONTEND_URL","").rstrip("/")
LIVE=os.getenv("ENABLE_LIVE_PAYMENTS","false").lower()=="true"
DATA=Path(os.getenv("DATA_DIR","./data")).resolve(); DATA.mkdir(parents=True,exist_ok=True)
DB=DATA/"reports.sqlite3"
TTL=86400
MAX_BYTES=25*1024*1024
MAX_ACTIVE=100
SLOTS=asyncio.Semaphore(2)
app=FastAPI(title="Astra Signals API",docs_url=None,redoc_url=None,openapi_url=None)
if FRONT:app.add_middleware(CORSMiddleware,allow_origins=[FRONT],allow_methods=["GET","POST"],allow_headers=["Authorization","Content-Type","X-Extension","X-Consent"],max_age=600)
def configured():
    return bool(re.fullmatch(r"price_[A-Za-z0-9_]+",PRICE) and SECRET.startswith(("sk_test_","sk_live_")) and WEBHOOK.startswith("whsec_") and urlparse(FRONT).scheme=="https" and urlparse(FRONT).netloc and not urlparse(FRONT).path and shutil.which("ffmpeg") and shutil.which("ffprobe") and (not SECRET.startswith("sk_live_") or LIVE))
@contextmanager
def db():
    conn=sqlite3.connect(DB,timeout=10);conn.row_factory=sqlite3.Row
    try:yield conn;conn.commit()
    finally:conn.close()
with db() as c:
    c.executescript("""PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS reports(id TEXT PRIMARY KEY,token_hash TEXT NOT NULL,created INTEGER NOT NULL,expires INTEGER NOT NULL,status TEXT NOT NULL,report TEXT,price TEXT,amount INTEGER,currency TEXT,session TEXT UNIQUE,checkout_url TEXT,paid_at INTEGER);
    CREATE TABLE IF NOT EXISTS quota(bucket TEXT PRIMARY KEY, count INTEGER NOT NULL,expires INTEGER NOT NULL);
    """)
def stripe(method,path,params=None,key=None):
    data=urlencode(params or {}).encode() if method=="POST" else None
    headers={"Authorization":"Bearer "+SECRET,"Content-Type":"application/x-www-form-urlencoded"}
    if key:headers["Idempotency-Key"]=key
    try:
        with urlopen(URLRequest("https://api.stripe.com/v1"+path,data=data,headers=headers,method=method),timeout=15) as res:return json.load(res)
    except Exception as exc:raise HTTPException(502,"Payment provider temporarily unavailable.") from exc
def quote():
    if not configured():raise HTTPException(503,"Payments are not configured.")
    price=stripe("GET","/prices/"+PRICE)
    if not price.get("active") or price.get("type")!="one_time" or price.get("currency")!="usd" or not isinstance(price.get("unit_amount"),int) or price["unit_amount"]<=0:raise HTTPException(503,"Configure an active one-time USD Price.")
    return price["unit_amount"],price["currency"]
def purge():
    now=int(time.time())
    with db() as c:
        c.execute("DELETE FROM reports WHERE expires<?",(now,))
        c.execute("DELETE FROM quota WHERE expires<?",(now,))
@app.on_event("startup")
async def start_cleanup():
    purge()
    with db() as c:
        # If this single-replica service restarted during an unpaid computation,
        # no checkout could have been issued. Clear that abandoned reservation.
        c.execute("DELETE FROM reports WHERE status='processing'")
    async def loop():
        while True:
            await asyncio.sleep(300)
            await asyncio.to_thread(purge)
    app.state.cleanup_task=asyncio.create_task(loop())
@app.on_event("shutdown")
async def stop_cleanup():
    if hasattr(app.state,"cleanup_task"):
        app.state.cleanup_task.cancel()
def clean_id(j):
    if not re.fullmatch(r"[a-f0-9]{32}",j):raise HTTPException(404,"Report not found.")
def authorized(j,auth):
    clean_id(j)
    if not auth or not auth.startswith("Bearer "):raise HTTPException(401,"Report access key required.")
    with db() as c:r=c.execute("SELECT * FROM reports WHERE id=? AND expires>?",(j,int(time.time()))).fetchone()
    if not r or not hmac.compare_digest(r["token_hash"],hashlib.sha256(auth[7:].encode()).hexdigest()):raise HTTPException(404,"Report not found.")
    return r
def paid_session(s,r):
    return bool(s.get("id")==r["session"] and s.get("mode")=="payment" and s.get("status")=="complete" and s.get("payment_status")=="paid" and s.get("client_reference_id")==r["id"] and s.get("metadata",{}).get("report_id")==r["id"] and s.get("amount_total")==r["amount"] and s.get("currency")==r["currency"])
def mark_paid(s):
    with db() as c:
        r=c.execute("SELECT * FROM reports WHERE session=?",(s.get("id"),)).fetchone()
        if r and paid_session(s,r):
            c.execute("UPDATE reports SET status='paid',paid_at=COALESCE(paid_at,?) WHERE id=? AND status='ready'",(int(time.time()),r["id"]))
            return True
    return False
@app.middleware("http")
async def private_headers(request,call_next):
    response=await call_next(request)
    response.headers["Cache-Control"]="no-store"
    response.headers["X-Content-Type-Options"]="nosniff"
    return response
@app.get("/health")
def health():return {"ok":True,"payments_configured":configured()}
@app.get("/config")
def config():
    try:amount,currency=quote()
    except HTTPException:return {"available":False,"max_seconds":60,"max_mb":25}
    return {"available":True,"amount":amount,"currency":currency,"test_mode":SECRET.startswith("sk_test_"),"max_seconds":60,"max_mb":25}
@app.post("/reports")
async def create_report(request:Request,x_extension:str=Header(""),x_consent:str=Header("")):
    if x_consent!="yes":raise HTTPException(400,"Confirm permission and processing consent.")
    amount,currency=await asyncio.to_thread(quote)
    ext=x_extension.lower()
    if ext not in ("mp4","mov","m4v","webm","mkv","avi"):raise HTTPException(400,"Supported formats: MP4, MOV, M4V, WebM, MKV, AVI.")
    try: size=int(request.headers.get("content-length","0"))
    except ValueError:raise HTTPException(400,"Invalid upload.")
    if size>MAX_BYTES:raise HTTPException(413,"Video is larger than 25 MB.")
    purge()
    if SLOTS.locked():raise HTTPException(429,"Analysis capacity is busy. Try again shortly.")
    now=int(time.time())
    # Use direct peer, not untrusted forwarded IP. Global quota also bounds anonymous usage.
    ip=request.client.host if request.client else "unknown"
    bucket=hashlib.sha256((ip+str(now//3600)).encode()).hexdigest()
    j=secrets.token_hex(16);token=secrets.token_urlsafe(32)
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        if c.execute("SELECT count(*) FROM reports WHERE status IN ('processing','ready')").fetchone()[0]>=MAX_ACTIVE:raise HTTPException(429,"Report capacity is full. Try later.")
        q=c.execute("SELECT count FROM quota WHERE bucket=?",(bucket,)).fetchone()
        if q and q[0]>=10:raise HTTPException(429,"Hourly upload limit reached.")
        c.execute("INSERT INTO quota VALUES(?,?,?) ON CONFLICT(bucket) DO UPDATE SET count=count+1",(bucket,1,now+3600))
        c.execute("INSERT INTO reports(id,token_hash,created,expires,status,price,amount,currency) VALUES(?,?,?,?,?,?,?,?)",(j,hashlib.sha256(token.encode()).hexdigest(),now,now+TTL,"processing",PRICE,amount,currency))
    try:
        async with SLOTS:
            with tempfile.TemporaryDirectory(prefix="astra-upload-") as d:
                path=Path(d)/("clip."+ext);total=0
                with path.open("wb") as f:
                    async with asyncio.timeout(45):
                        async for chunk in request.stream():
                            total+=len(chunk)
                            if total>MAX_BYTES:raise HTTPException(413,"Video is larger than 25 MB.")
                            f.write(chunk)
                if not total:raise HTTPException(400,"Empty upload.")
                try:report=await asyncio.to_thread(analyze,path)
                except Exception as exc:raise HTTPException(422,"Could not analyze the clip. Use a supported, playable video up to 60 seconds.") from exc
            with db() as c:c.execute("UPDATE reports SET status='ready',report=? WHERE id=?",(json.dumps(report,allow_nan=False,separators=(",",":")),j))
    except BaseException:
        with db() as c:c.execute("DELETE FROM reports WHERE id=?",(j,))
        raise
    return {"id":j,"access_token":token,"status":"ready","amount":amount,"currency":currency,"expires_at":now+TTL}
@app.post("/reports/{j}/checkout")
def checkout(j:str,authorization:str=Header("")):
    r=authorized(j,authorization)
    if r["status"]=="paid":return {"paid":True}
    if r["status"]!="ready":raise HTTPException(409,"Report not ready.")
    if r["session"]:
        s=stripe("GET","/checkout/sessions/"+r["session"])
        if paid_session(s,r):mark_paid(s);return {"paid":True}
        if s.get("status")=="open" and s.get("url"):return {"url":s["url"]}
        raise HTTPException(409,"Checkout expired. Create a new report.")
    if r["expires"]-int(time.time())<1900:raise HTTPException(409,"Report expires soon. Create a new report.")
    # Exact same params on retries; Stripe idempotency key is scoped to report.
    expiry=r["created"]+3600
    if expiry-int(time.time())<1800:raise HTTPException(409,"Checkout window expired. Create a new report.")
    s=stripe("POST","/checkout/sessions",{"mode":"payment","line_items[0][price]":r["price"],"line_items[0][quantity]":1,"payment_method_types[0]":"card","client_reference_id":j,"metadata[report_id]":j,"success_url":FRONT+"/?checkout=success","cancel_url":FRONT+"/?checkout=cancel","expires_at":expiry},key="astra-report-"+j)
    if not s.get("id") or not s.get("url"):raise HTTPException(502,"Unable to open checkout.")
    with db() as c:c.execute("UPDATE reports SET session=?,checkout_url=? WHERE id=? AND (session IS NULL OR session=?)",(s["id"],s["url"],j,s["id"]))
    return {"url":s["url"]}
@app.get("/reports/{j}")
def get_report(j:str,authorization:str=Header("")):
    r=authorized(j,authorization)
    if r["status"]!="paid" and r["session"]:
        s=stripe("GET","/checkout/sessions/"+r["session"])
        if mark_paid(s):r=authorized(j,authorization)
    out={"status":r["status"],"amount":r["amount"],"currency":r["currency"],"expires_at":r["expires"]}
    if r["status"]=="paid":out["report"]=json.loads(r["report"])
    return out
@app.post("/stripe/webhook")
async def webhook(request:Request,stripe_signature:str=Header("")):
    if not WEBHOOK:raise HTTPException(503,"Webhook not configured.")
    raw=await request.body()
    if len(raw)>262144:raise HTTPException(413,"Event too large.")
    try:
        parts=stripe_signature.split(",");ts=next(p[2:] for p in parts if p.startswith("t="));sigs=[p[3:] for p in parts if p.startswith("v1=")]
        expected=hmac.new(WEBHOOK.encode(),ts.encode()+b"."+raw,hashlib.sha256).hexdigest()
        if abs(time.time()-int(ts))>300 or not any(hmac.compare_digest(expected,x) for x in sigs):raise ValueError()
        event=json.loads(raw)
    except Exception:raise HTTPException(400,"Invalid Stripe signature.")
    if event.get("type") in ("checkout.session.completed","checkout.session.async_payment_succeeded"):
        session=event.get("data",{}).get("object",{})
        # Retrieve authoritative state with server secret; never trust browser redirects.
        if re.fullmatch(r"cs_[A-Za-z0-9_]+",session.get("id","")):
            s=await asyncio.to_thread(stripe,"GET","/checkout/sessions/"+session["id"])
            mark_paid(s)
    return {"received":True}
