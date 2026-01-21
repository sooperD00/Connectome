"""
Topology visualization endpoints.

Handles different aggregation levels:
- Session: single conversation
- Profile: all sessions in a profile
- Commons: all public sessions (the social layer)
"""

import math
from datetime import datetime
from fastapi import APIRouter, HTTPException
from sqlmodel import select

from db import get_session
from models import Session, Profile, Node, Edge, Visit, PinnedTopic, Visibility

router = APIRouter()

# EWA decay parameter (higher = faster fade)
DECAY_LAMBDA = 0.1  # per day


def compute_node_opacity(visits: list[Visit], pinned: bool = False) -> float:
    """
    Compute opacity based on EWA of visit recency.
    
    Pinned topics always return 1.0 (Crawford's feature).
    """
    if pinned:
        return 1.0
    
    if not visits:
        return 0.3
    
    now = datetime.utcnow()
    total = 0.0
    
    for visit in visits:
        days_ago = (now - visit.visited_at).total_seconds() / 86400
        total += math.exp(-DECAY_LAMBDA * days_ago)
    
    # Normalize to 0.2-1.0 range
    # Cap at some reasonable max to avoid infinity for very active nodes
    normalized = min(1.0, total / 5.0)
    return 0.2 + 0.8 * normalized


def determine_node_color(node: Node) -> str:
    """Determine node color based on state and scores."""
    if node.is_adjacent:
        return "outline"
    if node.confusion_score > node.curiosity_score:
        return "pink"
    if node.curiosity_score > node.confusion_score:
        return "green"
    return "neutral"


def format_node_for_response(node: Node, opacity: float) -> dict:
    """Format a node for the frontend visualization."""
    return {
        "id": node.id,
        "label": node.label,
        "radius": min(50, 10 + (node.total_weight or 0) * 20),
        "opacity": opacity,
        "color": determine_node_color(node),
        "visitCount": node.visit_count or 0,
        "isAdjacent": node.is_adjacent,
        "confusionScore": node.confusion_score,
        "curiosityScore": node.curiosity_score,
    }


@router.get("/topology/session/{access_key}")
async def get_session_topology(access_key: str):
    """Get topology for a single session."""
    with get_session() as db:
        session = db.exec(
            select(Session).where(Session.access_key == access_key)
        ).first()
        
        if not session:
            raise HTTPException(status_code=404, detail="Session not found")
        
        nodes = db.exec(select(Node).where(Node.session_id == session.id)).all()
        edges = db.exec(select(Edge).where(Edge.session_id == session.id)).all()
        
        # Build response
        nodes_out = []
        for node in nodes:
            visits = db.exec(select(Visit).where(Visit.node_id == node.id)).all()
            opacity = compute_node_opacity(visits)
            nodes_out.append(format_node_for_response(node, opacity))
        
        edges_out = [
            {
                "source": e.source_node_id,
                "target": e.target_node_id,
                "relation": e.relation,
                "weight": e.weight,
            }
            for e in edges
        ]
        
        return {"nodes": nodes_out, "edges": edges_out}


@router.get("/topology/profile/{access_key}")
async def get_profile_topology(access_key: str):
    """
    Get aggregated topology across all sessions in a profile.
    
    Nodes with the same label_normalized merge together.
    Pinned topics get full opacity (Crawford's feature).
    """
    with get_session() as db:
        profile = db.exec(
            select(Profile).where(Profile.access_key == access_key)
        ).first()
        
        if not profile:
            raise HTTPException(status_code=404, detail="Profile not found")
        
        # Get all sessions in this profile
        sessions = db.exec(
            select(Session).where(Session.profile_id == profile.id)
        ).all()
        session_ids = [s.id for s in sessions]
        
        if not session_ids:
            return {"nodes": [], "edges": []}
        
        # Get pinned topics for this profile
        pinned = db.exec(
            select(PinnedTopic).where(PinnedTopic.profile_id == profile.id)
        ).all()
        pinned_labels = {p.label_normalized for p in pinned}
        
        # Aggregate nodes by label_normalized
        all_nodes = db.exec(
            select(Node).where(Node.session_id.in_(session_ids))
        ).all()
        
        aggregated = {}  # label_normalized -> merged data
        
        for node in all_nodes:
            key = node.label_normalized
            if key not in aggregated:
                aggregated[key] = {
                    "label": node.label,
                    "total_weight": 0,
                    "visit_count": 0,
                    "confusion_score": 0,
                    "curiosity_score": 0,
                    "is_adjacent": node.is_adjacent,
                    "node_ids": [],
                }
            
            agg = aggregated[key]
            agg["total_weight"] += node.total_weight
            agg["visit_count"] += node.visit_count
            agg["confusion_score"] += node.confusion_score
            agg["curiosity_score"] += node.curiosity_score
            agg["node_ids"].append(node.id)
            # If any instance is not adjacent, the aggregate isn't
            if not node.is_adjacent:
                agg["is_adjacent"] = False
        
        # Build response with opacity
        nodes_out = []
        for label_norm, agg in aggregated.items():
            # Get all visits for nodes with this label
            visits = db.exec(
                select(Visit).where(Visit.node_id.in_(agg["node_ids"]))
            ).all()
            
            is_pinned = label_norm in pinned_labels
            opacity = compute_node_opacity(visits, pinned=is_pinned)
            
            # Determine color
            if agg["is_adjacent"]:
                color = "outline"
            elif agg["confusion_score"] > agg["curiosity_score"]:
                color = "pink"
            elif agg["curiosity_score"] > agg["confusion_score"]:
                color = "green"
            else:
                color = "neutral"
            
            nodes_out.append({
                "id": label_norm,  # Use normalized label as ID for aggregated view
                "label": agg["label"],
                "radius": min(50, 10 + agg["total_weight"] * 20),
                "opacity": opacity,
                "color": color,
                "visitCount": agg["visit_count"],
                "isAdjacent": agg["is_adjacent"],
                "confusionScore": agg["confusion_score"],
                "curiosityScore": agg["curiosity_score"],
                "isPinned": is_pinned,
            })
        
        # Aggregate edges (TODO: more sophisticated merging)
        all_edges = db.exec(
            select(Edge).where(Edge.session_id.in_(session_ids))
        ).all()
        
        # Build node ID to label mapping for edge translation
        node_id_to_label = {n.id: n.label_normalized for n in all_nodes}
        
        # Translate edge IDs to labels (matching the aggregated node IDs)
        seen_edges = set()
        edges_out = []
        for e in all_edges:
            source_label = node_id_to_label.get(e.source_node_id)
            target_label = node_id_to_label.get(e.target_node_id)
            if source_label and target_label:
                edge_key = (source_label, target_label)
                if edge_key not in seen_edges:
                    seen_edges.add(edge_key)
                    edges_out.append({
                        "source": source_label,
                        "target": target_label,
                        "relation": e.relation,
                        "weight": e.weight,
                    })
        
        return {"nodes": nodes_out, "edges": edges_out}


