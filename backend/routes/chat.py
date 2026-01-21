"""
Chat endpoint - stateless Claude proxy.

No database writes here. Returns response + topology JSON 
for frontend to accumulate in localStorage.
"""

import os
import re
import json
from fastapi import APIRouter, HTTPException
from anthropic import Anthropic

from models import ChatRequest, ChatResponse, Message
from prompts import SYSTEM_PROMPT, format_annotations_for_prompt

router = APIRouter()

# Claude client
client = Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))


def parse_topology_from_response(response_text: str) -> tuple[str, dict | None]:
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


@router.post("/chat", response_model=ChatResponse)
async def chat(request: ChatRequest):
    """
    Main chat endpoint. Stateless - no database writes.
    
    Frontend accumulates history and topology in localStorage,
    then POSTs to /sessions when user wants to save.
    """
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
        clean_response, topology = parse_topology_from_response(raw_response)
        
        return ChatResponse(response=clean_response, topology=topology)
    
    except Exception as e:
        import traceback
        traceback.print_exc()  # This will print to terminal
        raise HTTPException(status_code=500, detail=str(e))
