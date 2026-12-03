"""PR Contents CRUD, Markdown sanitization, templates, and version history."""

from __future__ import annotations

import json
from typing import List, Optional

import bleach
import mistune
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.db import db_session

router = APIRouter()

ALLOWED_STATUSES = {"Draft", "Approved", "Published", "Archived"}
ALLOWED_CATEGORIES = {"press_release", "media_advisory", "crisis_statement", "social_copy", "briefing"}

BLEACH_TAGS = [
    "p", "br", "h1", "h2", "h3", "h4", "strong", "em", "b", "i",
    "ul", "ol", "li", "blockquote", "code", "pre", "a", "hr",
]
BLEACH_ATTRS = {"a": ["href", "title", "rel"]}

_md = mistune.create_markdown(escape=True)

PR_TEMPLATES = [
    {
        "id": "press_release",
        "name": "Official Press Release",
        "category": "press_release",
        "title": "FOR IMMEDIATE RELEASE: [Headline]",
        "body_markdown": (
            "**FOR IMMEDIATE RELEASE**  \n"
            "**Date:** [YYYY-MM-DD]  \n"
            "**Location:** [City, Country]\n\n"
            "# [Primary Headline]\n"
            "### [Supporting Sub-Headline]\n\n"
            "**[CITY]** — [Lead paragraph answering Who, What, When, Where, Why.]\n\n"
            "> \"[Executive quote delivering key narrative message.]\" — **[Spokesperson Name, Title]**\n\n"
            "### Key Highlights\n"
            "- [Fact or milestone #1]\n"
            "- [Fact or milestone #2]\n\n"
            "### Media Contact\n"
            "[PR Officer Name] | [Email / Signal]"
        ),
    },
    {
        "id": "media_advisory",
        "name": "Media Advisory",
        "category": "media_advisory",
        "title": "MEDIA ADVISORY: [Event Name]",
        "body_markdown": (
            "**MEDIA ADVISORY**\n\n"
            "## [Event / Briefing Title]\n\n"
            "- **WHAT:** [Briefing / Press Walk / Announcement]\n"
            "- **WHEN:** [Date, Time, Timezone]\n"
            "- **WHERE:** [Venue / Livestream Link]\n"
            "- **WHO:** [Speakers & VIPs]\n"
            "- **RSVP / CREDENTIALS:** [Instructions]"
        ),
    },
    {
        "id": "crisis_statement",
        "name": "Holding / Crisis Statement",
        "category": "crisis_statement",
        "title": "HOLDING STATEMENT: [Incident Topic]",
        "body_markdown": (
            "**HOLDING STATEMENT — INTERNAL CLEARANCE REQUIRED**\n\n"
            "We are aware of [concise factual summary] occurring at [time/location]. "
            "Our immediate priority is [safety / transparency / resolution].\n\n"
            "### Verified Facts\n"
            "- [Confirmed detail 1]\n"
            "- [Confirmed detail 2]\n\n"
            "We are actively coordinating with [relevant teams] and will provide verified updates at [next cadence]."
        ),
    },
    {
        "id": "social_copy",
        "name": "Meta Social Campaign Copy",
        "category": "social_copy",
        "title": "Social Post: [Campaign Angle]",
        "body_markdown": (
            "[Hook line under 110 characters]\n\n"
            "[2-3 concise sentences of context + impact.]\n\n"
            "[Clear Call to Action]\n\n"
            "#PublicRelations #PressUpdate"
        ),
    },
]


def render_safe_html(markdown_text: str) -> str:
    """Convert Markdown to XSS-sanitized HTML."""
    raw_html = _md(markdown_text or "")
    return bleach.clean(raw_html, tags=BLEACH_TAGS, attributes=BLEACH_ATTRS, strip=True)


class ContentCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    category: str = Field(default="press_release")
    status: str = Field(default="Draft")
    tags: List[str] = Field(default_factory=list)
    body_markdown: str = Field(default="")


class ContentUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    category: Optional[str] = None
    status: Optional[str] = None
    tags: Optional[List[str]] = None
    body_markdown: Optional[str] = None


def _serialize_content(row) -> dict:
    item = dict(row)
    item["tags"] = json.loads(item.pop("tags_json", "[]"))
    return item


@router.get("/api/vault/contents/templates")
def list_templates() -> JSONResponse:
    """Return built-in PR document templates."""
    return JSONResponse({"templates": PR_TEMPLATES})


@router.get("/api/vault/contents")
def list_contents(
    request: Request,
    status: Optional[str] = Query(default=None),
    category: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
) -> JSONResponse:
    """List PR text assets with optional filtering."""
    settings = request.app.state.settings
    clauses = ["1=1"]
    params: list = []
    if status:
        clauses.append("status = ?")
        params.append(status)
    if category:
        clauses.append("category = ?")
        params.append(category)
    if q:
        clauses.append("(title LIKE ? OR body_markdown LIKE ? OR tags_json LIKE ?)")
        like = f"%{q.strip()}%"
        params.extend([like, like, like])

    sql = f"SELECT * FROM contents WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC, id DESC"
    with db_session(settings) as conn:
        rows = conn.execute(sql, params).fetchall()
    return JSONResponse({"items": [_serialize_content(r) for r in rows]})


