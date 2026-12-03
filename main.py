"""
Flyvex — 100% Dedicated Public B2C Travel Website (Powered by AL-AMEER GLOBAL TOUR AND TRAVELS)
Office: Shop No 1, Hanif Park Chowk, Badami Bagh, Lahore, Pakistan

Ultra-lightweight stack ONLY:
- FastAPI + Uvicorn
- httpx.AsyncClient (connects securely to Owner Command Center Bridge via X-Bridge-Secret)
- SQLite (B2C client accounts, password-reset OTPs, local booking mirror & Umrah/Visa/Package inquiries)
- Vanilla HTML/CSS/JS (index.html)
- ZERO B2B Agent endpoints/UI, ZERO Dummy Tickets, ZERO Selenium/Chrome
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
DB_PATH = os.path.join(BASE_DIR, "flyvex_b2c.db")

OWNER_BRIDGE_URL = os.environ.get("OWNER_BRIDGE_URL", "https://al-ameer-global-owner.onrender.com").rstrip("/")
BRIDGE_SECRET = os.environ.get("BRIDGE_SECRET", "").strip()
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
AGENCY_WHATSAPP = os.environ.get("AGENCY_WHATSAPP", "923001110101").strip()
AGENCY_CALL = os.environ.get("AGENCY_CALL", "+92 300 1110101").strip()
USD_EXCHANGE_RATE = float(os.environ.get("USD_EXCHANGE_RATE", "278.5"))

CLIENT_SESSION_TTL = 7 * 24 * 3600
ACTIVE_CLIENT_SESSIONS: dict[str, dict[str, Any]] = {}

DEFAULT_PAYMENT_ACCOUNTS = [
    {"provider": "Faysal Bank", "account_title": "AL-AMEER GLOBAL TOUR AND TRAVELS", "account_number": "Contact 24/7 Desk", "iban_or_branch": "Badami Bagh Branch, Lahore"},
    {"provider": "UBL", "account_title": "AL-AMEER GLOBAL TOUR AND TRAVELS", "account_number": "Contact 24/7 Desk", "iban_or_branch": "Lahore Main"},
    {"provider": "NayaPay", "account_title": "AL-AMEER GLOBAL TOUR AND TRAVELS", "account_number": "Contact 24/7 Desk", "iban_or_branch": "Instant Raast Transfer"},
    {"provider": "JazzCash", "account_title": "AL-AMEER GLOBAL TOUR AND TRAVELS", "account_number": "Contact 24/7 Desk", "iban_or_branch": "Instant Mobile Wallet"},
]

DEFAULT_PROMO_BANNERS = [
    {
        "id": 1,
        "title": "Lahore to Jeddah & Dubai Direct Flights",
        "subtitle": "Zero hidden fees • 24/7 Lahore support • Instant 15-minute seat hold.",
        "coupon_code": "FLYVEX1500",
        "discount_pkr": 1500,
        "badge_text": "EXCLUSIVE OFFER",
    },
    {
        "id": 2,
        "title": "Umrah & Global Visa Packages — All Inclusive",
        "subtitle": "Economy, 3-Star & 5-Star Makkah/Madinah hotels + fast UAE, Saudi, UK & Schengen visas.",
        "coupon_code": "UMRAH2026",
        "discount_pkr": 2000,
        "badge_text": "UMRAH & VISAS",
    },
    {
        "id": 3,
        "title": "Pay Locally via Faysal Bank, UBL, NayaPay or JazzCash",
        "subtitle": "Upload your payment TID/receipt online or pay cash at our Lahore office.",
        "coupon_code": "PKPAY1000",
        "discount_pkr": 1000,
        "badge_text": "EASY PAYMENTS",
    },
]


def _hash_pw(pw: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), b"flyvex_b2c_client_v1", 100_000).hex()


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
        CREATE TABLE IF NOT EXISTS b2c_bookings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            booking_ref TEXT NOT NULL UNIQUE,
            client_email TEXT NOT NULL DEFAULT '',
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
        CREATE TABLE IF NOT EXISTS b2c_inquiries (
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
app = FastAPI(title="Flyvex — Travel Bookings Made Easy (AL-AMEER GLOBAL)")


def _bridge_headers() -> dict[str, str]:
    hdrs = {"Content-Type": "application/json", "Accept": "application/json"}
    if BRIDGE_SECRET:
        hdrs["X-Bridge-Secret"] = BRIDGE_SECRET
    return hdrs


# ==================== PAGES, SEO ROUTES & STATIC ====================
@app.api_route("/health", methods=["GET", "HEAD"])
def health_check():
    return {"status": "ok"}


@app.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
@app.get("/tickets/{route_slug}", response_class=HTMLResponse)
def home_page(route_slug: Optional[str] = None):
    """Serve Flyvex B2C homepage and SEO popular route landing URLs (/tickets/lahore-to-jeddah, etc.)."""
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
    """Fetch active promo banners, Owner Group Deals, and Faysal Bank/UBL/NayaPay/JazzCash checkout accounts."""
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
        "brand": "Flyvex",
        "agency": {
            "name": "AL-AMEER GLOBAL TOUR AND TRAVELS",
            "address": "Shop No 1, Hanif Park Chowk, Badami Bagh, Lahore, Pakistan",
            "whatsapp": AGENCY_WHATSAPP,
            "call": AGENCY_CALL,
            "hours": "Open 24/7 — Instant Ticketing, Umrah & Global Visas",
        },
        "usd_rate": USD_EXCHANGE_RATE,
        "google_client_id": GOOGLE_CLIENT_ID,
        "bridge_connected": bridge_connected,
        "promo_banners": promo_banners,
        "payment_accounts": payment_accounts,
        "group_deals": group_deals,
    }


# ==================== LIVE B2C FLIGHT SEARCH (SERPAPI + TRAVELPAYOUTS VIA OWNER BRIDGE) ====================
_SECRET_FIELDS = ("net_fare", "raw_net_fare", "tax_buffer_pkr", "pak_tax_buffer_percent", "markup_pkr", "secret_profit_pkr", "source_engine")

SEO_ROUTE_SLUGS: dict[str, tuple[str, str]] = {
    "lahore-to-jeddah": ("LHE", "JED"),
    "lahore-to-dubai": ("LHE", "DXB"),
    "lahore-to-riyadh": ("LHE", "RUH"),
    "lahore-to-abu-dhabi": ("LHE", "AUH"),
    "lahore-to-manchester": ("LHE", "MAN"),
    "lahore-to-london": ("LHE", "LHR"),
    "islamabad-to-london": ("ISB", "LHR"),
    "islamabad-to-jeddah": ("ISB", "JED"),
    "islamabad-to-dubai": ("ISB", "DXB"),
    "karachi-to-dubai": ("KHI", "DXB"),
    "karachi-to-jeddah": ("KHI", "JED"),
    "pia-flights": ("LHE", "JED"),
    "airblue-flights": ("LHE", "DXB"),
    "saudia-flights": ("LHE", "JED"),
    "emirates-flights": ("LHE", "DXB"),
    "qatar-airways": ("LHE", "DOH"),
    "etihad-airways": ("LHE", "AUH"),
}


def _sanitize_b2c_offers(offers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """STRICT PROFIT SECRECY: Strip any internal net/buffer/markup keys before returning to B2C clients."""
    clean = []
    for item in offers:
        if isinstance(item, dict):
            clean.append({k: v for k, v in item.items() if k not in _SECRET_FIELDS})
    return clean


@app.get("/api/seo/route/{route_slug}")
async def api_seo_route_live_flights(route_slug: str):
    """Fetch live B2C selling fares for SEO route landing pages (`/tickets/...`) from Owner Bridge."""
    orig, dest = SEO_ROUTE_SLUGS.get((route_slug or "").strip().lower(), ("LHE", "DXB"))
    depart_date = time.strftime("%Y-%m-%d", time.localtime(time.time() + 7 * 86400))
    return await api_b2c_flights_search(
        {
            "origin": orig,
            "destination": dest,
            "departure_date": depart_date,
            "trip_type": "one_way",
            "cabin": "Economy",
            "passengers": {"adults": 1, "children": 0, "infants": 0},
        }
    )


@app.post("/api/flights/search")
async def api_b2c_flights_search(payload: dict):
    """
    100% B2C Retail Flight Search via Owner Bridge (`/api/bridge/flights/search?channel=b2c`).
    ZERO DUMMY TICKETS: Returns ONLY live SerpApi / Travelpayouts fares + Owner Group Deals (final B2C selling fare only).
    """
    origin = (payload.get("origin") or "LHE").strip().upper()[:3]
    destination = (payload.get("destination") or "JED").strip().upper()[:3]
    depart_date = (payload.get("departure_date") or "").strip()
    return_date = (payload.get("return_date") or "").strip()
    cabin = (payload.get("cabin") or "Economy").strip()
    trip_type = (payload.get("trip_type") or "one_way").strip()
    direct_only = bool(payload.get("direct_only", False))
    passengers = payload.get("passengers") or {
        "adults": int(payload.get("adults") or 1),
        "children": int(payload.get("children") or 0),
        "infants": int(payload.get("infants") or 0),
    }

    if not OWNER_BRIDGE_URL or not BRIDGE_SECRET:
        return {
            "ok": True,
            "bridge_connected": False,
            "results": [],
            "message": "Live flight inventory is connecting — please contact our 24/7 WhatsApp desk for instant confirmed fares.",
        }

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            r = await client.post(
                f"{OWNER_BRIDGE_URL}/api/bridge/flights/search",
                params={"channel": "b2c"},
                headers=_bridge_headers(),
                json={
                    "channel": "b2c",
                    "origin": origin,
                    "destination": destination,
                    "departure_date": depart_date,
                    "return_date": return_date,
                    "cabin": cabin,
                    "trip_type": trip_type,
                    "passengers": passengers,
                },
            )
        if r.status_code != 200:
            return {
                "ok": True,
                "bridge_connected": False,
                "results": [],
                "message": f"Live fare server returned HTTP {r.status_code}. Please try again or tap 24/7 WhatsApp.",
            }
        data = r.json()
        results = _sanitize_b2c_offers(data.get("results") or [])
        if direct_only:
            results = [f for f in results if int(f.get("stops") or 0) == 0]
        return {
            "ok": True,
            "bridge_connected": True,
            "results": results,
            "message": data.get("message") or (
                f"Found {len(results)} live flight(s) from {origin} to {destination}."
                if results
                else f"No live seats available for {origin} → {destination} on {depart_date}. Try another date or message our 24/7 WhatsApp desk."
            ),
        }
    except Exception as exc:
        return {
            "ok": True,
            "bridge_connected": False,
            "results": [],
            "message": f"Unable to reach live fare server right now ({str(exc)[:80]}). Please try again shortly.",
        }


# ==================== B2C CLIENT AUTH (SIGN UP / SIGN IN / FORGOT OTP / GOOGLE) ====================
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
    row = conn.execute(
        "SELECT full_name, email, mobile, password_hash FROM b2c_clients WHERE email = ?", (email,)
    ).fetchone()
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
    """Verify Google Identity Services ID token and sign in/create B2C client."""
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
        raise HTTPException(status_code=404, detail="No account found for this email")
    otp_code = f"{secrets.randbelow(900000) + 100000}"
    conn.execute(
        "INSERT INTO b2c_password_resets (email, otp_code, expires_at) VALUES (?, ?, ?)",
        (email, otp_code, time.time() + 600),
    )
    conn.commit()
    conn.close()
    return {
        "ok": True,
        "message": f"6-digit reset OTP generated for {email} (valid 10 minutes).",
        "otp_preview": otp_code,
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


# ==================== B2C BOOKINGS & INQUIRIES ====================
@app.post("/api/bookings")
async def api_create_b2c_booking(
    payload: dict,
    authorization: Optional[str] = Header(default=None),
):
    contact_name = (payload.get("contact_name") or "").strip()
    contact_phone = (payload.get("contact_phone") or "").strip()
    if not contact_name or not contact_phone:
        raise HTTPException(status_code=400, detail="Passenger Name and Mobile/WhatsApp are required")

    client_email = (payload.get("contact_email") or "").strip().lower()
    if authorization and authorization.startswith("Bearer "):
        ctok = authorization.split(" ", 1)[1].strip()
        csess = ACTIVE_CLIENT_SESSIONS.get(ctok)
        if csess:
            client_email = csess["email"]

    booking_ref = f"FVX-{secrets.token_hex(3).upper()}"
    synced_to_owner = 0

    if OWNER_BRIDGE_URL and BRIDGE_SECRET:
        try:
            async with httpx.AsyncClient(timeout=14.0) as client:
                r = await client.post(
                    f"{OWNER_BRIDGE_URL}/api/bridge/bookings",
                    headers=_bridge_headers(),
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
        """INSERT INTO b2c_bookings
           (booking_ref, client_email, airline, flight_number, route, travel_date, fare_family,
            passengers_json, contact_name, contact_phone, contact_email, total_price_pkr,
            payment_method, payment_tid, status, synced_to_owner)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            booking_ref,
            client_email,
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
        "status": status,
        "synced_to_owner": bool(synced_to_owner),
    }