@router.get("/topology/commons")
async def get_commons_topology():
    """
    Get the public topology - all sessions with visibility='commons'.
    
    The social inhibition layer: your exploration is visible unless
    you explicitly make it private.
    """
    with get_session() as db:
        # Get all public sessions
        sessions = db.exec(
            select(Session).where(Session.visibility == Visibility.commons)
        ).all()
        session_ids = [s.id for s in sessions]
        
        if not session_ids:
            return {"nodes": [], "edges": []}
        
        # Aggregate all public nodes
        all_nodes = db.exec(
            select(Node).where(Node.session_id.in_(session_ids))
        ).all()
        
        aggregated = {}
        
        for node in all_nodes:
            key = node.label_normalized
            if key not in aggregated:
                aggregated[key] = {
                    "label": node.label,
                    "total_weight": 0,
                    "visit_count": 0,
                    "confusion_score": 0,
                    "curiosity_score": 0,
                    "is_adjacent": node.is_adjacent,
                    "node_ids": [],
                }
            
            agg = aggregated[key]
            agg["total_weight"] += node.total_weight
            agg["visit_count"] += node.visit_count
            agg["confusion_score"] += node.confusion_score
            agg["curiosity_score"] += node.curiosity_score
            agg["node_ids"].append(node.id)
            if not node.is_adjacent:
                agg["is_adjacent"] = False
        
        # Build response
        nodes_out = []
        for label_norm, agg in aggregated.items():
            visits = db.exec(
                select(Visit).where(Visit.node_id.in_(agg["node_ids"]))
            ).all()
            opacity = compute_node_opacity(visits)
            
            if agg["is_adjacent"]:
                color = "outline"
            elif agg["confusion_score"] > agg["curiosity_score"]:
                color = "pink"
            elif agg["curiosity_score"] > agg["confusion_score"]:
                color = "green"
            else:
                color = "neutral"
            
            nodes_out.append({
                "id": label_norm,
                "label": agg["label"],
                "radius": min(50, 10 + agg["total_weight"] * 20),
                "opacity": opacity,
                "color": color,
                "visitCount": agg["visit_count"],
                "isAdjacent": agg["is_adjacent"],
                "confusionScore": agg["confusion_score"],
                "curiosityScore": agg["curiosity_score"],
            })
        
        all_edges = db.exec(
            select(Edge).where(Edge.session_id.in_(session_ids))
        ).all()
        
        # Build node ID to label mapping for edge translation
        node_id_to_label = {n.id: n.label_normalized for n in all_nodes}
        
        # Translate edge IDs to labels (matching the aggregated node IDs)
        seen_edges = set()
        edges_out = []
        for e in all_edges:
            source_label = node_id_to_label.get(e.source_node_id)
            target_label = node_id_to_label.get(e.target_node_id)
            if source_label and target_label:
                edge_key = (source_label, target_label)
                if edge_key not in seen_edges:
                    seen_edges.add(edge_key)
                    edges_out.append({
                        "source": source_label,
                        "target": target_label,
                        "relation": e.relation,
                        "weight": e.weight,
                    })
        
        return {"nodes": nodes_out, "edges": edges_out}


# Legacy endpoint for backwards compatibility with existing frontend
@router.get("/topology")
async def get_topology_legacy():
    """
    Legacy endpoint - returns commons topology.
    
    Existing frontend hits this. Once frontend is updated to use
    the session-specific endpoint, this can be deprecated.
    """
    return await get_commons_topology()
