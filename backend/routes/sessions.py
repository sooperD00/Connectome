import json

"""
Session management endpoints.

This is where persistence happens. Frontend accumulates in localStorage,
then POSTs here when user chooses to save.
"""

from datetime import datetime, timedelta
from fastapi import APIRouter, HTTPException
from sqlmodel import select

from db import get_session, generate_access_key
from models import (
    Session, Node, Edge, Visit, 
    SessionCreate, SessionResponse, Visibility
)

router = APIRouter()

# Unclaimed sessions expire after 30 days
SESSION_TTL_DAYS = 30


def normalize_label(label: str) -> str:
    """Normalize topic labels for matching."""
    return label.lower().strip()


@router.post("/sessions", response_model=SessionResponse)
async def create_session(request: SessionCreate):
    """
    Save a session from frontend's accumulated data.
    
    Returns an access key the user can bookmark to return.
    """
    access_key = generate_access_key()
    now = datetime.utcnow()
    expires_at = now + timedelta(days=SESSION_TTL_DAYS)
    
    with get_session() as db:
        # Check for key collision (unlikely but possible)
        while db.exec(select(Session).where(Session.access_key == access_key)).first():
            access_key = generate_access_key()
        
        # Serialize history to JSON (save the whole chat)
        history_json = json.dumps([{"role": m.role, "content": m.content} for m in request.history])

        # Create session
        session = Session(
            access_key=access_key,  # excited-purple-lemur
            seed_topic=request.seed_topic,
            history_json=history_json,  # whole chat
            visibility=request.visibility,
            created_at=now,
            updated_at=now,
            expires_at=expires_at,
        )
        db.add(session)
        db.commit()
        db.refresh(session)
        
        # Process topology nodes
        topology = request.topology
        node_id_map = {}  # label_normalized -> node.id
        
        for topic in topology.get("topics", []):
            label = topic["label"]
            label_norm = normalize_label(label)
            weight = topic.get("weight", 0.5)
            
            node = Node(
                session_id=session.id,
                label=label,
                label_normalized=label_norm,
                total_weight=weight,
                visit_count=1,
                created_at=now,
                last_seen=now,
            )
            db.add(node)
            db.commit()
            db.refresh(node)
            node_id_map[label_norm] = node.id
            
            # Record initial visit
            visit = Visit(node_id=node.id, weight=weight, visited_at=now)
            db.add(visit)
        
        # Process adjacent topics
        for label in topology.get("adjacent", []):
            label_norm = normalize_label(label)
            if label_norm not in node_id_map:
                node = Node(
                    session_id=session.id,
                    label=label,
                    label_normalized=label_norm,
                    is_adjacent=True,
                    created_at=now,
                    last_seen=now,
                )
                db.add(node)
                db.commit()
                db.refresh(node)
                node_id_map[label_norm] = node.id
        
        # Process confusion/curiosity scores
        for label in topology.get("confused", []):
            label_norm = normalize_label(label)
            if label_norm in node_id_map:
                node = db.get(Node, node_id_map[label_norm])
                if node:
                    node.confusion_score += 1
                    db.add(node)
        
        for label in topology.get("curious", []):
            label_norm = normalize_label(label)
            if label_norm in node_id_map:
                node = db.get(Node, node_id_map[label_norm])
                if node:
                    node.curiosity_score += 1
                    db.add(node)
        
        # Process edges
        for conn in topology.get("connections", []):
            source_norm = normalize_label(conn["from"])
            target_norm = normalize_label(conn["to"])
            
            if source_norm in node_id_map and target_norm in node_id_map:
                edge = Edge(
                    session_id=session.id,
                    source_node_id=node_id_map[source_norm],
                    target_node_id=node_id_map[target_norm],
                    relation=conn.get("relation"),
                    created_at=now,
                )
                db.add(edge)
        
        db.commit()
        
        return SessionResponse(
            id=session.id,
            access_key=session.access_key,
            seed_topic=session.seed_topic,
            visibility=session.visibility,
            created_at=session.created_at,
        )


@router.get("/sessions/{access_key}")
async def get_session_by_key(access_key: str):
    """
    Load a session by access key.
    
    Returns session metadata + full topology for frontend to restore.
    """
    with get_session() as db:
        session = db.exec(
            select(Session).where(Session.access_key == access_key)
        ).first()
        
        if not session:
            raise HTTPException(status_code=404, detail="Session not found")
        
        # Update last activity
        session.updated_at = datetime.utcnow()
        # Refresh TTL on access
        if session.expires_at and not session.profile_id:
            session.expires_at = datetime.utcnow() + timedelta(days=SESSION_TTL_DAYS)
        db.add(session)
        db.commit()
        
        # Load topology
        nodes = db.exec(select(Node).where(Node.session_id == session.id)).all()
        edges = db.exec(select(Edge).where(Edge.session_id == session.id)).all()
        
        # Parse history
        history = []
        if session.history_json:
            try:
                history = json.loads(session.history_json)
            except json.JSONDecodeError:
                pass

        return {
            "id": session.id,
            "access_key": session.access_key,
            "seed_topic": session.seed_topic,
            "visibility": session.visibility,
            "created_at": session.created_at,
            "updated_at": session.updated_at,
            "history": history,
            "topology": {
                "nodes": [
                    {
                        "id": n.id,
                        "label": n.label,
                        "total_weight": n.total_weight,
                        "visit_count": n.visit_count,
                        "confusion_score": n.confusion_score,
                        "curiosity_score": n.curiosity_score,
                        "is_adjacent": n.is_adjacent,
                    }
                    for n in nodes
                ],
                "edges": [
                    {
                        "id": e.id,
                        "source_node_id": e.source_node_id,
                        "target_node_id": e.target_node_id,
                        "relation": e.relation,
                        "weight": e.weight,
                    }
                    for e in edges
                ],
            },
        }


@router.delete("/sessions/{access_key}")
async def delete_session(access_key: str):
    """Delete a session and all its topology data."""
    with get_session() as db:
        session = db.exec(
            select(Session).where(Session.access_key == access_key)
        ).first()
        
        if not session:
            raise HTTPException(status_code=404, detail="Session not found")
        
        # Cascade delete handles nodes, edges, visits
        db.delete(session)
        db.commit()
        
        return {"status": "deleted", "access_key": access_key}


@router.delete("/sessions/{access_key}/nodes/{node_id}")
async def delete_node(access_key: str, node_id: int):
    """
    Delete a single node (prune feature).
    
    Your feature: "I learned it, it's in my fingers now" or 
    "this was noise, don't need it".
    """
    with get_session() as db:
        session = db.exec(
            select(Session).where(Session.access_key == access_key)
        ).first()
        
        if not session:
            raise HTTPException(status_code=404, detail="Session not found")
        
        node = db.get(Node, node_id)
        
        if not node or node.session_id != session.id:
            raise HTTPException(status_code=404, detail="Node not found in this session")
        
        db.delete(node)
        db.commit()
        
        return {"status": "deleted", "node_id": node_id}
