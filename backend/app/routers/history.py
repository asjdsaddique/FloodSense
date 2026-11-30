"""Saved prediction history of the signed-in user."""
from __future__ import annotations


from fastapi import APIRouter, Depends, HTTPException

from app.core.auth import get_actor
from app.services.history_store import HISTORY_LOCK, read_history, write_history

router = APIRouter()


@router.get("/api/history")
def history(actor=Depends(get_actor)):
    if not actor:
        return []
    return [h for h in reversed(read_history()) if h.get("user_id") == actor["id"]]


@router.delete("/api/history")
def clear_history(actor=Depends(get_actor)):
    if not actor:
        raise HTTPException(401, "Please sign in.")
    with HISTORY_LOCK:
        write_history([h for h in read_history() if h.get("user_id") != actor["id"]])
    return {"cleared": True}


@router.delete("/api/history/{item_id}")
def delete_history_item(item_id: str, actor=Depends(get_actor)):
    if not actor:
        raise HTTPException(401, "Please sign in.")
    with HISTORY_LOCK:
        items = [i for i in read_history() if not (i["id"] == item_id and i.get("user_id") == actor["id"])]
        write_history(items)
    return {"deleted": item_id}
