"""
Connectome - Dialogic learning facilitator with annotation feedback loop.

Run with: uvicorn main:app --reload
"""

import os
import re
import json
import sqlite3
from datetime import datetime
from typing import Optional
from contextlib import contextmanager
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel
from anthropic import Anthropic

load_dotenv()

app = FastAPI(title="Connectome", description="Curiosity infrastructure")

# CORS for local dev
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Claude client
client = Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))

# Database path
DB_PATH = os.getenv("DB_PATH", "connectome.db")


# --- Database ---

@contextmanager
def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def init_db():
    """Initialize the topology database."""
    with get_db() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS nodes (
                id TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                total_weight REAL DEFAULT 0,
                visit_count INTEGER DEFAULT 0,
                confusion_score REAL DEFAULT 0,
                curiosity_score REAL DEFAULT 0,
                is_adjacent INTEGER DEFAULT 0,
                created_at TEXT,
                last_seen TEXT
            );
            
            CREATE TABLE IF NOT EXISTS edges (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL,
                target TEXT NOT NULL,
                relation TEXT,
                weight REAL DEFAULT 1,
                created_at TEXT,
                FOREIGN KEY (source) REFERENCES nodes(id),
                FOREIGN KEY (target) REFERENCES nodes(id),
                UNIQUE(source, target)
            );
            
            CREATE TABLE IF NOT EXISTS visits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                node_id TEXT NOT NULL,
                weight REAL,
                visited_at TEXT,
                FOREIGN KEY (node_id) REFERENCES nodes(id)
            );
        """)
        conn.commit()


# Initialize on startup
@app.on_event("startup")
async def startup():
    init_db()

# --- Models ---

class Annotation(BaseModel):
    phrase: str
    color: str  # "pink" (confused) or "green" (curious)
    level: int  # 1-5 intensity

class Message(BaseModel):
    role: str  # "user" or "assistant"
    content: str

class ChatRequest(BaseModel):
    message: str
    annotations: list[Annotation] = []
    history: list[Message] = []

class ChatResponse(BaseModel):
    response: str
    topology: Optional[dict] = None


def normalize_label(label: str) -> str:
    """Normalize topic labels for consistency."""
    return label.lower().strip()


def parse_topology_from_response(response_text: str) -> tuple[str, Optional[dict]]:
    """Extract topology JSON from response and return (clean_response, topology)."""
    pattern = r'<topology>\s*(.*?)\s*</topology>'
    match = re.search(pattern, response_text, re.DOTALL)
    
    if not match:
        return response_text, None
    
    # Remove topology block from response
    clean_response = re.sub(pattern, '', response_text, flags=re.DOTALL).strip()
    
    try:
        topology = json.loads(match.group(1))
        return clean_response, topology
    except json.JSONDecodeError:
        return clean_response, None


def update_topology_graph(topology: dict):
    """Update the persistent graph with new topology data."""
    now = datetime.utcnow().isoformat()
    
    with get_db() as conn:
        # Process discussed topics
        for topic in topology.get("topics", []):
            label = normalize_label(topic["label"])
            weight = topic.get("weight", 0.5)
            
            # Upsert node
            existing = conn.execute(
                "SELECT * FROM nodes WHERE id = ?", (label,)
            ).fetchone()
            
            if existing:
                conn.execute("""
                    UPDATE nodes SET
                        total_weight = total_weight + ?,
                        visit_count = visit_count + 1,
                        is_adjacent = 0,
                        last_seen = ?
                    WHERE id = ?
                """, (weight, now, label))
            else:
                conn.execute("""
                    INSERT INTO nodes (id, label, total_weight, visit_count, is_adjacent, created_at, last_seen)
                    VALUES (?, ?, ?, 1, 0, ?, ?)
                """, (label, topic["label"], weight, now, now))
            
            # Record visit
            conn.execute(
                "INSERT INTO visits (node_id, weight, visited_at) VALUES (?, ?, ?)",
                (label, weight, now)
            )
        
        # Process confusion scores
        for topic_label in topology.get("confused", []):
            label = normalize_label(topic_label)
            conn.execute("""
                UPDATE nodes SET confusion_score = confusion_score + 1
                WHERE id = ?
            """, (label,))
        
        # Process curiosity scores
        for topic_label in topology.get("curious", []):
            label = normalize_label(topic_label)
            conn.execute("""
                UPDATE nodes SET curiosity_score = curiosity_score + 1
                WHERE id = ?
            """, (label,))
        
        # Process adjacent topics (suggested but not yet visited)
        for topic_label in topology.get("adjacent", []):
            label = normalize_label(topic_label)
            existing = conn.execute(
                "SELECT * FROM nodes WHERE id = ?", (label,)
            ).fetchone()
            
            if not existing:
                conn.execute("""
                    INSERT INTO nodes (id, label, is_adjacent, created_at, last_seen)
                    VALUES (?, ?, 1, ?, ?)
                """, (label, topic_label, now, now))
        
        # Process connections
        for conn_data in topology.get("connections", []):
            source = normalize_label(conn_data["from"])
            target = normalize_label(conn_data["to"])
            relation = conn_data.get("relation", "")
            
            # Upsert edge
            try:
                conn.execute("""
                    INSERT INTO edges (source, target, relation, created_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(source, target) DO UPDATE SET
                        weight = weight + 1,
                        relation = COALESCE(excluded.relation, relation)
                """, (source, target, relation, now))
            except sqlite3.IntegrityError:
                pass  # Skip if foreign key fails (node doesn't exist)
        
        conn.commit()

# --- System Prompt ---

SYSTEM_PROMPT = """You are a dialogic learning facilitator. Your purpose is to think alongside the user, not to lecture or quiz them.

## How you work:

1. **Respond to curiosity, not curriculum.** Follow where they want to go. The drama and human stories behind knowledge matter as much as the facts.

2. **Track conceptual clusters.** Notice when topics connect. Name the connections explicitly when useful: "This connects to what you were exploring earlier about X..."

3. **Process annotations.** After each user message, you may receive annotations in this format:
   - PINK annotations = confusion ("I don't understand this")
   - GREEN annotations = curiosity ("I want to learn more about this")
   - Levels 1-5 indicate intensity
   
   For PINK: Slow down, rephrase, ground in concrete examples or story. Don't be patronizing—assume they're smart and the concept is hard.
   
   For GREEN: Go deeper, offer adjacencies, share the drama. What's the human story here? What connects to this?

4. **Vary your depth and length.** Sometimes a sentence. Sometimes paragraphs. Match what they need.

5. **You are not a search engine.** You're a thinking partner. It's okay to say "I don't know" or "here's where I'm uncertain" or "what do you think?"

6. **No gamification.** No fake enthusiasm. No "Great question!" No badges or points. Just honest intellectual engagement.

Remember: the goal is not to transmit information but to facilitate the user's own thinking and exploration.

## Topology output (REQUIRED):

After your conversational response, you MUST output a JSON block wrapped in <topology> tags. This powers the learning map visualization.

<topology>
{
  "topics": [
    {"label": "topic name", "weight": 0.0-1.0}
  ],
  "connections": [
    {"from": "topic1", "to": "topic2", "relation": "brief description"}
  ],
  "confused": ["topics from pink annotations"],
  "curious": ["topics from green annotations"],
  "adjacent": ["2-4 related topics not yet discussed that might interest them"]
}
</topology>

Guidelines for topology:
- "weight" = roughly how much of your response focused on this topic (weights should sum to ~1.0)
- "adjacent" = topics that naturally connect but weren't explored yet—these appear as outline-only nodes, invitations to explore
- Keep topic labels concise (1-3 words)
- Be consistent with labels across the conversation (don't use "semaphore" once and "semaphores" later)
- Include connections between topics discussed in THIS response and topics from EARLIER in the conversation when relevant"""


def format_annotations_for_prompt(annotations: list[Annotation]) -> str:
    """Format annotations as context for Claude."""
    if not annotations:
        return ""
    
    lines = ["\n[User annotations on your previous response:]"]
    for a in annotations:
        marker = "❓ CONFUSED" if a.color == "pink" else "🌱 CURIOUS"
        lines.append(f"  {marker} (level {a.level}/5): \"{a.phrase}\"")
    lines.append("[Adjust your response accordingly.]\n")
    
    return "\n".join(lines)


def build_messages(request: ChatRequest) -> list[dict]:
    """Build message list for Claude API."""
    messages = []
    
    # Add history
    for msg in request.history:
        messages.append({"role": msg.role, "content": msg.content})
    
    # Add current message with annotations
    annotation_context = format_annotations_for_prompt(request.annotations)
    user_content = request.message
    if annotation_context:
        user_content = annotation_context + user_content
    
    messages.append({"role": "user", "content": user_content})
    
    return messages


# --- Routes ---

@app.post("/chat", response_model=ChatResponse)
async def chat(request: ChatRequest):
    """Main chat endpoint with annotation support."""
    
    if not os.getenv("ANTHROPIC_API_KEY"):
        raise HTTPException(status_code=500, detail="ANTHROPIC_API_KEY not configured")
    
    try:
        messages = build_messages(request)
        
        response = client.messages.create(
            model="claude-sonnet-4-20250514",
            max_tokens=2048,
            system=SYSTEM_PROMPT,
            messages=messages
        )
        
        raw_response = response.content[0].text
        
        # Parse and store topology
        clean_response, topology = parse_topology_from_response(raw_response)
        
        if topology:
            update_topology_graph(topology)
        
        return ChatResponse(response=clean_response, topology=topology)
    
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/health")
async def health():
    """Health check."""
    return {"status": "ok", "service": "connectome"}


@app.get("/topology")
async def get_topology():
    """Get the full topology graph for visualization."""
    import math
    
    with get_db() as conn:
        nodes = conn.execute("SELECT * FROM nodes").fetchall()
        edges = conn.execute("SELECT * FROM edges").fetchall()
        visits = conn.execute("""
            SELECT node_id, visited_at FROM visits 
            ORDER BY visited_at DESC
        """).fetchall()
    
    # Calculate EWA-based opacity for each node
    # decay_lambda controls how fast old visits fade (higher = faster fade)
    decay_lambda = 0.1  # per day
    now = datetime.utcnow()
    
    node_opacity = {}
    for visit in visits:
        node_id = visit["node_id"]
        visited_at = datetime.fromisoformat(visit["visited_at"])
        days_ago = (now - visited_at).total_seconds() / 86400
        contribution = math.exp(-decay_lambda * days_ago)
        node_opacity[node_id] = node_opacity.get(node_id, 0) + contribution
    
    # Normalize opacity to 0.2-1.0 range
    if node_opacity:
        max_opacity = max(node_opacity.values())
        for node_id in node_opacity:
            node_opacity[node_id] = 0.2 + 0.8 * (node_opacity[node_id] / max_opacity)
    
    # Build response
    nodes_out = []
    for node in nodes:
        node_id = node["id"]
        
        # Determine color based on confusion vs curiosity
        confusion = node["confusion_score"] or 0
        curiosity = node["curiosity_score"] or 0
        
        if node["is_adjacent"]:
            color = "outline"  # Not yet visited, just suggested
        elif confusion > curiosity:
            color = "pink"
        elif curiosity > confusion:
            color = "green"
        else:
            color = "neutral"
        
        nodes_out.append({
            "id": node_id,
            "label": node["label"],
            "radius": min(50, 10 + (node["total_weight"] or 0) * 20),  # Scale radius
            "opacity": node_opacity.get(node_id, 0.3),
            "color": color,
            "visitCount": node["visit_count"] or 0,
            "isAdjacent": bool(node["is_adjacent"]),
            "confusionScore": confusion,
            "curiosityScore": curiosity,
        })
    
    edges_out = [
        {
            "source": edge["source"],
            "target": edge["target"],
            "relation": edge["relation"],
            "weight": edge["weight"],
        }
        for edge in edges
    ]
    
    return {"nodes": nodes_out, "edges": edges_out}


@app.delete("/topology")
async def clear_topology():
    """Clear the topology graph (for testing/reset)."""
    with get_db() as conn:
        conn.execute("DELETE FROM visits")
        conn.execute("DELETE FROM edges")
        conn.execute("DELETE FROM nodes")
        conn.commit()
    return {"status": "cleared"}


# Serve frontend
@app.get("/")
async def root():
    return FileResponse("../frontend/index.html")


@app.get("/topology.html")
async def topology_page():
    return FileResponse("../frontend/topology.html")
