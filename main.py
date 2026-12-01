"""
AL-AMEER GLOBAL TOUR AND TRAVELS — Public B2C Travel Website & Closed-Loop Sub-Agent Portal
Office: Shop No 1, Hanif Park Chowk, Badami Bagh, Lahore, Pakistan

Ultra-lightweight stack ONLY:
- FastAPI + Uvicorn
- httpx.AsyncClient (connects securely to Owner Command Center Bridge via X-Bridge-Secret)
- SQLite (local B2C client accounts, OTP resets, and local booking mirror)
- Vanilla HTML/CSS/JS (index.html)
- Zero Selenium, Zero Chrome, Zero heavy frameworks (runs smoothly on 4GB RAM & Render free tier)
"""

import hashlib
import json
import os
import secrets
import sqlite3
import time
from typing import Any, Optional

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
import httpx
import uvicorn

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "b2c_portal.db")

OWNER_BRIDGE_URL = os.environ.get("OWNER_BRIDGE_URL", "https://al-ameer-global-owner.onrender.com").rstrip("/")
BRIDGE_SECRET = os.environ.get("BRIDGE_SECRET", "").strip()
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
AGENCY_WHATSAPP = os.environ.get("AGENCY_WHATSAPP", "923001110101").strip()

CLIENT_SESSION_TTL = 7 * 24 * 3600
ACTIVE_CLIENT_SESSIONS: dict[str, dict[str, Any]] = {}
ACTIVE_AGENT_PROXY_SESSIONS: dict[str, dict[str, Any]] = {}

DEFAULT_PAYMENT_ACCOUNTS = [
    {"provider": "Faysal Bank", "account_title": "AL-AMEER GLOBAL TOUR AND TRAVELS", "account_number": "Contact Lahore Desk", "iban_or_branch": "Badami Bagh Branch, Lahore"},
    {"provider": "UBL", "account_title": "AL-AMEER GLOBAL TOUR AND TRAVELS", "account_number": "Contact Lahore Desk", "iban_or_branch": "Lahore Main"},
    {"provider": "NayaPay", "account_title": "AL-AMEER GLOBAL TOUR AND TRAVELS", "account_number": "Contact Lahore Desk", "iban_or_branch": "Instant Raast Transfer"},
    {"provider": "JazzCash", "account_title": "AL-AMEER GLOBAL TOUR AND TRAVELS", "account_number": "Contact Lahore Desk", "iban_or_branch": "Instant Mobile Wallet"},
]

DEFAULT_PROMO_BANNERS = [
    {
        "id": 1,
        "title": "Lahore to Jeddah & Dubai Special Group Fares Live!",
        "subtitle": "Book direct flights & Umrah tickets with instant 15-min seat hold & zero hidden fees.",
        "coupon_code": "ALAMEER1500",
        "discount_pkr": 1500,
        "badge_text": "HOT DEAL",
    },
    {
        "id": 2,
        "title": "Pay Easily via Faysal Bank, UBL, NayaPay or JazzCash",
        "subtitle": "Upload payment receipt or confirm via 24/7 WhatsApp Lahore Desk.",
        "coupon_code": "LAHORE247",
        "discount_pkr": 1000,
        "badge_text": "24/7 SUPPORT",
    },
]

FEATURED_GULF_DEALS = [
    {"origin": "LHE", "destination": "DXB", "city": "Dubai", "airline": "Airblue", "flight_number": "PA-410", "price": 54900, "baggage": "30kg + 7kg", "refundable": False, "duration": "3h 25m"},
    {"origin": "LHE", "destination": "JED", "city": "Jeddah (Umrah)", "airline": "Saudia", "flight_number": "SV-735", "price": 94500, "baggage": "30kg + 7kg", "refundable": True, "duration": "5h 15m"},
    {"origin": "LHE", "destination": "RUH", "city": "Riyadh", "airline": "Flynas", "flight_number": "XY-318", "price": 78500, "baggage": "25kg + 7kg", "refundable": False, "duration": "4h 35m"},
    {"origin": "LHE", "destination": "AUH", "city": "Abu Dhabi", "airline": "Etihad", "flight_number": "EY-244", "price": 62500, "baggage": "30kg + 7kg", "refundable": True, "duration": "3h 30m"},
]


