import asyncio, hashlib, hmac, json, math, os, time, uuid
from fastapi import FastAPI, Request, Header
from fastapi.responses import JSONResponse, StreamingResponse
import jwt

app = FastAPI(title="Tomato Live")
SECRET = os.getenv("JWT_SECRET", "dev-secret")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "whsec_aiopen_r2_test")
ENABLE_EVAL = os.getenv("ENABLE_EVAL", "true") == "true"

users, orders, riders, offers = {}, {}, {}, {}
idem, webhook_seen = {}, set()
lock = asyncio.Lock()
queue = asyncio.Queue()
subscribers = {}

def err(code, msg): return JSONResponse(status_code=code, content={"error": {"code": code, "message": msg}})
def token(uid, role): return jwt.encode({"sub": uid, "role": role}, SECRET, algorithm="HS256")
def auth(req):
    h = req.headers.get("authorization", "")
    if not h.startswith("Bearer "): return None
    try: return jwt.decode(h[7:], SECRET, algorithms=["HS256"])
    except Exception: return None
def hav(lat1, lng1, lat2, lng2):
    R=6371; p1,p2=math.radians(lat1),math.radians(lat2)
    dphi=math.radians(lat2-lat1); dl=math.radians(lng2-lng1)
    a=math.sin(dphi/2)**2+math.cos(p1)*math.cos(p2)*math.sin(dl/2)**2
    return 2*R*math.asin(math.sqrt(a))
async def publish(oid, data):
    for q in subscribers.get(oid, []): await q.put(data)
def public_order(o):
    eta = None
    if o.get("rider_id") and o["rider_id"] in riders:
        r = riders[o["rider_id"]]
        if r.get("lat") is not None and o.get("delivery_lat") is not None:
            eta = round(hav(r["lat"], r["lng"], o["delivery_lat"], o["delivery_lng"]) / 25 * 60, 1)
    return {**o, "eta_minutes": eta}

@app.get("/")
async def root(): return {"service": "Tomato Live", "docs": "/docs"}

@app.post("/api/eval/actors")
async def eval_actors(req: Request):
    if not ENABLE_EVAL: return err(403, "eval disabled")
    b = await req.json(); near = b.get("near") or {"lat": 17.385, "lng": 78.4867}
    cap = b.get("rider_capacity", 2); out = {"riders": [], "restaurants": [], "customers": []}
    for i in range(b.get("riders", 0)):
        uid = str(uuid.uuid4())
        riders[uid] = {"id": uid, "capacity": cap, "active_orders": 0,
            "lat": near["lat"] + i*0.0005, "lng": near["lng"] + i*0.0005, "last_seen": time.time()}
        users[uid] = {"id": uid, "role": "rider", "lat": near["lat"], "lng": near["lng"]}
        out["riders"].append({"id": uid, "token": token(uid, "rider"), "capacity": cap})
    for role, key in [("restaurant","restaurants"), ("customer","customers")]:
        for i in range(b.get(key, 0)):
            uid = str(uuid.uuid4())
            users[uid] = {"id": uid, "role": role, "lat": near["lat"], "lng": near["lng"]}
            out[key].append({"id": uid, "token": token(uid, role)})
    return out

@app.post("/api/auth/register")
async def register(req: Request):
    b = await req.json(); uid = str(uuid.uuid4()); role = b.get("role", "customer")
    if role not in ["customer","restaurant","rider","admin"]: return err(400, "invalid role")
    users[uid] = {"id": uid, "role": role, "lat": b.get("lat"), "lng": b.get("lng")}
    if role == "rider":
        riders[uid] = {"id": uid, "capacity": b.get("capacity", 2), "active_orders": 0,
                       "lat": b.get("lat"), "lng": b.get("lng"), "last_seen": time.time()}
    return {"id": uid, "token": token(uid, role), "role": role}

