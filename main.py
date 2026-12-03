"""
Flyvex B2B Agent Desk — Closed-Loop Travel Agent Portal
Powered by AL-AMEER GLOBAL TOUR AND TRAVELS (Shop No 1, Hanif Park Chowk, Badami Bagh, Lahore)

Ultra-lightweight stack ONLY:
- FastAPI + Uvicorn
- httpx.AsyncClient (authenticates & proxies strictly to Owner Command Center Bridge via X-Bridge-Secret)
- SQLite (local agent booking ledger mirror)
- Vanilla HTML/CSS/JS (index.html)
- Strict Login-First B2B Gate (NO self-signup), ZERO Dummy Tickets, ZERO Selenium/Chrome
"""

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
DB_PATH = os.path.join(BASE_DIR, "agent_portal.db")

OWNER_BRIDGE_URL = os.environ.get("OWNER_BRIDGE_URL", "https://al-ameer-global-owner.onrender.com").rstrip("/")
BRIDGE_SECRET = os.environ.get("BRIDGE_SECRET", "alameer_bridge_786").strip()
HEAD_OFFICE_WHATSAPP = os.environ.get("HEAD_OFFICE_WHATSAPP", "923001110101").strip()
HEAD_OFFICE_CALL = os.environ.get("HEAD_OFFICE_CALL", "+92 300 1110101").strip()

