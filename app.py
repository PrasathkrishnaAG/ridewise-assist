"""FastAPI web server for RideWise Assist (Auth + Chat API + Web UI)."""

from __future__ import annotations

import os
import secrets
from pathlib import Path
from typing import Any, Literal

from dotenv import load_dotenv
from fastapi import Cookie, FastAPI, HTTPException, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from src.agent import RideWiseAgent
from src.auth import create_session_token, verify_session_token
from src.db import AuthContext, RideWiseDB
from src.policies import PolicyRetriever

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="RideWise Assist", version="1.0.0")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

db = RideWiseDB()
policies = PolicyRetriever()
agent = RideWiseAgent(db=db, policies=policies)

# In-memory multi-turn conversation store keyed by conversation_id
CONVERSATIONS: dict[str, dict[str, Any]] = {}


class LoginRequest(BaseModel):
    role: Literal["customer", "support_agent"]
    customer_id: str | None = None
    phone_last4: str | None = None
    agent_id: str | None = None
    passcode: str | None = None


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    conversation_id: str | None = None


def _require_session(rw_session: str | None) -> tuple[AuthContext, dict[str, Any]]:
    payload = verify_session_token(rw_session)
    if not payload:
        raise HTTPException(status_code=401, detail="Not authenticated. Please sign in.")
    auth = AuthContext(role=payload["role"], customer_id=payload.get("customer_id"))
    return auth, payload


@app.get("/")
def index() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "model": agent.model,
        "llm_configured": bool(os.getenv("OPENAI_API_KEY")),
        "policy_chunks": len(policies.chunks),
    }


@app.get("/api/session")
def get_session(rw_session: str | None = Cookie(default=None)) -> dict[str, Any]:
    payload = verify_session_token(rw_session)
    if not payload:
        return {"authenticated": False}
    info: dict[str, Any] = {
        "authenticated": True,
        "role": payload["role"],
        "customer_id": payload.get("customer_id"),
        "display_name": payload.get("display_name", ""),
        "model": agent.model,
    }
    if payload["role"] == "customer" and payload.get("customer_id"):
        cust = db.verify_customer_exists(payload["customer_id"])
        if cust:
            info["customer_tier"] = cust["customer_tier"]
            info["kyc_status"] = cust["kyc_status"]
            info["city"] = cust["city"]
    return info


@app.post("/api/login")
def login(req: LoginRequest, response: Response) -> dict[str, Any]:
    if req.role == "customer":
        cid = (req.customer_id or "").strip().upper()
        if not cid:
            raise HTTPException(status_code=400, detail="Please enter your customer_id (e.g., CUST0001).")
        cust = db.verify_customer_exists(cid)
        if not cust:
            raise HTTPException(status_code=404, detail=f"Customer '{cid}' was not found.")
        # Optional phone last-4 check if provided by user
        if req.phone_last4 and req.phone_last4.strip():
            profile = db.get_customer_profile(AuthContext(role="customer", customer_id=cid))
            actual_last4 = str(profile.get("phone", ""))[-4:]
            if req.phone_last4.strip() != actual_last4:
                raise HTTPException(status_code=401, detail="Phone verification digits do not match.")

        auth = AuthContext(role="customer", customer_id=cid)
        token = create_session_token(auth, display_name=cust["full_name"])
        response.set_cookie(
            key="rw_session",
            value=token,
            httponly=True,
            samesite="lax",
            max_age=60 * 60 * 8,
        )
        return {
            "authenticated": True,
            "role": "customer",
            "customer_id": cid,
            "display_name": cust["full_name"],
            "customer_tier": cust["customer_tier"],
            "kyc_status": cust["kyc_status"],
            "city": cust["city"],
            "model": agent.model,
        }

    # support_agent
    expected_pass = os.getenv("AGENT_DEMO_PASSCODE", "ridewise-ops")
    entered_pass = (req.passcode or "").strip()
    if entered_pass != expected_pass:
        raise HTTPException(status_code=401, detail="Invalid Support Agent passcode.")

    agent_name = (req.agent_id or "AGENT-OPS").strip() or "AGENT-OPS"
    auth = AuthContext(role="support_agent", customer_id=None)
    token = create_session_token(auth, display_name=agent_name)
    response.set_cookie(
        key="rw_session",
        value=token,
        httponly=True,
        samesite="lax",
        max_age=60 * 60 * 8,
    )
    return {
        "authenticated": True,
        "role": "support_agent",
        "customer_id": None,
        "display_name": agent_name,
        "model": agent.model,
    }


@app.post("/api/logout")
def logout(response: Response) -> dict[str, Any]:
    response.delete_cookie("rw_session")
    return {"authenticated": False}


@app.post("/api/conversation/new")
def new_conversation(rw_session: str | None = Cookie(default=None)) -> dict[str, Any]:
    auth, payload = _require_session(rw_session)
    conv_id = secrets.token_hex(12)
    CONVERSATIONS[conv_id] = {
        "role": auth.role,
        "customer_id": auth.normalized_customer_id(),
        "messages": [],
    }
    return {"conversation_id": conv_id, "role": payload["role"]}


@app.post("/api/chat")
def chat(req: ChatRequest, rw_session: str | None = Cookie(default=None)) -> dict[str, Any]:
    auth, _ = _require_session(rw_session)
    conv_id = req.conversation_id
    if not conv_id or conv_id not in CONVERSATIONS:
        conv_id = secrets.token_hex(12)
        CONVERSATIONS[conv_id] = {
            "role": auth.role,
            "customer_id": auth.normalized_customer_id(),
            "messages": [],
        }

    conv = CONVERSATIONS[conv_id]
    # Prevent reusing a conversation across different role/customer sessions
    if conv["role"] != auth.role or conv["customer_id"] != auth.normalized_customer_id():
        raise HTTPException(status_code=403, detail="Conversation does not belong to the active session.")

    reply = agent.chat(auth=auth, history=conv["messages"], user_message=req.message.strip())
    conv["messages"].append({"role": "user", "content": req.message.strip()})
    conv["messages"].append({"role": "assistant", "content": reply.answer})

    return {
        "conversation_id": conv_id,
        "answer": reply.answer,
        "verification": reply.verification,
        "citations": reply.citations,
        "model": reply.model,
        "degraded": reply.degraded,
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app:app",
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "8000")),
        reload=False,
    )