@app.post("/api/orders")
async def create_order(req: Request, idempotency_key: str = Header(default=None, alias="Idempotency-Key")):
    u = auth(req)
    if not u: return err(401, "unauthorized")
    if idempotency_key and idempotency_key in idem:
        return public_order(orders[idem[idempotency_key]])
    b = await req.json()
    total = b.get("total", b.get("amount", 0))
    if not total and b.get("items"):
        total = sum(i.get("price",0)*i.get("qty",1) for i in b["items"])
    rest = users.get(b.get("restaurant_id"), {})
    oid = str(uuid.uuid4())
    o = {"id": oid, "status": "PLACED", "total": total, "paid": False, "rider_id": None,
         "customer_id": u["sub"], "restaurant_id": b.get("restaurant_id"), "items": b.get("items", []),
         "pickup_lat": b.get("pickup_lat", rest.get("lat")), "pickup_lng": b.get("pickup_lng", rest.get("lng")),
         "delivery_lat": b.get("delivery_lat", b.get("lat")), "delivery_lng": b.get("delivery_lng", b.get("lng")),
         "created_at": time.time()}
    orders[oid] = o
    if idempotency_key: idem[idempotency_key] = oid
    return public_order(o)

@app.get("/api/orders/{oid}")
async def get_order(oid: str, req: Request):
    if not auth(req): return err(401, "unauthorized")
    if oid not in orders: return err(404, "order not found")
    return public_order(orders[oid])

LEGAL = {"PLACED":["ACCEPTED","CANCELLED"], "ACCEPTED":["READY","CANCELLED"],
         "READY":["PICKED_UP","CANCELLED"], "PICKED_UP":["DELIVERED"], "DELIVERED":[], "CANCELLED":[]}

@app.post("/api/orders/{oid}/status")
async def set_status(oid: str, req: Request):
    if not auth(req): return err(401, "unauthorized")
    if oid not in orders: return err(404, "order not found")
    b = await req.json(); new = b.get("status"); o = orders[oid]
    if new not in LEGAL.get(o["status"], []):
        return err(409, f"illegal transition {o['status']} -> {new}")
    if new == "ACCEPTED" and not o["paid"]:
        return err(409, "payment not succeeded")
    o["status"] = new
    if new in ["DELIVERED","CANCELLED"] and o.get("rider_id") in riders:
        riders[o["rider_id"]]["active_orders"] = max(0, riders[o["rider_id"]]["active_orders"]-1)
    await publish(oid, public_order(o))
    if new == "READY": await queue.put(oid)
    return public_order(o)

async def dispatch_worker():
    while True:
        oid = await queue.get()
        try:
            o = orders.get(oid)
            if not o or o["status"] != "READY" or o.get("rider_id"): continue
            tried = set()
            while o["status"] == "READY" and not o.get("rider_id"):
                now = time.time(); cands = []
                for r in riders.values():
                    if r["id"] in tried or r["active_orders"] >= r["capacity"]: continue
                    if now - r.get("last_seen", 0) > 60 or r.get("lat") is None: continue
                    d = hav(r["lat"], r["lng"], o["pickup_lat"] or r["lat"], o["pickup_lng"] or r["lng"])
                    if d <= 10: cands.append((d, r))
                if not cands:
                    await asyncio.sleep(2); tried.clear(); continue
                cands.sort(key=lambda x: x[0]); rider = cands[0][1]; tried.add(rider["id"])
                offer_id = str(uuid.uuid4())
                offers[offer_id] = {"offer_id": offer_id, "order_id": oid, "rider_id": rider["id"],
                                    "expires_at": time.time()+30, "status": "PENDING"}
                await asyncio.sleep(30)
                if offers[offer_id]["status"] == "PENDING":
                    offers[offer_id]["status"] = "EXPIRED"
        finally:
            queue.task_done()

@app.on_event("startup")
async def startup(): asyncio.create_task(dispatch_worker())

@app.get("/api/riders/{rid}/offers")
async def get_offers(rid: str, req: Request):
    if not auth(req): return err(401, "unauthorized")
    now = time.time()
    return {"offers": [{"offer_id": o["offer_id"], "order_id": o["order_id"]}
            for o in offers.values() if o["rider_id"]==rid and o["status"]=="PENDING" and o["expires_at"]>now]}