# Isolated in-memory agent sessions (mapped to Owner Bridge agent_token)
ACTIVE_AGENT_SESSIONS: dict[str, dict[str, Any]] = {}


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    conn = get_db()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS agent_bookings_mirror (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            booking_ref TEXT NOT NULL UNIQUE,
            agent_id TEXT NOT NULL,
            agent_name TEXT NOT NULL DEFAULT '',
            airline TEXT NOT NULL DEFAULT '',
            flight_number TEXT NOT NULL DEFAULT '',
            route TEXT NOT NULL DEFAULT '',
            travel_date TEXT NOT NULL DEFAULT '',
            fare_family TEXT NOT NULL DEFAULT 'Lite',
            passengers_json TEXT NOT NULL DEFAULT '[]',
            contact_name TEXT NOT NULL DEFAULT '',
            contact_phone TEXT NOT NULL DEFAULT '',
            net_price_pkr INTEGER NOT NULL DEFAULT 0,
            payment_method TEXT NOT NULL DEFAULT '',
            payment_tid TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'SUBMITTED_TO_OWNER',
            synced_to_owner INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        )
    """)
    conn.commit()
    conn.close()


init_db()
app = FastAPI(title="Flyvex B2B Agent Desk — AL-AMEER GLOBAL")


def _bridge_headers(owner_agent_token: str = "") -> dict[str, str]:
    hdrs = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-Bridge-Secret": BRIDGE_SECRET,
    }
    if owner_agent_token:
        hdrs["Authorization"] = f"Bearer {owner_agent_token}"
    return hdrs


def _require_agent(authorization: Optional[str]) -> dict[str, Any]:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="B2B Agent login required")
    tok = authorization.split(" ", 1)[1].strip()
    sess = ACTIVE_AGENT_SESSIONS.get(tok)
    if not sess or time.time() > sess["expires_at"]:
        ACTIVE_AGENT_SESSIONS.pop(tok, None)
        raise HTTPException(status_code=401, detail="Agent session expired — please sign in again")
    return {"portal_token": tok, **sess}


# ==================== UI & STATIC ====================
@app.get("/", response_class=HTMLResponse)
def agent_home():
    with open(os.path.join(BASE_DIR, "index.html"), "r", encoding="utf-8") as f:
        return HTMLResponse(content=f.read())


@app.get("/logo.png")
def agent_logo():
    lp = os.path.join(BASE_DIR, "logo.png")
    if os.path.exists(lp):
        return FileResponse(lp, media_type="image/png")
    raise HTTPException(status_code=404, detail="Logo not found")


# ==================== STRICT CLOSED-LOOP B2B AGENT AUTH ====================
@app.post("/api/b2b/login")
async def api_b2b_login(payload: dict):
    """
    Strictly authenticates Owner-issued Agent ID (e.g. AAG-01) + Password
    against Owner Command Center Bridge (`POST {OWNER_BRIDGE_URL}/api/bridge/agent-login`).
    No self-signup allowed.
    """
    agent_id = (payload.get("agent_id") or "").strip().upper()
    password = (payload.get("password") or "").strip()
    if not agent_id or not password:
        raise HTTPException(status_code=400, detail="Agent ID and Password are required")
    if not OWNER_BRIDGE_URL or not BRIDGE_SECRET:
        raise HTTPException(status_code=503, detail="Owner Bridge URL or BRIDGE_SECRET not configured on server")

    try:
        async with httpx.AsyncClient(timeout=14.0) as client:
            r = await client.post(
                f"{OWNER_BRIDGE_URL}/api/bridge/agent-login",
                headers=_bridge_headers(),
                json={"agent_id": agent_id, "password": password},
            )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Unable to reach AL-AMEER Head Office Bridge: {str(exc)[:120]}")

    if r.status_code != 200:
        try:
            detail = r.json().get("detail") or "Invalid Agent ID or Password"
        except Exception:
            detail = f"Authentication rejected (HTTP {r.status_code})"
        raise HTTPException(status_code=r.status_code, detail=detail)

    data = r.json()
    owner_agent_token = data.get("agent_token") or ""
    agent_profile = data.get("agent") or {"agent_id": agent_id, "full_name": agent_id}
    expires_in = int(data.get("expires_in") or 28800)

    portal_token = f"fvx_agt_{secrets.token_urlsafe(28)}"
    ACTIVE_AGENT_SESSIONS[portal_token] = {
        "owner_agent_token": owner_agent_token,
        "agent": agent_profile,
        "expires_at": time.time() + expires_in,
    }
    return {
        "ok": True,
        "token": portal_token,
        "expires_in": expires_in,
        "agent": agent_profile,
    }


@app.post("/api/b2b/logout")
def api_b2b_logout(authorization: Optional[str] = Header(default=None)):
    if authorization and authorization.startswith("Bearer "):
        tok = authorization.split(" ", 1)[1].strip()
        ACTIVE_AGENT_SESSIONS.pop(tok, None)
    return {"ok": True}


@app.get("/api/b2b/me")
def api_b2b_me(authorization: Optional[str] = Header(default=None)):
    sess = _require_agent(authorization)
    return {
        "ok": True,
        "agent": sess["agent"],
        "head_office": {
            "name": "AL-AMEER GLOBAL TOUR AND TRAVELS",
            "address": "Shop No 1, Hanif Park Chowk, Badami Bagh, Lahore, Pakistan",
            "whatsapp": HEAD_OFFICE_WHATSAPP,
            "call": HEAD_OFFICE_CALL,
        },
    }


@app.get("/api/b2b/config")
async def api_b2b_config(authorization: Optional[str] = Header(default=None)):
    """Fetch settlement accounts (Faysal Bank, UBL, NayaPay, JazzCash) & active group deals from Owner Bridge."""
    _require_agent(authorization)
    payment_accounts = []
    bridge_connected = False
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.get(f"{OWNER_BRIDGE_URL}/api/bridge/config", headers=_bridge_headers())
        if r.status_code == 200:
            bridge_connected = True
            payment_accounts = r.json().get("payment_accounts") or []
    except Exception:
        pass

    return {
        "ok": True,
        "bridge_connected": bridge_connected,
        "payment_accounts": payment_accounts,
        "head_office": {
            "name": "AL-AMEER GLOBAL TOUR AND TRAVELS",
            "address": "Shop No 1, Hanif Park Chowk, Badami Bagh, Lahore, Pakistan",
            "whatsapp": HEAD_OFFICE_WHATSAPP,
            "call": HEAD_OFFICE_CALL,
        },
    }


# ==================== B2B AGENT LIVE FARE SEARCH (SERPAPI + TRAVELPAYOUTS VIA OWNER BRIDGE) ====================
_OWNER_SECRET_FIELDS = ("net_fare", "raw_net_fare", "tax_buffer_pkr", "pak_tax_buffer_percent", "markup_pkr", "secret_profit_pkr", "source_engine")


def _sanitize_b2b_offers(offers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """STRICT PROFIT SECRECY: Never expose Owner net cost, tax buffer, or secret profit to sub-agents."""
    return [{k: v for k, v in it.items() if k not in _OWNER_SECRET_FIELDS} for it in offers if isinstance(it, dict)]


@app.post("/api/b2b/flights/search")
async def api_b2b_flights_search(
    payload: dict,
    authorization: Optional[str] = Header(default=None),
):
    """
    Calls Owner Bridge `POST /api/bridge/flights/search?channel=b2b` with the agent's
    Owner Bridge Bearer token. Returns B2B Agent Rates ONLY — hiding Owner net cost & profit.
    """
    sess = _require_agent(authorization)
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

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            r = await client.post(
                f"{OWNER_BRIDGE_URL}/api/bridge/flights/search",
                params={"channel": "b2b"},
                headers=_bridge_headers(sess["owner_agent_token"]),
                json={
                    "channel": "b2b",
                    "mode": "agent",
                    "origin": origin,
                    "destination": destination,
                    "departure_date": depart_date,
                    "return_date": return_date,
                    "cabin": cabin,
                    "trip_type": trip_type,
                    "passengers": passengers,
                },
            )
    except Exception as exc:
        return {
            "ok": True,
            "results": [],
            "message": f"Unable to reach Head Office Bridge ({str(exc)[:90]}). Please retry or contact Head Office WhatsApp.",
        }

    if r.status_code == 401 or r.status_code == 403:
        ACTIVE_AGENT_SESSIONS.pop(sess["portal_token"], None)
        raise HTTPException(status_code=r.status_code, detail="Agent session revoked or expired at Head Office.")

    if r.status_code != 200:
        return {
            "ok": True,
            "results": [],
            "message": f"Head Office Bridge returned HTTP {r.status_code}.",
        }

    data = r.json()
    results = _sanitize_b2b_offers(data.get("results") or [])
    if direct_only:
        results = [f for f in results if int(f.get("stops") or 0) == 0]

    return {
        "ok": True,
        "agent_id": sess["agent"]["agent_id"],
        "pricing_mode": "AGENT",
        "results": results,
        "message": data.get("message") or (
            f"Loaded {len(results)} live B2B Agent Net Fare(s) for {origin} → {destination}."
            if results
            else f"No live B2B inventory for {origin} → {destination} on {depart_date}. Try another date or contact Head Office Desk."
        ),
    }


# ==================== AGENT BOOKING SUBMISSION & LEDGER ====================
@app.post("/api/b2b/bookings")
async def api_b2b_submit_booking(
    payload: dict,
    authorization: Optional[str] = Header(default=None),
):
    """Submit passenger details + payment reference directly to Owner Bridge for ticket issuance."""
    sess = _require_agent(authorization)
    contact_name = (payload.get("contact_name") or "").strip()
    contact_phone = (payload.get("contact_phone") or "").strip()
    if not contact_name or not contact_phone:
        raise HTTPException(status_code=400, detail="Passenger Name and Contact Mobile/WhatsApp are required")

    agent_id = sess["agent"]["agent_id"]
    agent_name = sess["agent"].get("full_name", agent_id)
    booking_ref = f"AGT-{secrets.token_hex(3).upper()}"
    synced_to_owner = 0
    bridge_status = "PENDING_OWNER_ISSUE"

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.post(
                f"{OWNER_BRIDGE_URL}/api/bridge/bookings",
                headers=_bridge_headers(sess["owner_agent_token"]),
                json=payload,
            )
        if r.status_code == 200:
            bdata = r.json()
            booking_ref = bdata.get("booking_ref") or booking_ref
            bridge_status = bdata.get("status") or "SUBMITTED_TO_OWNER"
            synced_to_owner = 1
        elif r.status_code in (401, 403):
            ACTIVE_AGENT_SESSIONS.pop(sess["portal_token"], None)
            raise HTTPException(status_code=r.status_code, detail="Agent session revoked at Head Office")
    except HTTPException:
        raise
    except Exception:
        pass

    conn = get_db()
    conn.execute(
        """INSERT INTO agent_bookings_mirror
           (booking_ref, agent_id, agent_name, airline, flight_number, route, travel_date, fare_family,
            passengers_json, contact_name, contact_phone, net_price_pkr, payment_method, payment_tid, status, synced_to_owner)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            booking_ref,
            agent_id,
            agent_name,
            str(payload.get("airline") or ""),
            str(payload.get("flight_number") or ""),
            str(payload.get("route") or ""),
            str(payload.get("travel_date") or ""),
            str(payload.get("fare_family") or "Lite"),
            json.dumps(payload.get("passengers") or []),
            contact_name,
            contact_phone,
            max(0, int(payload.get("total_price_pkr") or 0)),
            str(payload.get("payment_method") or ""),
            str(payload.get("payment_tid") or ""),
            bridge_status,
            synced_to_owner,
        ),
    )
    conn.commit()
    conn.close()

    return {
        "ok": True,
        "booking_ref": booking_ref,
        "agent_id": agent_id,
        "status": bridge_status,
        "synced_to_owner": bool(synced_to_owner),
    }


@app.get("/api/b2b/my-bookings")
def api_b2b_my_bookings(authorization: Optional[str] = Header(default=None)):
    """Return logged-in agent's bookings & summary ledger."""
    sess = _require_agent(authorization)
    agent_id = sess["agent"]["agent_id"]
    conn = get_db()
    rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM agent_bookings_mirror WHERE agent_id = ? ORDER BY id DESC LIMIT 100",
            (agent_id,),
        ).fetchall()
    ]
    conn.close()

    total_volume = sum(int(r.get("net_price_pkr") or 0) for r in rows)
    synced_count = sum(1 for r in rows if r.get("synced_to_owner"))
    return {
        "ok": True,
        "agent_id": agent_id,
        "bookings": rows,
        "ledger": {
            "total_bookings": len(rows),
            "synced_to_owner": synced_count,
            "total_net_volume_pkr": total_volume,
        },
    }


if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=int(os.environ.get("PORT", 8082)))
