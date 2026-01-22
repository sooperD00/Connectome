"""
Connectome - Curiosity infrastructure.

A dialogic learning facilitator with annotation feedback loop.
Run with: uvicorn main:app --reload
"""
from dotenv import load_dotenv
load_dotenv()

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from db import init_db
from routes import chat, sessions, topology

# --- App setup ---

app = FastAPI(
    title="Connectome",
    description="Curiosity infrastructure - a dialogic learning facilitator",
    version="0.2.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- Mount routes ---

app.include_router(chat.router)
app.include_router(sessions.router)
app.include_router(topology.router)


# --- Startup ---

@app.on_event("startup")
async def startup():
    init_db()


# --- Health check ---

@app.get("/health")
async def health():
    return {"status": "ok", "service": "connectome"}


# --- Static files ---

@app.get("/styles.css")
async def styles():
    return FileResponse("../frontend/styles.css", media_type="text/css")

@app.get("/")
async def root():
    return FileResponse("../frontend/index.html")

@app.get("/topology.html")
async def topology_page():
    return FileResponse("../frontend/topology.html")