@app.post("/api/riders/{rid}/offers/{offer_id}/accept")
async def accept(rid: str, offer_id: str, req: Request):
    if not auth(req): return err(401, "unauthorized")
    async with lock:  # atomic: double assignment + capacity ikkade aapestham
        of = offers.get(offer_id)
        if not of or of["rider_id"] != rid: return err(404, "offer not found")
        if of["status"] != "PENDING" or of["expires_at"] < time.time(): return err(410, "offer expired")
        o = orders[of["order_id"]]; r = riders.get(rid)
        if o.get("rider_id"): return err(409, "already assigned")
        if not r or r["active_orders"] >= r["capacity"]: return err(409, "rider at capacity")
        o["rider_id"] = rid; r["active_orders"] += 1; of["status"] = "ACCEPTED"
        await publish(o["id"], public_order(o))
        return public_order(o)

@app.post("/api/riders/{rid}/location")
async def location(rid: str, req: Request):
    if not auth(req): return err(401, "unauthorized")
    b = await req.json()
    if rid not in riders:
        riders[rid] = {"id": rid, "capacity": 2, "active_orders": 0}
    riders[rid].update({"lat": b.get("lat"), "lng": b.get("lng"), "last_seen": time.time()})
    for o in orders.values():
        if o.get("rider_id") == rid:
            await publish(o["id"], {**public_order(o), "rider_location": {"lat": b.get("lat"), "lng": b.get("lng")}})
    return {"ok": True}

@app.get("/api/orders/{oid}/track")
async def track(oid: str, req: Request):
    if oid not in orders: return err(404, "order not found")
    q = asyncio.Queue(); subscribers.setdefault(oid, []).append(q)
    async def gen():
        yield f"data: {json.dumps(public_order(orders[oid]))}\n\n"
        while True:
            try:
                data = await asyncio.wait_for(q.get(), timeout=15)
                yield f"data: {json.dumps(data)}\n\n"
            except asyncio.TimeoutError:
                yield ": keepalive\n\n"
    return StreamingResponse(gen(), media_type="text/event-stream")

@app.post("/api/payments/webhook")
async def webhook(req: Request):
    raw = await req.body(); sig = req.headers.get("x-signature", "")
    parts = dict(p.split("=",1) for p in sig.split(",") if "=" in p)
    t, v1 = parts.get("t",""), parts.get("v1","")
    expected = hmac.new(WEBHOOK_SECRET.encode(), f"{t}.".encode()+raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, v1): return err(401, "invalid signature")
    if abs(time.time() - int(t or 0)) > 300: return err(401, "stale webhook")
    b = json.loads(raw)
    if b.get("id") in webhook_seen: return {"ok": True, "duplicate": True}
    webhook_seen.add(b.get("id"))
    if b.get("type") == "payment.succeeded":
        oid = (b.get("data") or {}).get("order_id")
        if oid in orders:
            orders[oid]["paid"] = True
            await publish(oid, public_order(orders[oid]))
    return {"ok": True}

@app.post("/api/support/ask")
async def support(req: Request):
    if not auth(req): return err(401, "unauthorized")
    b = await req.json(); oid = b.get("order_id"); q = (b.get("question") or b.get("message") or "").lower()
    o = orders.get(oid)
    if not o: return {"answer": "I could not find that order.", "order_id": oid}
    po = public_order(o); age_min = round((time.time()-o["created_at"])/60,1)
    reason = "rider_unavailable" if o["status"]=="READY" and not o.get("rider_id") else \
             "payment_pending" if not o["paid"] else "in_transit" if o["status"]=="PICKED_UP" else "preparing"
    if "late" in q or "why" in q:
        ans = f"Your order is {o['status']}, placed {age_min} minutes ago. Delay reason: {reason}. ETA: {po['eta_minutes']} minutes."
    else:
        ans = f"Your order is {o['status']}. Rider assigned: {bool(o.get('rider_id'))}. ETA: {po['eta_minutes']} minutes."
    return {"answer": ans, "status": o["status"], "eta_minutes": po["eta_minutes"], "delay_reason": reason}
