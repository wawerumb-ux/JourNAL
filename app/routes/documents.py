"""Authenticated Document Vault CRUD (PDF, DOCX, Media Kits, Briefing Dossiers)."""

from __future__ import annotations

import io
import secrets
from pathlib import Path
from typing import Optional

from docx import Document as DocxDocument
from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from pypdf import PdfReader

from app.db import db_session

router = APIRouter()

ALLOWED_DOC_EXTS = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".zip": "application/zip",
}


def _validate_and_extract_doc(raw: bytes, ext: str) -> tuple[int, str]:
    """Verify document magic bytes and extract page count & preview snippet."""
    if len(raw) > 35 * 1024 * 1024:
        raise ValueError("Document exceeds 35 MB limit")

    if ext == ".pdf":
        if not raw.startswith(b"%PDF-"):
            raise ValueError("Invalid PDF signature")
        reader = PdfReader(io.BytesIO(raw))
        pages = len(reader.pages)
        snippets = []
        for p in reader.pages[:3]:
            txt = (p.extract_text() or "").strip()
            if txt:
                snippets.append(txt)
        return pages, "\n\n".join(snippets)[:3000]

    if ext == ".docx":
        if not raw.startswith(b"PK\x03\x04"):
            raise ValueError("Invalid DOCX archive signature")
        doc = DocxDocument(io.BytesIO(raw))
        paras = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
        return max(1, len(paras) // 25 + 1), "\n".join(paras)[:3000]

    if ext == ".zip":
        if not raw.startswith(b"PK\x03\x04"):
            raise ValueError("Invalid ZIP signature")
        return 1, "ZIP Media Kit Archive"

    # .txt / .md
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Text document must be UTF-8 encoded") from exc
    return 1, text[:3000]


class DocumentMetaUpdate(BaseModel):
    title: Optional[str] = Field(default=None, max_length=200)
    category: Optional[str] = Field(default=None, max_length=60)
    annotation: Optional[str] = Field(default=None, max_length=4000)


def _serialize_doc(row) -> dict:
    d = dict(row)
    d.pop("file_path", None)
    d["download_url"] = f"/api/vault/documents/{d['id']}/download"
    return d


@router.get("/api/vault/documents")
def list_documents(
    request: Request,
    category: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
) -> JSONResponse:
    """List vault documents."""
    settings = request.app.state.settings
    clauses = ["1=1"]
    params: list = []
    if category:
        clauses.append("category = ?")
        params.append(category)
    if q:
        clauses.append("(title LIKE ? OR annotation LIKE ? OR preview_text LIKE ?)")
        like = f"%{q.strip()}%"
        params.extend([like, like, like])
    with db_session(settings) as conn:
        rows = conn.execute(
            f"SELECT * FROM documents WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC, id DESC",
            params,
        ).fetchall()
    return JSONResponse({"items": [_serialize_doc(r) for r in rows]})


@router.post("/api/vault/documents")
async def upload_document(
    request: Request,
    file: UploadFile = File(...),
    title: str = Form(default=""),
    category: str = Form(default="media_kit"),
    annotation: str = Form(default=""),
    parent_doc_id: Optional[int] = Form(default=None),
) -> JSONResponse:
    """Upload a verified document (PDF, DOCX, TXT, MD, ZIP) into private vault."""
    settings = request.app.state.settings
    orig_name = Path(file.filename or "document.pdf").name
    ext = Path(orig_name).suffix.lower()
    if ext not in ALLOWED_DOC_EXTS:
        raise HTTPException(status_code=400, detail=f"Unsupported document extension: {ext}")

    raw = await file.read()
    try:
        pages, preview = _validate_and_extract_doc(raw, ext)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    dest = settings.docs_dir / f"{secrets.token_hex(12)}{ext}"
    dest.write_bytes(raw)
    clean_title = (title or Path(orig_name).stem or "Document")[:200]

    with db_session(settings) as conn:
        version = 1
        if parent_doc_id:
            parent = conn.execute("SELECT version FROM documents WHERE id = ?", (parent_doc_id,)).fetchone()
            if parent:
                version = int(parent["version"]) + 1
        cur = conn.execute(
            """
            INSERT INTO documents (
                title, original_filename, file_path, mime_type, category,
                size_bytes, page_count, preview_text, annotation, version, parent_doc_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                clean_title,
                orig_name,
                str(dest),
                ALLOWED_DOC_EXTS[ext],
                category[:60],
                len(raw),
                pages,
                preview,
                annotation[:4000],
                version,
                parent_doc_id,
            ),
        )
        row = conn.execute("SELECT * FROM documents WHERE id = ?", (cur.lastrowid,)).fetchone()
    return JSONResponse({"item": _serialize_doc(row)}, status_code=201)


@router.patch("/api/vault/documents/{doc_id}")
def update_document(request: Request, doc_id: int, payload: DocumentMetaUpdate) -> JSONResponse:
    """Annotate or categorize a document."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Document not found")
        conn.execute(
            """
            UPDATE documents
            SET title = ?, category = ?, annotation = ?, updated_at = datetime('now')
            WHERE id = ?
            """,
            (
                payload.title if payload.title is not None else row["title"],
                payload.category if payload.category is not None else row["category"],
                payload.annotation if payload.annotation is not None else row["annotation"],
                doc_id,
            ),
        )
        updated = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
    return JSONResponse({"item": _serialize_doc(updated)})


@router.get("/api/vault/documents/{doc_id}/download")
def download_document(
    request: Request,
    doc_id: int,
    inline: int = Query(default=0),
) -> FileResponse:
    """Download or preview document inside authenticated session."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Document not found")
    path = Path(row["file_path"])
    if not path.exists():
        raise HTTPException(status_code=404, detail="File missing from vault")
    disposition = "inline" if inline else "attachment"
    return FileResponse(
        path=str(path),
        media_type=row["mime_type"],
        headers={"Content-Disposition": f'{disposition}; filename="{row["original_filename"]}"'},
    )


@router.delete("/api/vault/documents/{doc_id}")
def delete_document(request: Request, doc_id: int) -> JSONResponse:
    """Delete a vault document."""
    settings = request.app.state.settings
    with db_session(settings) as conn:
        row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Document not found")
        conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
    Path(row["file_path"]).unlink(missing_ok=True)
    return JSONResponse({"status": "deleted"})
