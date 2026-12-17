"""Saved searches ("Smart Folders") CRUD API."""

import logging
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.auth import get_current_user, require_write_access
from app.db.deps import get_db
from app.models.saved_search import SavedSearch
from app.models.user import User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/saved-searches", tags=["saved-searches"])


class SavedSearchResponse(BaseModel):
    id: UUID
    name: str
    query: str
    icon: str | None = None
    pinned: bool
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class SavedSearchCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    query: str = Field(..., min_length=1, max_length=2000)
    icon: str | None = Field(None, max_length=50)
    pinned: bool = False


class SavedSearchUpdateRequest(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    query: str | None = Field(None, min_length=1, max_length=2000)
    icon: str | None = Field(None, max_length=50)
    pinned: bool | None = None


@router.get("", response_model=list[SavedSearchResponse])
def list_saved_searches(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """List the current user's saved searches, pinned first."""
    return (
        db.query(SavedSearch)
        .filter(SavedSearch.user_id == user.id)
        .order_by(SavedSearch.pinned.desc(), SavedSearch.name.asc())
        .all()
    )


@router.post("", response_model=SavedSearchResponse, status_code=201)
def create_saved_search(
    req: SavedSearchCreateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_write_access),
):
    """Save a search query as a reusable Smart Folder."""
    name = req.name.strip()
    query = req.query.strip()
    if not name or not query:
        raise HTTPException(status_code=400, detail="Name and query are required")

    item = SavedSearch(
        user_id=user.id,
        name=name,
        query=query,
        icon=req.icon.strip() if req.icon else None,
        pinned=req.pinned,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


@router.put("/{search_id}", response_model=SavedSearchResponse)
def update_saved_search(
    search_id: UUID,
    req: SavedSearchUpdateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_write_access),
):
    """Update a saved search's name, query, icon, or pinned status."""
    item = (
        db.query(SavedSearch)
        .filter(SavedSearch.id == search_id, SavedSearch.user_id == user.id)
        .first()
    )
    if not item:
        raise HTTPException(status_code=404, detail="Saved search not found")

    if req.name is not None:
        name = req.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="Name cannot be empty")
        item.name = name
    if req.query is not None:
        query = req.query.strip()
        if not query:
            raise HTTPException(status_code=400, detail="Query cannot be empty")
        item.query = query
    if req.icon is not None:
        item.icon = req.icon.strip() or None
    if req.pinned is not None:
        item.pinned = req.pinned

    db.commit()
    db.refresh(item)
    return item


@router.delete("/{search_id}", status_code=200)
def delete_saved_search(
    search_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(require_write_access),
):
    """Delete a saved search."""
    item = (
        db.query(SavedSearch)
        .filter(SavedSearch.id == search_id, SavedSearch.user_id == user.id)
        .first()
    )
    if not item:
        raise HTTPException(status_code=404, detail="Saved search not found")

    db.delete(item)
    db.commit()
    return {"detail": "Saved search deleted"}