@router.post("/api/vault/contents")
def create_content(request: Request, payload: ContentCreate) -> JSONResponse:
    """Create a PR content item and record version 1."""
    status = payload.status if payload.status in ALLOWED_STATUSES else "Draft"
    category = payload.category if payload.category in ALLOWED_CATEGORIES else "press_release"
    safe_html = render_safe_html(payload.body_markdown)
    tags = [t.strip() for t in payload.tags if t.strip()][:20]

    settings = request.app.state.settings
    with db_session(settings) as conn:
        cur = conn.execute(
            """
            INSERT INTO contents (title, category, status, tags_json, body_markdown, body_html, version)
            VALUES (?, ?, ?, ?, ?, ?, 1)
            """,
            (payload.title.strip(), category, status, json.dumps(tags), payload.body_markdown, safe_html),
        )
        content_id = cur.lastrowid
        conn.execute(
            """
            INSERT INTO content_versions (content_id, version, title, status, body_markdown)
            VALUES (?, 1, ?, ?, ?)
            """,
            (content_id, payload.title.strip(), status, payload.body_markdown),
        )
        row = conn.execute("SELECT * FROM contents WHERE id = ?", (content_id,)).fetchone()
    return JSONResponse({"item": _serialize_content(row)}, status_code=201)


@router.put("/api/vault/contents/{content_id}")
def update_content(request: Request, content_id: int, payload: ContentUpdate) -> JSONResponse:
    """Update PR content and store a new version snapshot."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        existing = conn.execute("SELECT * FROM contents WHERE id = ?", (content_id,)).fetchone()
        if existing is None:
            raise HTTPException(status_code=404, detail="Content not found")

        title = payload.title.strip() if payload.title is not None else existing["title"]
        category = (
            payload.category
            if payload.category in ALLOWED_CATEGORIES
            else existing["category"]
        )
        status = payload.status if payload.status in ALLOWED_STATUSES else existing["status"]
        tags = (
            json.dumps([t.strip() for t in payload.tags if t.strip()][:20])
            if payload.tags is not None
            else existing["tags_json"]
        )
        body_md = payload.body_markdown if payload.body_markdown is not None else existing["body_markdown"]
        body_html = render_safe_html(body_md)
        new_ver = int(existing["version"]) + 1

        conn.execute(
            """
            UPDATE contents
            SET title = ?, category = ?, status = ?, tags_json = ?,
                body_markdown = ?, body_html = ?, version = ?, updated_at = datetime('now')
            WHERE id = ?
            """,
            (title, category, status, tags, body_md, body_html, new_ver, content_id),
        )
        conn.execute(
            """
            INSERT INTO content_versions (content_id, version, title, status, body_markdown)
            VALUES (?, ?, ?, ?, ?)
            """,
            (content_id, new_ver, title, status, body_md),
        )
        row = conn.execute("SELECT * FROM contents WHERE id = ?", (content_id,)).fetchone()
    return JSONResponse({"item": _serialize_content(row)})


@router.get("/api/vault/contents/{content_id}/versions")
def get_content_versions(request: Request, content_id: int) -> JSONResponse:
    """List saved revision snapshots for a PR item."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        rows = conn.execute(
            "SELECT * FROM content_versions WHERE content_id = ? ORDER BY version DESC",
            (content_id,),
        ).fetchall()
    return JSONResponse({"versions": [dict(r) for r in rows]})


@router.post("/api/vault/contents/{content_id}/restore/{version_id}")
def restore_content_version(request: Request, content_id: int, version_id: int) -> JSONResponse:
    """Restore an earlier content snapshot as the latest version."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        existing = conn.execute("SELECT * FROM contents WHERE id = ?", (content_id,)).fetchone()
        snap = conn.execute(
            "SELECT * FROM content_versions WHERE id = ? AND content_id = ?",
            (version_id, content_id),
        ).fetchone()
        if existing is None or snap is None:
            raise HTTPException(status_code=404, detail="Snapshot not found")
        new_ver = int(existing["version"]) + 1
        safe_html = render_safe_html(snap["body_markdown"])
        conn.execute(
            """
            UPDATE contents
            SET title = ?, status = ?, body_markdown = ?, body_html = ?, version = ?, updated_at = datetime('now')
            WHERE id = ?
            """,
            (snap["title"], snap["status"], snap["body_markdown"], safe_html, new_ver, content_id),
        )
        conn.execute(
            """
            INSERT INTO content_versions (content_id, version, title, status, body_markdown)
            VALUES (?, ?, ?, ?, ?)
            """,
            (content_id, new_ver, snap["title"], snap["status"], snap["body_markdown"]),
        )
        row = conn.execute("SELECT * FROM contents WHERE id = ?", (content_id,)).fetchone()
    return JSONResponse({"item": _serialize_content(row)})


@router.delete("/api/vault/contents/{content_id}")
def delete_content(request: Request, content_id: int) -> JSONResponse:
    """Delete a PR content item."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        cur = conn.execute("DELETE FROM contents WHERE id = ?", (content_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Content not found")
    return JSONResponse({"status": "deleted"})