@app.get("/api/bookings/my")
def api_my_bookings(
    authorization: Optional[str] = Header(default=None),
    query: str = "",
):
    """Search B2C bookings by signed-in account, Booking Ref, or Mobile/WhatsApp number."""
    conn = get_db()
    q = (query or "").strip()
    if q:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM b2c_bookings WHERE UPPER(booking_ref) = UPPER(?) OR contact_phone LIKE ? ORDER BY id DESC LIMIT 25",
                (q, f"%{q}%"),
            ).fetchall()
        ]
        conn.close()
        return {"ok": True, "bookings": rows}

    if authorization and authorization.startswith("Bearer "):
        ctok = authorization.split(" ", 1)[1].strip()
        csess = ACTIVE_CLIENT_SESSIONS.get(ctok)
        if csess:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM b2c_bookings WHERE client_email = ? ORDER BY id DESC LIMIT 50",
                    (csess["email"],),
                ).fetchall()
            ]
            conn.close()
            return {"ok": True, "bookings": rows}

    conn.close()
    return {"ok": True, "bookings": []}


@app.post("/api/inquiries")
def api_submit_inquiry(payload: dict):
    """Handle Umrah, Global Visa & Holiday Package quote requests."""
    inq_type = (payload.get("inquiry_type") or "Umrah").strip()
    full_name = (payload.get("full_name") or "").strip()
    phone = (payload.get("phone") or "").strip()
    details = (payload.get("details") or "").strip()
    travel_date = (payload.get("travel_date") or "").strip()
    if not full_name or not phone:
        raise HTTPException(status_code=400, detail="Full Name and WhatsApp/Mobile are required")
    conn = get_db()
    conn.execute(
        "INSERT INTO b2c_inquiries (inquiry_type, full_name, phone, details, travel_date) VALUES (?, ?, ?, ?, ?)",
        (inq_type, full_name, phone, details, travel_date),
    )
    conn.commit()
    conn.close()
    return {"ok": True, "message": f"Your {inq_type} request has been received! Our 24/7 Flyvex Lahore desk will contact you shortly."}


if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=int(os.environ.get("PORT", 8081)))
