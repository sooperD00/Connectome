"""
Connectome data models.

These classes serve triple duty:
  1. Database tables (SQLModel + SQLAlchemy underneath)
  2. Request validation (Pydantic)
  3. Response serialization (Pydantic)

Schema hierarchy:
  User (optional) → Profile → Session → Nodes/Edges/Visits
  
Access model:
  - Sessions and Profiles have access_keys ("purple-dragon-sky")
  - Unclaimed = nullable user_id/profile_id + TTL
  - Claimed = FK set, TTL cleared
  
Visibility model:
  - commons: Public topology, visible to all (social inhibition layer)
  - unlisted: Accessible via key, not in public topology
  - private: Owner only, requires auth
"""

from datetime import datetime
from enum import Enum
from typing import Optional
from sqlmodel import SQLModel, Field, Relationship
from sqlalchemy import UniqueConstraint


# --- Enums ---

class Visibility(str, Enum):
    commons = "commons"
    unlisted = "unlisted"
    private = "private"


# --- Core hierarchy ---

class User(SQLModel, table=True):
    """
    Optional identity layer. Many users will never have one.
    Exists for people who want email recovery, cross-device sync,
    or to claim multiple profiles under one login.
    """
    id: Optional[int] = Field(default=None, primary_key=True)
    email: Optional[str] = Field(default=None, unique=True, index=True)
    password_hash: Optional[str] = None
    display_name: Optional[str] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    
    profiles: list["Profile"] = Relationship(back_populates="user")


class Profile(SQLModel, table=True):
    """
    A collection of sessions. The "portfolio" level.
    
    Can exist unclaimed (access_key only, expires_at set)
    or claimed by a user (user_id set, expires_at cleared).
    
    Examples: "dnd_stuff", "work", "private_learning"
    """
    id: Optional[int] = Field(default=None, primary_key=True)
    access_key: str = Field(unique=True, index=True)  # "silver-fox-winter"
    user_id: Optional[int] = Field(default=None, foreign_key="user.id")
    name: Optional[str] = None
    visibility: Visibility = Field(default=Visibility.commons)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    expires_at: Optional[datetime] = None  # Null if claimed by user
    
    user: Optional[User] = Relationship(back_populates="profiles")
    sessions: list["Session"] = Relationship(back_populates="profile")
    pinned_topics: list["PinnedTopic"] = Relationship(back_populates="profile")


class Session(SQLModel, table=True):
    """
    A single conversation thread. The unit of exploration.
    
    Can float free (profile_id null, expires_at set)
    or be grouped into a profile (profile_id set, expires_at cleared).
    
    Stored in localStorage until user explicitly saves.
    """
    id: Optional[int] = Field(default=None, primary_key=True)
    access_key: str = Field(unique=True, index=True)  # "purple-dragon-sky"
    profile_id: Optional[int] = Field(default=None, foreign_key="profile.id")
    seed_topic: Optional[str] = None  # What started this session
    history_json: Optional[str] = None  # JSON-serialized conversation history
    visibility: Visibility = Field(default=Visibility.commons)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
    expires_at: Optional[datetime] = None  # Null if grouped into profile
    
    profile: Optional[Profile] = Relationship(back_populates="sessions")
    nodes: list["Node"] = Relationship(back_populates="session", cascade_delete=True)
    edges: list["Edge"] = Relationship(back_populates="session", cascade_delete=True)


# --- Topology data ---

class Node(SQLModel, table=True):
    """
    A topic in the knowledge graph.
    
    Scoped to a session. Aggregated views (profile, commons) 
    query across sessions.
    """
    id: Optional[int] = Field(default=None, primary_key=True)
    session_id: int = Field(foreign_key="session.id", index=True)
    label: str  # Display label, preserves original case
    label_normalized: str = Field(index=True)  # Lowercase for matching
    total_weight: float = Field(default=0.0)
    visit_count: int = Field(default=0)
    confusion_score: float = Field(default=0.0)
    curiosity_score: float = Field(default=0.0)
    is_adjacent: bool = Field(default=False)  # Suggested but not yet visited
    created_at: datetime = Field(default_factory=datetime.utcnow)
    last_seen: datetime = Field(default_factory=datetime.utcnow)
    
    session: Session = Relationship(back_populates="nodes")
    visits: list["Visit"] = Relationship(back_populates="node", cascade_delete=True)


class Edge(SQLModel, table=True):
    """
    A connection between two topics within a session.
    """
    __table_args__ = (
        UniqueConstraint("session_id", "source_node_id", "target_node_id"),
    )
    
    id: Optional[int] = Field(default=None, primary_key=True)
    session_id: int = Field(foreign_key="session.id", index=True)
    source_node_id: int = Field(foreign_key="node.id")
    target_node_id: int = Field(foreign_key="node.id")
    relation: Optional[str] = None  # Brief description of connection
    weight: float = Field(default=1.0)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    
    session: Session = Relationship(back_populates="edges")


class Visit(SQLModel, table=True):
    """
    Individual visit record for EWA decay calculation.
    
    Each time a node is discussed, we log it here with a weight.
    The aggregation query uses these timestamps to compute opacity.
    """
    id: Optional[int] = Field(default=None, primary_key=True)
    node_id: int = Field(foreign_key="node.id", index=True)
    weight: float = Field(default=1.0)
    visited_at: datetime = Field(default_factory=datetime.utcnow)
    
    node: Node = Relationship(back_populates="visits")


# --- User features ---

class PinnedTopic(SQLModel, table=True):
    """
    Crawford's feature: topics pinned to full opacity in profile view.
    Immune to EWA decay. "I'm not done with this, keep it visible."
    
    Matches by normalized label, not node ID, because the same topic
    might appear across multiple sessions.
    """
    __table_args__ = (
        UniqueConstraint("profile_id", "label_normalized"),
    )
    
    id: Optional[int] = Field(default=None, primary_key=True)
    profile_id: int = Field(foreign_key="profile.id", index=True)
    label_normalized: str  # Matches Node.label_normalized
    pinned_at: datetime = Field(default_factory=datetime.utcnow)
    
    profile: Profile = Relationship(back_populates="pinned_topics")


# --- API models (no table=True, just Pydantic) ---

class Annotation(SQLModel):
    """User annotation on Claude's response. Not persisted directly."""
    phrase: str
    color: str  # "pink" (confused) or "green" (curious)
    level: int  # 1-5 intensity


class Message(SQLModel):
    """A single message in conversation history."""
    role: str  # "user" or "assistant"
    content: str


class ChatRequest(SQLModel):
    """Request body for /chat endpoint. Stateless, no DB write."""
    message: str
    annotations: list[Annotation] = []
    history: list[Message] = []


class ChatResponse(SQLModel):
    """Response from /chat endpoint. Topology for frontend to accumulate."""
    response: str
    topology: Optional[dict] = None


class SessionCreate(SQLModel):
    """Request body for POST /sessions. Frontend sends accumulated session."""
    seed_topic: Optional[str] = None
    visibility: Visibility = Visibility.commons
    history: list[Message] = []
    topology: dict  # nodes, edges as accumulated by frontend


class SessionResponse(SQLModel):
    """Response from POST /sessions."""
    id: int
    access_key: str
    seed_topic: Optional[str]
    visibility: Visibility
    created_at: datetime