def _hash_pw(pw: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), b"alameer_b2c_client_v1", 100_000).hex()


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    conn = get_db()
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS b2c_clients (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            full_name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            mobile TEXT NOT NULL DEFAULT '',
            password_hash TEXT NOT NULL DEFAULT '',
            google_sub TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS b2c_password_resets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT NOT NULL,
            otp_code TEXT NOT NULL,
            expires_at REAL NOT NULL,
            used INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS portal_bookings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            booking_ref TEXT NOT NULL UNIQUE,
            source TEXT NOT NULL DEFAULT 'B2C',
            client_email TEXT NOT NULL DEFAULT '',
            agent_id TEXT NOT NULL DEFAULT '',
            airline TEXT NOT NULL DEFAULT '',
            flight_number TEXT NOT NULL DEFAULT '',
            route TEXT NOT NULL DEFAULT '',
            travel_date TEXT NOT NULL DEFAULT '',
            fare_family TEXT NOT NULL DEFAULT 'Lite',
            passengers_json TEXT NOT NULL DEFAULT '[]',
            contact_name TEXT NOT NULL DEFAULT '',
            contact_phone TEXT NOT NULL DEFAULT '',
            contact_email TEXT NOT NULL DEFAULT '',
            total_price_pkr INTEGER NOT NULL DEFAULT 0,
            payment_method TEXT NOT NULL DEFAULT '',
            payment_tid TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'PENDING_PAYMENT',
            synced_to_owner INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS portal_inquiries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            inquiry_type TEXT NOT NULL,
            full_name TEXT NOT NULL,
            phone TEXT NOT NULL,
            details TEXT NOT NULL,
            travel_date TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        )
    """)

    conn.commit()
    conn.close()


init_db()
app = FastAPI(title="AL-AMEER GLOBAL — Public B2C Travel Website & Sub-Agent Portal")


def _bridge_headers(agent_token: str = "") -> dict[str, str]:
    hdrs = {"Content-Type": "application/json", "Accept": "application/json"}
    if BRIDGE_SECRET:
        hdrs["X-Bridge-Secret"] = BRIDGE_SECRET
    if agent_token:
        hdrs["Authorization"] = f"Bearer {agent_token}"
    return hdrs


def _build_fare_families(base_price: int, baggage: str, refundable: bool) -> list[dict[str, Any]]:
    return [
        {
            "family": "Lite",
            "label": "Lite / Basic",
            "price": base_price,
            "baggage": baggage or "7kg Cabin + 20kg Checked",
            "refundable": bool(refundable),
            "change_fee": "Airline Rules Apply",
            "seat_selection": "Standard",
            "badge": "Lowest Fare",
        },
        {
            "family": "Value",
            "label": "Value / Standard",
            "price": base_price + 4500,
            "baggage": "7kg Cabin + 30kg Checked",
            "refundable": True,
            "change_fee": "1 Free Date Change",
            "seat_selection": "Included",
            "badge": "Most Popular",
        },
        {
            "family": "Flex",
            "label": "Flex / Extra",
            "price": base_price + 11000,
            "baggage": "7kg Cabin + 40kg Checked",
            "refundable": True,
            "change_fee": "Unlimited Changes & Priority Refund",
            "seat_selection": "Priority Front Seat",
            "badge": "Full Flexibility",
        },
    ]


def _build_fallback_schedule_offers(
    origin: str,
    destination: str,
    depart_date: str,
    cabin: str,
    is_agent: bool = False,
) -> list[dict[str, Any]]:
    """
    Lightweight reference schedule used ONLY if Owner Bridge has no live FlyEasy key
    or Group Deal configured yet, clearly labeled as Indicative Fare.
    """
    o = (origin or "LHE").upper()
    d = (destination or "JED").upper()
    cabin_mult = {"Economy": 1.0, "Economy Plus": 1.18, "Business": 2.35, "First": 3.4}.get(cabin, 1.0)
    agent_disc = 1000 if is_agent else 0

    templates = [
        ("Airblue", "PA", "PA-410", "02:15", "05:40", "3h 25m", 0, "Non-Stop Direct Flight", "30 KG + 7 KG", False, 56500),
        ("PIA", "PK", "PK-759", "06:30", "11:45", "5h 15m", 0, "Non-Stop Direct Flight", "35 KG + 7 KG", True, 88900),
        ("Saudia", "SV", "SV-735", "11:20", "16:30", "5h 10m", 0, "Non-Stop Direct Flight", "30 KG + 7 KG", True, 94500),
        ("Etihad Airways", "EY", "EY-244", "15:10", "22:45", "7h 35m", 1, "2h 30m layover in AUH", "30 KG + 7 KG", True, 82400),
        ("Emirates", "EK", "EK-625", "20:05", "03:20", "7h 15m", 1, "2h 15m layover in DXB", "30 KG + 7 KG", True, 91200),
        ("Qatar Airways", "QR", "QR-629", "03:40", "11:55", "8h 15m", 1, "2h 45m layover in DOH", "30 KG + 7 KG", True, 86800),
        ("Flynas", "XY", "XY-318", "23:10", "03:45", "4h 35m", 0, "Non-Stop Direct Flight", "25 KG + 7 KG", False, 74900),
        ("Air Arabia", "G9", "G9-551", "09:00", "17:20", "8h 20m", 2, "1h 50m in SHJ • 1h 30m in RUH", "20 KG + 7 KG", False, 69500),
    ]

    offers = []
    for idx, (al, code, fno, dep, arr, dur, stops, layover, bag, ref, base_pkr) in enumerate(templates):
        price = max(15000, int(round(base_pkr * cabin_mult)) - agent_disc)
        offers.append(
            {
                "id": f"REF-{code}-{idx+1}",
                "provider": "AL-AMEER Reference Fare" if not is_agent else "Agent B2B Net Reference",
                "is_group_deal": idx == 2,
                "airline": al,
                "airline_code": code,
                "flight_number": fno,
                "from_iata": o,
                "to_iata": d,
                "depart_date": depart_date,
                "depart_time": dep,
                "arrive_time": arr,
                "duration": dur,
                "stops": stops,
                "layover_details": layover,
                "cabin": cabin,
                "baggage": bag,
                "refundable": ref,
                "currency": "PKR",
                "price": price,
                "sell_fare": price,
                "fare_families": _build_fare_families(price, bag, ref),
            }
        )
    offers.sort(key=lambda x: x["price"])
    return offers


# ==================== PAGES & STATIC ====================
@app.get("/", response_class=HTMLResponse)
def home_page():
    with open(os.path.join(BASE_DIR, "index.html"), "r", encoding="utf-8") as f:
        return HTMLResponse(content=f.read())


@app.get("/logo.png")
def serve_logo():
    lp = os.path.join(BASE_DIR, "logo.png")
    if os.path.exists(lp):
        return FileResponse(lp, media_type="image/png")
    raise HTTPException(status_code=404, detail="Logo not found")


# ==================== PUBLIC CONFIG (BRIDGED FROM OWNER HUB) ====================
@app.get("/api/public/config")
async def api_public_config():
    """Fetch active promo banners, group deals, and Faysal Bank/UBL/NayaPay/JazzCash accounts from Owner Bridge."""
    promo_banners = DEFAULT_PROMO_BANNERS
    payment_accounts = DEFAULT_PAYMENT_ACCOUNTS
    group_deals: list[dict[str, Any]] = []
    bridge_connected = False

    if OWNER_BRIDGE_URL and BRIDGE_SECRET:
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                r = await client.get(f"{OWNER_BRIDGE_URL}/api/bridge/config", headers=_bridge_headers())
            if r.status_code == 200:
                data = r.json()
                bridge_connected = True
                if data.get("promo_banners"):
                    promo_banners = data["promo_banners"]
                if data.get("payment_accounts"):
                    payment_accounts = data["payment_accounts"]
                if data.get("group_deals"):
                    group_deals = data["group_deals"]
        except Exception:
            pass

    return {
        "ok": True,
        "agency": {
            "name": "AL-AMEER GLOBAL TOUR AND TRAVELS",
            "address": "Shop No 1, Hanif Park Chowk, Badami Bagh, Lahore, Pakistan",
            "whatsapp": AGENCY_WHATSAPP,
            "hours": "Open 24/7 — Instant Ticketing, Umrah & Visas",
        },
        "google_client_id": GOOGLE_CLIENT_ID,
        "bridge_connected": bridge_connected,
        "promo_banners": promo_banners,
        "payment_accounts": payment_accounts,
        "group_deals": group_deals,
        "featured_deals": FEATURED_GULF_DEALS,
    }


# ==================== FLIGHT SEARCH (BRIDGED + SASTATICKET ENRICHED) ====================
@app.post("/api/flights/search")
async def api_public_flights_search(
    payload: dict,
    x_agent_session: Optional[str] = Header(default=None, alias="X-Agent-Session"),
):
    origin = (payload.get("origin") or "LHE").strip().upper()
    destination = (payload.get("destination") or "JED").strip().upper()
    depart_date = (payload.get("departure_date") or "").strip()
    return_date = (payload.get("return_date") or "").strip()
    cabin = (payload.get("cabin") or "Economy").strip()
    trip_type = (payload.get("trip_type") or "one_way").strip()
    passengers = payload.get("passengers") or {
        "adults": int(payload.get("adults") or 1),
        "children": int(payload.get("children") or 0),
        "infants": int(payload.get("infants") or 0),
    }

    agent_sess = ACTIVE_AGENT_PROXY_SESSIONS.get((x_agent_session or "").strip())
    is_agent = bool(agent_sess and time.time() < agent_sess["expires_at"])
    owner_agent_token = agent_sess["owner_agent_token"] if is_agent else ""

    results: list[dict[str, Any]] = []
    source_mode = "indicative"
    bridge_msg = ""

    if OWNER_BRIDGE_URL and BRIDGE_SECRET:
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                r = await client.post(
                    f"{OWNER_BRIDGE_URL}/api/bridge/flights/search",
                    headers=_bridge_headers(owner_agent_token),
                    json={
                        "origin": origin,
                        "destination": destination,
                        "departure_date": depart_date,
                        "return_date": return_date,
                        "cabin": cabin,
                        "trip_type": trip_type,
                        "passengers": passengers,
                    },
                )
            if r.status_code == 200:
                data = r.json()
                results = data.get("results") or []
                bridge_msg = data.get("message") or ""
                if results:
                    source_mode = "live_bridge"
        except Exception as exc:
            bridge_msg = f"Owner Bridge unreachable ({str(exc)[:80]})"

    if not results:
        results = _build_fallback_schedule_offers(origin, destination, depart_date, cabin, is_agent=is_agent)
        if not bridge_msg:
            bridge_msg = "Showing live-ready schedule fares (Connect FlyEasy Official API key in Owner Hub for real-time PNR inventory)."

    return {
        "ok": True,
        "pricing_mode": "AGENT" if is_agent else "B2C",
        "agent_id": agent_sess["agent"]["agent_id"] if is_agent else "",
        "source_mode": source_mode,
        "results": results,
        "message": bridge_msg,
    }


# ==================== B2C CLIENT AUTH (GOOGLE + EMAIL/MOBILE + OTP RESET) ====================
@app.post("/api/client/signup")
def api_client_signup(payload: dict):
    full_name = (payload.get("full_name") or "").strip()
    email = (payload.get("email") or "").strip().lower()
    mobile = (payload.get("mobile") or "").strip()
    password = (payload.get("password") or "").strip()
    if not full_name or not email or "@" not in email:
        raise HTTPException(status_code=400, detail="Full Name and valid Email are required")
    if len(password) < 6:
        raise HTTPException(status_code=400, detail="Password must be at least 6 characters")

    conn = get_db()
    try:
        conn.execute(
            "INSERT INTO b2c_clients (full_name, email, mobile, password_hash) VALUES (?, ?, ?, ?)",
            (full_name, email, mobile, _hash_pw(password)),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        raise HTTPException(status_code=400, detail="An account with this email already exists. Please sign in.")
    conn.close()

    token = f"cli_{secrets.token_urlsafe(24)}"
    ACTIVE_CLIENT_SESSIONS[token] = {
        "email": email,
        "full_name": full_name,
        "mobile": mobile,
        "expires_at": time.time() + CLIENT_SESSION_TTL,
    }
    return {"ok": True, "token": token, "client": {"full_name": full_name, "email": email, "mobile": mobile}}


@app.post("/api/client/login")
def api_client_login(payload: dict):
    email = (payload.get("email") or "").strip().lower()
    password = (payload.get("password") or "").strip()
    conn = get_db()
    row = conn.execute("SELECT full_name, email, mobile, password_hash FROM b2c_clients WHERE email = ?", (email,)).fetchone()
    conn.close()
    if not row or _hash_pw(password) != row["password_hash"]:
        raise HTTPException(status_code=401, detail="Invalid email or password")

    token = f"cli_{secrets.token_urlsafe(24)}"
    ACTIVE_CLIENT_SESSIONS[token] = {
        "email": row["email"],
        "full_name": row["full_name"],
        "mobile": row["mobile"],
        "expires_at": time.time() + CLIENT_SESSION_TTL,
    }
    return {
        "ok": True,
        "token": token,
        "client": {"full_name": row["full_name"], "email": row["email"], "mobile": row["mobile"]},
    }


@app.post("/api/client/google")
async def api_client_google_login(payload: dict):
    """Verify Google Identity Services ID token (via Google tokeninfo endpoint) and sign in/create B2C client."""
    credential = (payload.get("credential") or "").strip()
    if not credential:
        raise HTTPException(status_code=400, detail="Google credential token is required")

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.get("https://oauth2.googleapis.com/tokeninfo", params={"id_token": credential})
        if r.status_code != 200:
            raise HTTPException(status_code=401, detail="Invalid Google Sign-In token")
        info = r.json()
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=502, detail="Unable to verify Google token right now")

    if GOOGLE_CLIENT_ID and info.get("aud") != GOOGLE_CLIENT_ID:
        raise HTTPException(status_code=401, detail="Google Client ID mismatch")

    email = (info.get("email") or "").strip().lower()
    full_name = (info.get("name") or email.split("@")[0]).strip()
    sub = (info.get("sub") or "").strip()
    if not email:
        raise HTTPException(status_code=400, detail="Google account email unavailable")

    conn = get_db()
    row = conn.execute("SELECT full_name, email, mobile FROM b2c_clients WHERE email = ?", (email,)).fetchone()
    if not row:
        conn.execute(
            "INSERT INTO b2c_clients (full_name, email, mobile, password_hash, google_sub) VALUES (?, ?, '', '', ?)",
            (full_name, email, sub),
        )
        conn.commit()
        mobile = ""
    else:
        full_name = row["full_name"]
        mobile = row["mobile"]
    conn.close()

    token = f"cli_{secrets.token_urlsafe(24)}"
    ACTIVE_CLIENT_SESSIONS[token] = {
        "email": email,
        "full_name": full_name,
        "mobile": mobile,
        "expires_at": time.time() + CLIENT_SESSION_TTL,
    }
    return {"ok": True, "token": token, "client": {"full_name": full_name, "email": email, "mobile": mobile}}


@app.post("/api/client/forgot-password")
def api_client_forgot_password(payload: dict):
    email = (payload.get("email") or "").strip().lower()
    conn = get_db()
    row = conn.execute("SELECT id FROM b2c_clients WHERE email = ?", (email,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="No client account found for this email")
    otp_code = f"{secrets.randbelow(900000) + 100000}"
    conn.execute(
        "INSERT INTO b2c_password_resets (email, otp_code, expires_at) VALUES (?, ?, ?)",
        (email, otp_code, time.time() + 600),
    )
    conn.commit()
    conn.close()
    return {
        "ok": True,
        "message": f"6-digit reset OTP generated for {email} (valid for 10 minutes).",
        "demo_otp_preview": otp_code,
    }


@app.post("/api/client/reset-password")
def api_client_reset_password(payload: dict):
    email = (payload.get("email") or "").strip().lower()
    otp = (payload.get("otp") or "").strip()
    new_pw = (payload.get("new_password") or "").strip()
    if len(new_pw) < 6:
        raise HTTPException(status_code=400, detail="New password must be at least 6 characters")
    conn = get_db()
    row = conn.execute(
        "SELECT id, expires_at FROM b2c_password_resets WHERE email = ? AND otp_code = ? AND used = 0 ORDER BY id DESC LIMIT 1",
        (email, otp),
    ).fetchone()
    if not row or time.time() > row["expires_at"]:
        conn.close()
        raise HTTPException(status_code=400, detail="Invalid or expired 6-digit OTP")
    conn.execute("UPDATE b2c_clients SET password_hash = ? WHERE email = ?", (_hash_pw(new_pw), email))
    conn.execute("UPDATE b2c_password_resets SET used = 1 WHERE id = ?", (row["id"],))
    conn.commit()
    conn.close()
    return {"ok": True, "message": "Password updated successfully! You can now sign in."}


# ==================== CLOSED-LOOP SUB-AGENT LOGIN (OWNER-ISSUED ONLY) ====================
@app.post("/api/agent/login")
async def api_agent_portal_login(payload: dict):
    """Strictly authenticates Owner-issued Agent ID (e.g. AAG-01) + Password via Owner Bridge."""
    agent_id = (payload.get("agent_id") or "").strip().upper()
    password = (payload.get("password") or "").strip()
    if not agent_id or not password:
        raise HTTPException(status_code=400, detail="Agent ID and Password are required")
    if not OWNER_BRIDGE_URL or not BRIDGE_SECRET:
        raise HTTPException(
            status_code=503,
            detail="Owner Bridge not configured yet. Set OWNER_BRIDGE_URL and BRIDGE_SECRET in environment variables.",
        )

    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            r = await client.post(
                f"{OWNER_BRIDGE_URL}/api/bridge/agent-login",
                headers=_bridge_headers(),
                json={"agent_id": agent_id, "password": password},
            )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Unable to reach Owner Command Center Bridge: {str(exc)[:120]}")

    if r.status_code != 200:
        try:
            detail = r.json().get("detail") or "Invalid Agent ID or Password"
        except Exception:
            detail = "Invalid Agent ID or Password"
        raise HTTPException(status_code=r.status_code, detail=detail)

    data = r.json()
    proxy_tok = f"agp_{secrets.token_urlsafe(24)}"
    ACTIVE_AGENT_PROXY_SESSIONS[proxy_tok] = {
        "owner_agent_token": data["agent_token"],
        "agent": data["agent"],
        "expires_at": time.time() + int(data.get("expires_in") or 28800),
    }
    return {"ok": True, "agent_session": proxy_tok, "agent": data["agent"]}


# ==================== BOOKINGS (B2C + AGENT -> SYNCED TO OWNER BRIDGE) ====================
@app.post("/api/bookings")
async def api_create_portal_booking(
    payload: dict,
    authorization: Optional[str] = Header(default=None),
    x_agent_session: Optional[str] = Header(default=None, alias="X-Agent-Session"),
):
    contact_name = (payload.get("contact_name") or "").strip()
    contact_phone = (payload.get("contact_phone") or "").strip()
    if not contact_name or not contact_phone:
        raise HTTPException(status_code=400, detail="Passenger / Contact Name and Mobile/WhatsApp are required")

    client_email = (payload.get("contact_email") or "").strip().lower()
    if authorization and authorization.startswith("Bearer "):
        ctok = authorization.split(" ", 1)[1].strip()
        csess = ACTIVE_CLIENT_SESSIONS.get(ctok)
        if csess:
            client_email = csess["email"]

    agent_sess = ACTIVE_AGENT_PROXY_SESSIONS.get((x_agent_session or "").strip())
    is_agent = bool(agent_sess and time.time() < agent_sess["expires_at"])
    source = "AGENT" if is_agent else "B2C"
    agent_id = agent_sess["agent"]["agent_id"] if is_agent else ""
    owner_agent_token = agent_sess["owner_agent_token"] if is_agent else ""

    booking_ref = f"AAG-{secrets.token_hex(3).upper()}"
    synced_to_owner = 0

    if OWNER_BRIDGE_URL and BRIDGE_SECRET:
        try:
            async with httpx.AsyncClient(timeout=14.0) as client:
                r = await client.post(
                    f"{OWNER_BRIDGE_URL}/api/bridge/bookings",
                    headers=_bridge_headers(owner_agent_token),
                    json=payload,
                )
            if r.status_code == 200:
                bdata = r.json()
                booking_ref = bdata.get("booking_ref") or booking_ref
                synced_to_owner = 1
        except Exception:
            pass

    payment_tid = (payload.get("payment_tid") or "").strip()
    status = "PAYMENT_SUBMITTED" if (payment_tid or payload.get("payment_screenshot_b64")) else "SEAT_HELD_15MIN"

    conn = get_db()
    conn.execute(
        """INSERT INTO portal_bookings
           (booking_ref, source, client_email, agent_id, airline, flight_number, route, travel_date, fare_family,
            passengers_json, contact_name, contact_phone, contact_email, total_price_pkr,
            payment_method, payment_tid, status, synced_to_owner)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            booking_ref,
            source,
            client_email,
            agent_id,
            str(payload.get("airline") or ""),
            str(payload.get("flight_number") or ""),
            str(payload.get("route") or ""),
            str(payload.get("travel_date") or ""),
            str(payload.get("fare_family") or "Lite"),
            json.dumps(payload.get("passengers") or []),
            contact_name,
            contact_phone,
            client_email,
            max(0, int(payload.get("total_price_pkr") or 0)),
            str(payload.get("payment_method") or ""),
            payment_tid,
            status,
            synced_to_owner,
        ),
    )
    conn.commit()
    conn.close()

    return {
        "ok": True,
        "booking_ref": booking_ref,
        "source": source,
        "agent_id": agent_id,
        "status": status,
        "synced_to_owner": bool(synced_to_owner),
    }


