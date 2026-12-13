import sqlite3
import time
import uuid
from datetime import datetime, timezone

import stripe
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.config import (
    STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET,
    PRICE_VERIFIED_FIX, PRICE_FAILED_ATTEMPT, BASE_URL,
)

stripe.api_key = STRIPE_SECRET_KEY
app = FastAPI()
DB = "veribill.db"


def q(sql, args=(), one=False):
    con = sqlite3.connect(DB, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(sql, args).fetchall()
        con.commit()
        if one:
            return rows[0] if rows else None
        return rows
    finally:
        con.close()


q("CREATE TABLE IF NOT EXISTS events (id TEXT PRIMARY KEY)")
q("CREATE TABLE IF NOT EXISTS sessions (sid TEXT PRIMARY KEY, clock_id TEXT, customer_id TEXT)")
q("CREATE TABLE IF NOT EXISTS runs (run_id TEXT PRIMARY KEY, sid TEXT, result TEXT, "
  "summary TEXT, at INTEGER, invoice TEXT, credited INTEGER DEFAULT 0)")


def fmt(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def need_session(request):
    sid = request.cookies.get("sid")
    row = q("SELECT * FROM sessions WHERE sid=?", (sid,), one=True) if sid else None
    if not row:
        raise HTTPException(400, "Click 'Sign up' first.")
    return row


def active_sub(customer_id):
    subs = stripe.Subscription.list(customer=customer_id, status="active").data
    return subs[0] if subs else None


def need_sub(row):
    sub = active_sub(row["customer_id"])
    if not sub:
        raise HTTPException(400, "Finish the Checkout payment first (Sign up).")
    return sub


def period_end(sub):
    item = sub["items"]["data"][0]
    return getattr(item, "current_period_end", None) or getattr(sub, "current_period_end", None)


def wait_clock(clock_id, timeout=90):
    end = time.time() + timeout
    while time.time() < end:
        c = stripe.test_helpers.TestClock.retrieve(clock_id)
        if c.status == "ready":
            return c
        time.sleep(2)
    raise HTTPException(504, "The test clock is slow. Wait a moment and try again.")


def advance(clock_id, to_ts):
    stripe.test_helpers.TestClock.advance(clock_id, frozen_time=int(to_ts))
    return wait_clock(clock_id)


def build_memo(sid, invoice_id):
    rows = q("SELECT * FROM runs WHERE sid=? AND (invoice IS NULL OR invoice=?) "
             "ORDER BY at, rowid", (sid, invoice_id))
    ok = [f'{r["run_id"]} ({r["summary"]})' for r in rows if r["result"] == "verified"]
    bad = [f'{r["run_id"]} ({r["summary"]})' for r in rows if r["result"] != "verified"]
    q("UPDATE runs SET invoice=? WHERE sid=? AND invoice IS NULL", (invoice_id, sid))
    return (f"Verified fixes ({len(ok)}): " + (", ".join(ok) or "none")
            + " | Failed attempts (" + str(len(bad)) + "): " + (", ".join(bad) or "none"))


# ---------------- webhook ----------------

def on_invoice_created(inv):
    if inv.get("status") != "draft" or inv.get("billing_reason") != "subscription_cycle":
        print("skip invoice", inv["id"], inv.get("status"), inv.get("billing_reason"))
        return
    row = q("SELECT * FROM sessions WHERE customer_id=?", (inv.get("customer"),), one=True)
    if not row:
        print("no demo session for customer", inv.get("customer"))
        return
    memo = build_memo(row["sid"], inv["id"])
    stripe.Invoice.modify(inv["id"], description=memo)
    print("memo written on", inv["id"], ":", memo)


def handle(event):
    obj = event["data"]["object"].to_dict()
    if event["type"] == "invoice.created":
        on_invoice_created(obj)
    elif event["type"] == "invoice.paid":
        print("invoice paid:", obj["id"], "amount:", obj["amount_paid"])
    else:
        print("event:", event["type"])


@app.post("/webhook")
async def webhook(request: Request):
    payload = await request.body()
    sig = request.headers.get("stripe-signature", "")
    try:
        event = stripe.Webhook.construct_event(payload, sig, STRIPE_WEBHOOK_SECRET)
    except Exception:
        raise HTTPException(status_code=400, detail="bad signature")
    if q("SELECT 1 FROM events WHERE id=?", (event["id"],), one=True):
        return {"status": "duplicate"}
    handle(event)
    q("INSERT INTO events (id) VALUES (?)", (event["id"],))
    return {"status": "ok"}


@app.get("/health")
def health():
    return {"status": "ok", "secret_loaded": bool(STRIPE_WEBHOOK_SECRET)}


# ---------------- demo API (plain def = runs in a thread) ----------------

RUNS = {
    "good": ("verified", "5/5 visible, 2/2 hidden", "veribill_verified_fix", "fix"),
    "fail": ("failed", "3/5 visible, 0/2 hidden", "veribill_failed_attempt", "attempt"),
    "cheat": ("cheat", "5/5 visible, 0/2 hidden - hardcoded answers caught",
              "veribill_failed_attempt", "attempt"),
}


@app.post("/api/signup")
def signup():
    clock = stripe.test_helpers.TestClock.create(
        frozen_time=int(time.time()), name="veribill_demo_clock")
    sid = uuid.uuid4().hex
    customer = stripe.Customer.create(
        name="veribill_uk_saas_customer",
        email=f"veribill-{sid[:6]}@example.com",
        test_clock=clock.id,
        metadata={"team": "veribill"},
    )
    session = stripe.checkout.Session.create(
        customer=customer.id,
        mode="subscription",
        line_items=[{"price": PRICE_VERIFIED_FIX}, {"price": PRICE_FAILED_ATTEMPT}],
        success_url=BASE_URL + "/success",
        cancel_url=BASE_URL + "/",
    )
    q("INSERT INTO sessions (sid, clock_id, customer_id) VALUES (?,?,?)",
      (sid, clock.id, customer.id))
    resp = JSONResponse({"url": session.url})
    resp.set_cookie("sid", sid, httponly=True, samesite="lax", max_age=7 * 86400)
    return resp


@app.get("/success")
def success():
    return RedirectResponse("/")


from app.runner import evaluate, CANNED


def bill_run(row, source):
    need_sub(row)
    res = evaluate(source)
    clock = stripe.test_helpers.TestClock.retrieve(row["clock_id"])
    run_id = "run_" + uuid.uuid4().hex[:8]
    ok = res["verdict"] == "verified"
    stripe.billing.MeterEvent.create(
        event_name="veribill_verified_fix" if ok else "veribill_failed_attempt",
        payload={"stripe_customer_id": row["customer_id"], "value": "1"},
        identifier=f"{run_id}:" + ("fix" if ok else "attempt"),
        timestamp=clock.frozen_time,
    )
    q("INSERT INTO runs (run_id, sid, result, summary, at) VALUES (?,?,?,?,?)",
      (run_id, row["sid"], res["verdict"], res["summary"], clock.frozen_time))
    if ok:
        return f"{run_id}: fix verified by hidden tests ({res['summary']}). $100.00 will be billed."
    if res["verdict"] == "caught":
        return (f"{run_id}: CAUGHT. The patch passes the visible tests but fails the hidden "
                f"ones ({res['summary']}). No fix fee, only the $1.00 attempt.")
    return f"{run_id}: fix failed ({res['summary']}). Only the $1.00 attempt is billed."


from app.agent import ask_gemini


@app.post("/api/run/ai")
def run_ai(request: Request):
    row = need_session(request)
    try:
        src = ask_gemini()
    except Exception as e:
        raise HTTPException(502, "The AI call failed: " + str(e))
    return {"message": "Gemini wrote a fix. " + bill_run(row, src) + "\n\nCode written by the AI:\n" + src}


@app.post("/api/run/{kind}")
def run(kind: str, request: Request):
    if kind not in CANNED:
        raise HTTPException(404, "unknown run type")
    row = need_session(request)
    return {"message": bill_run(row, CANNED[kind])}


def wait_usage(row, sub, expected, timeout=150):
    end = time.time() + timeout
    while time.time() < end:
        inv = stripe.Invoice.create_preview(customer=row["customer_id"], subscription=sub.id)
        if abs(inv.total / 100 - expected) < 0.001:
            return True
        time.sleep(5)
    return False


@app.post("/api/skip")
def skip(request: Request):
    row = need_session(request)
    sub = need_sub(row)
    end_ts = period_end(sub)
    c = stripe.test_helpers.TestClock.retrieve(row["clock_id"])
    target = min(c.frozen_time + 25 * 86400, end_ts - 3 * 86400)
    if target <= c.frozen_time + 3600:
        raise HTTPException(400, "The demo clock is already near the end of the month. "
                                 "Click 'Close the month'.")
    advance(row["clock_id"], target)
    return {"message": f"Skipped ahead. Demo clock: {fmt(target)}. Billing month ends {fmt(end_ts)}."}


@app.post("/api/month")
def month(request: Request):
    row = need_session(request)
    sub = need_sub(row)
    log = []
    pend = q("SELECT result FROM runs WHERE sid=? AND invoice IS NULL", (row["sid"],))
    expected = sum(10000 if r["result"] == "verified" else 100 for r in pend) / 100
    if not wait_usage(row, sub, expected):
        raise HTTPException(409, "Stripe is still counting the usage. Wait a minute and click again.")
    log.append(f"Usage counted by Stripe: ${expected:.2f}")

    c = advance(row["clock_id"], period_end(sub) + 60)
    log.append("Billing month ended. Stripe created the draft invoice.")

    draft = None
    for _ in range(15):
        for i in stripe.Invoice.list(customer=row["customer_id"], limit=5).data:
            if i.status == "draft":
                draft = i
                break
        if draft:
            break
        time.sleep(2)
    if not draft:
        raise HTTPException(500, "No draft invoice appeared. Try 'Close the month' again.")

    memo = draft.description
    for _ in range(10):
        if memo:
            break
        time.sleep(2)
        memo = stripe.Invoice.retrieve(draft.id).description
    if memo:
        log.append("Webhook wrote the proof memo on the draft invoice.")
    else:
        stripe.Invoice.modify(draft.id, description=build_memo(row["sid"], draft.id))
        log.append("The webhook did not answer in time, so the app wrote the memo itself.")

    advance(row["clock_id"], c.frozen_time + 7200)
    paid = None
    for _ in range(20):
        inv = stripe.Invoice.retrieve(draft.id)
        if inv.status == "paid":
            paid = inv
            break
        time.sleep(2)
    if paid:
        log.append(f"Invoice paid. Total ${paid.total / 100:.2f}, charged ${paid.amount_due / 100:.2f}.")
    else:
        log.append("Invoice is finalized but not marked paid yet. Refresh in a moment.")
    return {"log": log}


@app.post("/api/regress")
def regress(request: Request):
    row = need_session(request)
    cand = q("SELECT * FROM runs WHERE sid=? AND result='verified' AND invoice IS NOT NULL "
             "AND credited=0 ORDER BY at DESC, rowid DESC LIMIT 1", (row["sid"],))
    if not cand:
        raise HTTPException(400, "No paid, verified fix to claim the warranty on. "
                                 "Make a good fix and close the month first.")
    r = cand[0]
    c = stripe.test_helpers.TestClock.retrieve(row["clock_id"])
    days = (c.frozen_time - r["at"]) / 86400
    if days > 7:
        raise HTTPException(400, f"{r['run_id']} is {days:.1f} days old. The warranty covers 7 days. "
                                 "Use 'Skip 25 days', make a fix, then close the month.")
    inv = stripe.Invoice.retrieve(r["invoice"])
    if inv.status != "paid":
        raise HTTPException(400, "That invoice is not paid yet.")
    note = stripe.CreditNote.create(
        invoice=inv.id,
        lines=[{"type": "custom_line_item", "description": f"VeriBill warranty: {r['run_id']}",
                "quantity": 1, "unit_amount": 10000}],
        credit_amount=10000,
        memo=f"Warranty credit: {r['run_id']} broke again within 7 days",
        reason="product_unsatisfactory",
        metadata={"run_id": r["run_id"]},
        idempotency_key=f"credit_{r['run_id']}",
    )
    q("UPDATE runs SET credited=1 WHERE run_id=?", (r["run_id"],))
    return {"message": f"Regression on {r['run_id']} ({days:.1f} days after the fix). "
                       f"Credit note {note.id}: $100.00 goes off the next bill."}


@app.get("/api/status")
def status(request: Request):
    sid = request.cookies.get("sid")
    row = q("SELECT * FROM sessions WHERE sid=?", (sid,), one=True) if sid else None
    if not row:
        return {"signed_up": False}
    cid = row["customer_id"]
    out = {"signed_up": True}
    out["clock"] = fmt(stripe.test_helpers.TestClock.retrieve(row["clock_id"]).frozen_time)
    out["runs"] = [dict(r) for r in q(
        "SELECT run_id, result, summary FROM runs WHERE sid=? ORDER BY at, rowid", (row["sid"],))]
    sub = active_sub(cid)
    out["subscribed"] = bool(sub)
    out["preview"] = None
    if sub:
        try:
            inv = stripe.Invoice.create_preview(customer=cid, subscription=sub.id)
            out["preview"] = {
                "lines": [{"d": l.description, "amount": l.amount / 100} for l in inv.lines.data],
                "total": inv.total / 100,
            }
        except Exception:
            pass
    out["credit"] = -stripe.Customer.retrieve(cid).balance / 100
    out["invoices"] = [{
        "id": i.id, "status": i.status, "total": i.total / 100, "due": i.amount_due / 100,
        "memo": i.description, "url": getattr(i, "hosted_invoice_url", None),
    } for i in stripe.Invoice.list(customer=cid, limit=5).data]
    return out


# ---------------- page ----------------

HTML = r"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>VeriBill</title>
<style>
:root{color-scheme:light}
body{font-family:system-ui,sans-serif;max-width:920px;margin:24px auto;padding:0 16px;color:#1a1a1a;background:#fff}
h1{margin:0}.sub{color:#555;margin:4px 0 14px}
button{padding:9px 14px;margin:4px 6px 4px 0;border:1px solid #444;border-radius:8px;background:#fff;cursor:pointer;font-size:14px}
button:hover{background:#eee}button:disabled{opacity:.4;cursor:wait}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-top:14px}
@media(max-width:700px){.grid{grid-template-columns:1fr}}
.card{border:1px solid #ccc;border-radius:10px;padding:12px 14px;overflow-x:auto}
.card h3{margin:0 0 8px;font-size:15px}
#log div{font-size:13px;padding:2px 0;font-family:monospace;white-space:pre-wrap}.bad{color:#b00020}.caught{color:#b00020;font-weight:bold;background:#fdecea;padding:4px;border-radius:4px}.ok{color:#0a6b2d;font-weight:bold}
.tag{font-size:12px;background:#fff3cd;padding:2px 8px;border-radius:6px}
table{width:100%;border-collapse:collapse;font-size:13px}td{padding:3px 4px;border-bottom:1px solid #eee;vertical-align:top}
</style></head><body>
<h1>VeriBill</h1>
<div class="card" style="margin:10px 0;background:#f4faf4"><b>For software teams in the US and UK.</b> Fixing one failing test costs an engineer about $500 of time (our estimate). With VeriBill you pay <b>$100</b> only when hidden tests prove the fix, and <b>$1</b> for a failed attempt.</div>
<div class="sub">An AI agent fixes your failing test. You pay only when hidden tests prove the fix, and Stripe credits you back if it breaks again within 7 days.
<span class="tag">Real AI agent (Gemini). Simulated clock and usage for the demo</span></div>
<div class="card">
<button onclick="call('/api/signup','Opening Stripe Checkout')">1. Sign up (UK test card)</button>
<button onclick="call('/api/run/ai','Asking Gemini to fix the bug')">2. Real AI fix (Gemini)</button>
<button onclick="call('/api/run/good','Running a good fix')">Sample good fix</button>
<button onclick="call('/api/run/fail','Running a failing fix')">Sample failing fix</button>
<button onclick="call('/api/run/cheat','Running a cheating fix')">Sample cheating fix</button><br>
<button onclick="call('/api/skip','Skipping ahead')">Skip 25 days</button>
<button onclick="call('/api/month','Closing the month (up to 2 minutes)')">3. Close the month</button>
<button onclick="openInvoice()">Open latest invoice</button>
<button onclick="call('/api/regress','Reporting a regression')">4. Regression detected</button>
<div id="state" style="margin-top:8px;font-size:13px;color:#555"></div>
</div>
<div class="grid">
<div class="card"><h3>Upcoming invoice (Stripe)</h3><div id="preview">-</div></div>
<div class="card"><h3>Fixes</h3><div id="runs">-</div></div>
<div class="card"><h3>Invoices</h3><div id="invoices">-</div></div>
<div class="card"><h3>What just happened</h3><div id="log"></div></div>
</div>
<script>
const $ = id => document.getElementById(id);
let invoices = [];
function esc(t){return String(t==null?'':t).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}
function money(n){return '$'+Number(n).toFixed(2);}
function log(msg,bad){const d=document.createElement('div');d.textContent=new Date().toLocaleTimeString()+'  '+msg;if(bad)d.className='bad';else if(msg.indexOf('CAUGHT')>=0)d.className='caught';else if(msg.indexOf('verified')>=0)d.className='ok';$('log').prepend(d);}
function setBusy(b){document.querySelectorAll('button').forEach(x=>x.disabled=b);}
async function call(path,label){
  setBusy(true);log(label+'...');
  try{
    const r=await fetch(path,{method:'POST'});const j=await r.json();
    if(!r.ok){log(j.detail||'Something went wrong',true);}
    else{(j.log||[j.message||'Done']).forEach(m=>log(m));if(j.url){location.href=j.url;return;}}
  }catch(e){log('Network error',true);}
  setBusy(false);refresh();
}
function openInvoice(){
  const i=invoices.find(x=>x.url);
  if(i)window.open(i.url,'_blank');else log('No finalized invoice yet. Close the month first.',true);
}
async function refresh(){
  let s;try{s=await (await fetch('/api/status')).json();}catch(e){return;}
  if(!s.signed_up){$('state').textContent='Not signed up yet. Click Sign up.';return;}
  invoices=s.invoices||[];
  $('state').textContent=(s.subscribed?'Subscribed':'Waiting for payment')+' | demo clock: '+s.clock+' | credit balance: '+money(s.credit||0);
  $('preview').innerHTML=s.preview?'<table>'+s.preview.lines.map(l=>'<tr><td>'+esc(l.d)+'</td><td>'+money(l.amount)+'</td></tr>').join('')+'<tr><td><b>Total</b></td><td><b>'+money(s.preview.total)+'</b></td></tr></table><div style="font-size:12px;color:#777;margin-top:6px">Stripe takes 1-2 minutes to count new usage.</div>':'Nothing yet.';
  $('runs').innerHTML=s.runs.length?'<table>'+s.runs.map(r=>'<tr><td>'+esc(r.run_id)+'</td><td>'+esc(r.result)+'</td><td>'+esc(r.summary)+'</td></tr>').join('')+'</table>':'No fixes yet.';
  $('invoices').innerHTML=invoices.length?'<table>'+invoices.map(i=>'<tr><td>'+esc(i.id.slice(-8))+'</td><td>'+esc(i.status)+'</td><td>'+money(i.total)+' (due '+money(i.due)+')</td></tr><tr><td colspan="3" style="color:#555">'+esc(i.memo||'no memo yet')+'</td></tr>').join('')+'</table>':'No invoices yet.';
}
setInterval(refresh,5000);refresh();
</script></body></html>"""


@app.get("/", response_class=HTMLResponse)
def home():
    return HTML