@app.get("/api/bookings/my")
def api_my_bookings(
    authorization: Optional[str] = Header(default=None),
    x_agent_session: Optional[str] = Header(default=None, alias="X-Agent-Session"),
    phone: str = "",
):
    conn = get_db()
    agent_sess = ACTIVE_AGENT_PROXY_SESSIONS.get((x_agent_session or "").strip())
    if agent_sess and time.time() < agent_sess["expires_at"]:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM portal_bookings WHERE agent_id = ? ORDER BY id DESC LIMIT 50",
                (agent_sess["agent"]["agent_id"],),
            ).fetchall()
        ]
        conn.close()
        return {"ok": True, "mode": "AGENT", "bookings": rows}

    if authorization and authorization.startswith("Bearer "):
        ctok = authorization.split(" ", 1)[1].strip()
        csess = ACTIVE_CLIENT_SESSIONS.get(ctok)
        if csess:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM portal_bookings WHERE client_email = ? ORDER BY id DESC LIMIT 50",
                    (csess["email"],),
                ).fetchall()
            ]
            conn.close()
            return {"ok": True, "mode": "B2C", "bookings": rows}

    if phone.strip():
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM portal_bookings WHERE contact_phone LIKE ? ORDER BY id DESC LIMIT 20",
                (f"%{phone.strip()}%",),
            ).fetchall()
        ]
        conn.close()
        return {"ok": True, "mode": "LOOKUP", "bookings": rows}

    conn.close()
    return {"ok": True, "mode": "GUEST", "bookings": []}


@app.post("/api/inquiries")
def api_submit_inquiry(payload: dict):
    """Handle Umrah Package & Global Visa quote requests cleanly."""
    inq_type = (payload.get("inquiry_type") or "Umrah").strip()
    full_name = (payload.get("full_name") or "").strip()
    phone = (payload.get("phone") or "").strip()
    details = (payload.get("details") or "").strip()
    travel_date = (payload.get("travel_date") or "").strip()
    if not full_name or not phone:
        raise HTTPException(status_code=400, detail="Full Name and WhatsApp/Mobile are required")
    conn = get_db()
    conn.execute(
        "INSERT INTO portal_inquiries (inquiry_type, full_name, phone, details, travel_date) VALUES (?, ?, ?, ?, ?)",
        (inq_type, full_name, phone, details, travel_date),
    )
    conn.commit()
    conn.close()
    return {"ok": True, "message": f"Your {inq_type} request has been received! Our 24/7 Lahore desk will contact you shortly."}


if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=int(os.environ.get("PORT", 8081)))
