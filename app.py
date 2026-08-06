import io
import json
import base64
import os
import re
import sqlite3
import zipfile
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, Response, jsonify, render_template, request, send_file

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:
    psycopg = None
    dict_row = None

ROOT = Path(__file__).parent
DATA_DIR = ROOT / "data"
DB_PATH = Path(os.environ.get("CORE_DB_PATH", DATA_DIR / "core.db"))
DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL") or os.environ.get("NEON_DATABASE_URL")
USING_POSTGRES = bool(DATABASE_URL)
VERCEL_SETUP_REQUIRED = bool(os.environ.get("VERCEL") and not DATABASE_URL)

app = Flask(__name__)
app.config["JSON_SORT_KEYS"] = False
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024


class PostgresConnection:
    """Small compatibility layer so local SQLite and hosted Postgres share the API."""
    def __init__(self, conn): self.conn = conn
    def execute(self, query, params=()):
        query = query.replace("?", "%s").replace(" COLLATE NOCASE", "")
        if query.lstrip().upper().startswith("INSERT OR IGNORE"):
            query = query.replace("INSERT OR IGNORE", "INSERT", 1) + " ON CONFLICT DO NOTHING"
        return self.conn.execute(query, params)
    def commit(self): self.conn.commit()
    def close(self): self.conn.close()


def now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def db():
    if USING_POSTGRES:
        if psycopg is None: raise RuntimeError("Postgres is configured but psycopg is not installed.")
        return PostgresConnection(psycopg.connect(DATABASE_URL, row_factory=dict_row))
    DATA_DIR.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    conn = db()
    if USING_POSTGRES:
        statements = [
            "CREATE TABLE IF NOT EXISTS projects (id BIGSERIAL PRIMARY KEY, name TEXT NOT NULL UNIQUE, description TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'activo', created_at TEXT NOT NULL, updated_at TEXT NOT NULL)",
            "CREATE TABLE IF NOT EXISTS notes (id BIGSERIAL PRIMARY KEY, title TEXT NOT NULL DEFAULT '', content TEXT NOT NULL, note_type TEXT NOT NULL DEFAULT 'Idea', status TEXT NOT NULL DEFAULT 'Inbox', project_id BIGINT REFERENCES projects(id) ON DELETE SET NULL, source TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL)",
            "CREATE TABLE IF NOT EXISTS tags (id BIGSERIAL PRIMARY KEY, name TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL)",
            "CREATE TABLE IF NOT EXISTS note_tags (note_id BIGINT NOT NULL REFERENCES notes(id) ON DELETE CASCADE, tag_id BIGINT NOT NULL REFERENCES tags(id) ON DELETE CASCADE, PRIMARY KEY(note_id, tag_id))",
            "CREATE TABLE IF NOT EXISTS note_links (id BIGSERIAL PRIMARY KEY, source_note_id BIGINT NOT NULL REFERENCES notes(id) ON DELETE CASCADE, target_note_id BIGINT NOT NULL REFERENCES notes(id) ON DELETE CASCADE, relationship TEXT DEFAULT 'Relacionada', created_at TEXT NOT NULL, UNIQUE(source_note_id, target_note_id, relationship), CHECK(source_note_id != target_note_id))",
            "CREATE TABLE IF NOT EXISTS note_images (id BIGSERIAL PRIMARY KEY, note_id BIGINT NOT NULL REFERENCES notes(id) ON DELETE CASCADE, filename TEXT NOT NULL, mime_type TEXT NOT NULL, data BYTEA NOT NULL, created_at TEXT NOT NULL)",
            "CREATE TABLE IF NOT EXISTS image_transcriptions (id BIGSERIAL PRIMARY KEY, image_id BIGINT NOT NULL UNIQUE REFERENCES note_images(id) ON DELETE CASCADE, text TEXT NOT NULL, model TEXT NOT NULL, created_at TEXT NOT NULL)",
            "CREATE INDEX IF NOT EXISTS idx_notes_title ON notes(title)", "CREATE INDEX IF NOT EXISTS idx_notes_type ON notes(note_type)", "CREATE INDEX IF NOT EXISTS idx_notes_status ON notes(status)", "CREATE INDEX IF NOT EXISTS idx_notes_project ON notes(project_id)", "CREATE INDEX IF NOT EXISTS idx_notes_created ON notes(created_at)", "CREATE INDEX IF NOT EXISTS idx_notes_updated ON notes(updated_at)"
        ]
        for statement in statements: conn.execute(statement)
    else:
        conn.executescript("""
    CREATE TABLE IF NOT EXISTS projects (
      id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, description TEXT DEFAULT '',
      status TEXT NOT NULL DEFAULT 'activo', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS notes (
      id INTEGER PRIMARY KEY, title TEXT NOT NULL DEFAULT '', content TEXT NOT NULL,
      note_type TEXT NOT NULL DEFAULT 'Idea', status TEXT NOT NULL DEFAULT 'Inbox',
      project_id INTEGER, source TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
      FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE SET NULL
    );
    CREATE TABLE IF NOT EXISTS tags (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS note_tags (
      note_id INTEGER NOT NULL, tag_id INTEGER NOT NULL, PRIMARY KEY(note_id, tag_id),
      FOREIGN KEY(note_id) REFERENCES notes(id) ON DELETE CASCADE, FOREIGN KEY(tag_id) REFERENCES tags(id) ON DELETE CASCADE
    );
    CREATE TABLE IF NOT EXISTS note_links (
      id INTEGER PRIMARY KEY, source_note_id INTEGER NOT NULL, target_note_id INTEGER NOT NULL,
      relationship TEXT DEFAULT 'Relacionada', created_at TEXT NOT NULL,
      UNIQUE(source_note_id, target_note_id, relationship),
      CHECK(source_note_id != target_note_id),
      FOREIGN KEY(source_note_id) REFERENCES notes(id) ON DELETE CASCADE,
      FOREIGN KEY(target_note_id) REFERENCES notes(id) ON DELETE CASCADE
    );
    CREATE TABLE IF NOT EXISTS note_images (
      id INTEGER PRIMARY KEY, note_id INTEGER NOT NULL, filename TEXT NOT NULL,
      mime_type TEXT NOT NULL, data BLOB NOT NULL, created_at TEXT NOT NULL,
      FOREIGN KEY(note_id) REFERENCES notes(id) ON DELETE CASCADE
    );
    CREATE TABLE IF NOT EXISTS image_transcriptions (
      id INTEGER PRIMARY KEY, image_id INTEGER NOT NULL UNIQUE, text TEXT NOT NULL,
      model TEXT NOT NULL, created_at TEXT NOT NULL,
      FOREIGN KEY(image_id) REFERENCES note_images(id) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS idx_notes_title ON notes(title);
    CREATE INDEX IF NOT EXISTS idx_notes_type ON notes(note_type);
    CREATE INDEX IF NOT EXISTS idx_notes_status ON notes(status);
    CREATE INDEX IF NOT EXISTS idx_notes_project ON notes(project_id);
    CREATE INDEX IF NOT EXISTS idx_notes_created ON notes(created_at);
    CREATE INDEX IF NOT EXISTS idx_notes_updated ON notes(updated_at);
        """)
    stamp = now()
    for name in ("CORE", "Marca personal", "La Vieja", "Facultad"):
        conn.execute("INSERT OR IGNORE INTO projects(name, created_at, updated_at) VALUES (?, ?, ?)", (name, stamp, stamp))
    conn.commit(); conn.close()


def count_value(row):
    return next(iter(row.values())) if isinstance(row, dict) else row[0]


def inserted_id(conn, cursor, table):
    if not USING_POSTGRES: return cursor.lastrowid
    return count_value(conn.execute("SELECT currval(pg_get_serial_sequence(?, 'id'))", (table,)).fetchone())


INTEGRITY_ERRORS = (sqlite3.IntegrityError,) + ((psycopg.IntegrityError,) if psycopg else ())


def row_note(conn, note, include_images=False):
    item = dict(note)
    item["project"] = item.pop("project_name", None)
    item["tags"] = [r["name"] for r in conn.execute("SELECT t.name FROM tags t JOIN note_tags nt ON nt.tag_id=t.id WHERE nt.note_id=? ORDER BY t.name", (note["id"],))]
    if include_images:
        item["images"] = [dict(r) for r in conn.execute("SELECT i.id,i.filename,i.mime_type,i.created_at,t.text AS transcription FROM note_images i LEFT JOIN image_transcriptions t ON t.image_id=i.id WHERE i.note_id=? ORDER BY i.created_at", (note["id"],))]
    return item


NOTE_SQL = "SELECT n.*, p.name AS project_name FROM notes n LEFT JOIN projects p ON p.id=n.project_id"


def get_note(conn, note_id):
    note = conn.execute(NOTE_SQL + " WHERE n.id=?", (note_id,)).fetchone()
    return row_note(conn, note, include_images=True) if note else None


def payload():
    return request.get_json(silent=True) or {}


def set_tags(conn, note_id, names):
    conn.execute("DELETE FROM note_tags WHERE note_id=?", (note_id,))
    for raw in names or []:
        name = str(raw).strip()
        if not name: continue
        conn.execute("INSERT OR IGNORE INTO tags(name, created_at) VALUES (?, ?)", (name, now()))
        tag = conn.execute("SELECT id FROM tags WHERE name=? COLLATE NOCASE", (name,)).fetchone()
        conn.execute("INSERT OR IGNORE INTO note_tags(note_id, tag_id) VALUES (?, ?)", (note_id, tag["id"]))


def validate_note(data, updating=False):
    if not updating and not str(data.get("content", "")).strip(): return "El contenido es obligatorio."
    if "content" in data and not str(data["content"]).strip(): return "El contenido no puede estar vacío."
    if "project_id" in data and data["project_id"] not in (None, ""):
        try: int(data["project_id"])
        except (TypeError, ValueError): return "Proyecto inválido."


@app.get("/")
def index(): return render_template("vercel_setup.html") if VERCEL_SETUP_REQUIRED else render_template("index.html")


@app.after_request
def disable_cache_for_app_data(response):
    if request.path == "/" or request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store, max-age=0"
    return response

@app.get("/api/health")
def health():
    if VERCEL_SETUP_REQUIRED: return jsonify(status="setup_required", error="Configurá DATABASE_URL o POSTGRES_URL en Vercel."), 503
    return jsonify(status="ok", database="postgres" if USING_POSTGRES else str(DB_PATH.name))

@app.get("/api/notes")
def list_notes():
    conn = db(); args=[]; clauses=[]
    q=request.args.get("q", "").strip()
    if q: clauses.append("(n.title LIKE ? OR n.content LIKE ?)"); args += [f"%{q}%", f"%{q}%"]
    for param, column in (("type", "n.note_type"), ("status", "n.status"), ("project_id", "n.project_id")):
        value=request.args.get(param)
        if value: clauses.append(f"{column}=?"); args.append(value)
    tag=request.args.get("tag")
    if tag: clauses.append("EXISTS(SELECT 1 FROM note_tags nt JOIN tags t ON t.id=nt.tag_id WHERE nt.note_id=n.id AND t.name=? COLLATE NOCASE)"); args.append(tag)
    order={"created":"n.created_at DESC", "updated":"n.updated_at DESC", "title":"n.title COLLATE NOCASE ASC"}.get(request.args.get("sort"), "n.updated_at DESC")
    limit=min(max(int(request.args.get("limit", 100)),1),250); offset=max(int(request.args.get("offset",0)),0)
    where=(" WHERE "+" AND ".join(clauses)) if clauses else ""
    rows=conn.execute(NOTE_SQL+where+f" ORDER BY {order} LIMIT ? OFFSET ?", args+[limit, offset]).fetchall()
    total=count_value(conn.execute("SELECT COUNT(*) FROM notes n"+where, args).fetchone())
    result={"notes":[row_note(conn,r) for r in rows], "total":total}; conn.close(); return jsonify(result)


@app.post("/api/notes")
def create_note():
    data=payload(); error=validate_note(data)
    if error: return jsonify(error=error),400
    conn=db(); stamp=now(); project_id=data.get("project_id") or None
    cur=conn.execute("INSERT INTO notes(title,content,note_type,status,project_id,source,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)", (str(data.get("title","")).strip(),data["content"].strip(),data.get("note_type") or "Idea",data.get("status") or "Inbox",project_id,str(data.get("source","")).strip(),stamp,stamp))
    note_id=inserted_id(conn,cur,"notes"); set_tags(conn,note_id,data.get("tags",[])); conn.commit(); result=get_note(conn,note_id); conn.close(); return jsonify(result),201


@app.route("/api/notes/<int:note_id>", methods=["GET","PUT","DELETE"])
def note_detail(note_id):
    conn=db()
    if request.method=="GET":
        item=get_note(conn,note_id); conn.close(); return (jsonify(item),200) if item else (jsonify(error="Nota no encontrada."),404)
    if request.method=="DELETE":
        if not conn.execute("SELECT 1 FROM notes WHERE id=?",(note_id,)).fetchone(): conn.close(); return jsonify(error="Nota no encontrada."),404
        conn.execute("DELETE FROM notes WHERE id=?",(note_id,)); conn.commit(); conn.close(); return "",204
    data=payload(); error=validate_note(data,True)
    if error: conn.close(); return jsonify(error=error),400
    exists=conn.execute("SELECT 1 FROM notes WHERE id=?",(note_id,)).fetchone()
    if not exists: conn.close(); return jsonify(error="Nota no encontrada."),404
    cols=[]; vals=[]
    for key in ("title","content","note_type","status","source","project_id"):
        if key in data: cols.append(f"{key}=?"); vals.append((data[key] or None) if key=="project_id" else str(data[key]).strip())
    if cols: vals += [now(),note_id]; conn.execute("UPDATE notes SET "+", ".join(cols)+", updated_at=? WHERE id=?",vals)
    if "tags" in data: set_tags(conn,note_id,data["tags"])
    conn.commit(); result=get_note(conn,note_id); conn.close(); return jsonify(result)


@app.get("/api/search")
def search(): return list_notes()


@app.route("/api/projects", methods=["GET","POST"])
def projects():
    conn=db()
    if request.method=="POST":
        data=payload(); name=str(data.get("name","")).strip()
        if not name: conn.close(); return jsonify(error="El nombre es obligatorio."),400
        try:
            stamp=now(); cur=conn.execute("INSERT INTO projects(name,description,status,created_at,updated_at) VALUES(?,?,?,?,?)",(name,str(data.get("description","")).strip(),data.get("status","activo"),stamp,stamp)); project_id=inserted_id(conn,cur,"projects"); conn.commit(); item=dict(conn.execute("SELECT * FROM projects WHERE id=?",(project_id,)).fetchone()); conn.close(); return jsonify(item),201
        except INTEGRITY_ERRORS: conn.close(); return jsonify(error="Ya existe un proyecto con ese nombre."),409
    rows=conn.execute("SELECT p.*, COUNT(n.id) AS note_count FROM projects p LEFT JOIN notes n ON n.project_id=p.id GROUP BY p.id ORDER BY p.status, p.name COLLATE NOCASE").fetchall()
    result=[]
    for row in rows:
        item=dict(row)
        item["recent_notes"]=[row_note(conn,n) for n in conn.execute(NOTE_SQL+" WHERE n.project_id=? ORDER BY n.updated_at DESC LIMIT 3",(item["id"],))]
        result.append(item)
    conn.close(); return jsonify(result)


@app.route("/api/projects/<int:project_id>", methods=["PUT","DELETE"])
def project_detail(project_id):
    conn=db()
    if request.method=="DELETE": conn.execute("UPDATE projects SET status='archivado',updated_at=? WHERE id=?",(now(),project_id)); conn.commit(); conn.close(); return "",204
    data=payload(); fields=[]; vals=[]
    for key in ("name","description","status"):
        if key in data: fields.append(f"{key}=?"); vals.append(str(data[key]).strip())
    if not fields: conn.close(); return jsonify(error="Sin cambios."),400
    try: vals += [now(),project_id]; conn.execute("UPDATE projects SET "+", ".join(fields)+", updated_at=? WHERE id=?",vals); conn.commit(); item=dict(conn.execute("SELECT * FROM projects WHERE id=?",(project_id,)).fetchone()); conn.close(); return jsonify(item)
    except INTEGRITY_ERRORS: conn.close(); return jsonify(error="Ya existe un proyecto con ese nombre."),409


@app.route("/api/tags",methods=["GET","POST"])
def tags():
    conn=db()
    if request.method=="POST":
        name=str(payload().get("name","")).strip()
        if not name: conn.close(); return jsonify(error="El nombre es obligatorio."),400
        try: cur=conn.execute("INSERT INTO tags(name,created_at) VALUES(?,?)",(name,now())); tag_id=inserted_id(conn,cur,"tags"); conn.commit(); item=dict(conn.execute("SELECT * FROM tags WHERE id=?",(tag_id,)).fetchone()); conn.close(); return jsonify(item),201
        except INTEGRITY_ERRORS: conn.close(); return jsonify(error="Ese tag ya existe."),409
    rows=conn.execute("SELECT t.*,COUNT(nt.note_id) AS note_count FROM tags t LEFT JOIN note_tags nt ON nt.tag_id=t.id GROUP BY t.id ORDER BY t.name COLLATE NOCASE").fetchall(); result=[dict(r) for r in rows]; conn.close(); return jsonify(result)


@app.delete("/api/tags/<int:tag_id>")
def delete_tag(tag_id):
    conn=db(); conn.execute("DELETE FROM tags WHERE id=?",(tag_id,)); conn.commit(); conn.close(); return "",204


@app.route("/api/notes/<int:note_id>/links",methods=["GET","POST"])
def note_links(note_id):
    conn=db()
    if request.method=="POST":
        data=payload()
        try: target=int(data.get("target_note_id")); assert target != note_id
        except: conn.close(); return jsonify(error="Elegí otra nota para relacionar."),400
        if not conn.execute("SELECT 1 FROM notes WHERE id=?",(target,)).fetchone(): conn.close(); return jsonify(error="La nota relacionada no existe."),404
        try: cur=conn.execute("INSERT INTO note_links(source_note_id,target_note_id,relationship,created_at) VALUES(?,?,?,?)",(note_id,target,data.get("relationship") or "Relacionada",now())); link_id=inserted_id(conn,cur,"note_links"); conn.commit(); result={"id":link_id}; conn.close(); return jsonify(result),201
        except INTEGRITY_ERRORS: conn.close(); return jsonify(error="Ese link ya existe."),409
    rows=conn.execute("SELECT l.*,n.title,n.note_type FROM note_links l JOIN notes n ON n.id=l.target_note_id WHERE l.source_note_id=? UNION ALL SELECT l.id,l.target_note_id AS source_note_id,l.source_note_id AS target_note_id,l.relationship,l.created_at,n.title,n.note_type FROM note_links l JOIN notes n ON n.id=l.source_note_id WHERE l.target_note_id=? ORDER BY created_at DESC",(note_id,note_id)).fetchall(); result=[dict(r) for r in rows]; conn.close(); return jsonify(result)


@app.delete("/api/links/<int:link_id>")
def delete_link(link_id):
    conn=db(); conn.execute("DELETE FROM note_links WHERE id=?",(link_id,)); conn.commit(); conn.close(); return "",204


@app.post("/api/notes/<int:note_id>/images")
def upload_images(note_id):
    files=[file for file in request.files.getlist("images") if file and file.filename]
    if not files: return jsonify(error="Adjuntá al menos una imagen."),400
    if len(files) > 5: return jsonify(error="Podés adjuntar hasta 5 imágenes por vez."),400
    conn=db()
    if not conn.execute("SELECT 1 FROM notes WHERE id=?",(note_id,)).fetchone(): conn.close(); return jsonify(error="Nota no encontrada."),404
    existing=count_value(conn.execute("SELECT COUNT(*) FROM note_images WHERE note_id=?",(note_id,)).fetchone())
    if existing + len(files) > 10: conn.close(); return jsonify(error="Cada nota admite hasta 10 imágenes."),400
    saved=[]
    for file in files:
        if not (file.mimetype or "").startswith("image/"): conn.close(); return jsonify(error="Sólo se permiten archivos de imagen."),400
        data=file.read()
        if not data or len(data) > 4 * 1024 * 1024: conn.close(); return jsonify(error="Cada imagen debe pesar menos de 4 MB."),400
        cur=conn.execute("INSERT INTO note_images(note_id,filename,mime_type,data,created_at) VALUES(?,?,?,?,?)",(note_id,Path(file.filename).name,file.mimetype,data,now()))
        saved.append(inserted_id(conn,cur,"note_images"))
    conn.commit(); result=get_note(conn,note_id); conn.close(); return jsonify(note=result, image_ids=saved),201


@app.get("/api/images/<int:image_id>")
def get_image(image_id):
    conn=db(); image=conn.execute("SELECT data,mime_type,filename FROM note_images WHERE id=?",(image_id,)).fetchone(); conn.close()
    if not image: return jsonify(error="Imagen no encontrada."),404
    return Response(image["data"],mimetype=image["mime_type"],headers={"Content-Disposition":f'inline; filename="{image["filename"]}"',"Cache-Control":"public, max-age=31536000, immutable"})


@app.delete("/api/images/<int:image_id>")
def delete_image(image_id):
    conn=db(); cur=conn.execute("DELETE FROM note_images WHERE id=?",(image_id,)); conn.commit(); conn.close()
    if cur.rowcount == 0: return jsonify(error="Imagen no encontrada."),404
    return "",204


@app.post("/api/images/<int:image_id>/transcribe")
def transcribe_image(image_id):
    api_key=os.environ.get("OPENAI_API_KEY")
    if not api_key: return jsonify(error="La transcripción no está configurada. Agregá OPENAI_API_KEY en Vercel."),503
    conn=db(); image=conn.execute("SELECT data,mime_type FROM note_images WHERE id=?",(image_id,)).fetchone()
    if not image: conn.close(); return jsonify(error="Imagen no encontrada."),404
    payload={"model":"gpt-5.6-luna","input":[{"role":"user","content":[{"type":"input_text","text":"Transcribí fielmente todo el texto visible de esta imagen. Conservá párrafos y saltos de línea. Devolvé solamente la transcripción, sin explicaciones. Si no hay texto legible, devolvé una cadena vacía."},{"type":"input_image","image_url":f"data:{image['mime_type']};base64,{base64.b64encode(image['data']).decode('ascii')}","detail":"original"}]}]}
    request_data=json.dumps(payload).encode("utf-8")
    try:
        request_obj=urllib.request.Request("https://api.openai.com/v1/responses",data=request_data,headers={"Authorization":f"Bearer {api_key}","Content-Type":"application/json"},method="POST")
        with urllib.request.urlopen(request_obj,timeout=28) as response: result=json.loads(response.read())
        text=result.get("output_text") or "".join(part.get("text","") for output in result.get("output",[]) for part in output.get("content",[]) if part.get("type")=="output_text")
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as error:
        conn.close(); return jsonify(error=f"No se pudo transcribir la imagen: {error}"),502
    conn.execute("INSERT INTO image_transcriptions(image_id,text,model,created_at) VALUES(?,?,?,?) ON CONFLICT(image_id) DO UPDATE SET text=excluded.text,model=excluded.model,created_at=excluded.created_at",(image_id,text.strip(),"gpt-5.6-luna",now())); conn.commit(); conn.close()
    return jsonify(image_id=image_id,text=text.strip())


@app.post("/api/notes/<int:note_id>/generate")
def generate_from_note(note_id):
    api_key=os.environ.get("OPENAI_API_KEY")
    data=payload(); format_name=data.get("format")
    if format_name not in ("Post", "Hilo", "Guion", "Resumen"): return jsonify(error="Formato de generación inválido."),400
    if not api_key: return jsonify(error="La generación no está configurada. Agregá OPENAI_API_KEY en Vercel."),503
    conn=db(); source=get_note(conn,note_id)
    if not source: conn.close(); return jsonify(error="Nota no encontrada."),404
    instructions={
        "Post":"Escribí un post claro y valioso: título, apertura, desarrollo con ideas accionables y cierre.",
        "Hilo":"Escribí un hilo: gancho inicial, publicaciones numeradas breves, desarrollo y cierre con llamada a la acción.",
        "Guion":"Escribí un guion de video breve: Hook potente, Desarrollo con una estructura fácil de decir en voz alta y Cierre/CTA. Que suene natural, no robótico.",
        "Resumen":"Resumí el contenido en una frase, ideas clave y próximas acciones concretas."
    }[format_name]
    prompt=f"{instructions}\n\nUsá sólo la información de la nota fuente. No menciones que recibiste una nota ni inventes datos. Respondé únicamente con el resultado final en español y Markdown.\n\nNOTA FUENTE:\n{source['content']}"
    request_data=json.dumps({"model":"gpt-5.6-luna","input":prompt}).encode("utf-8")
    try:
        request_obj=urllib.request.Request("https://api.openai.com/v1/responses",data=request_data,headers={"Authorization":f"Bearer {api_key}","Content-Type":"application/json"},method="POST")
        with urllib.request.urlopen(request_obj,timeout=28) as response: result=json.loads(response.read())
        content=result.get("output_text") or "".join(part.get("text","") for output in result.get("output",[]) for part in output.get("content",[]) if part.get("type")=="output_text")
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as error:
        conn.close(); return jsonify(error=f"No se pudo generar el contenido: {error}"),502
    if not content.strip(): conn.close(); return jsonify(error="La IA no devolvió contenido."),502
    stamp=now(); cur=conn.execute("INSERT INTO notes(title,content,note_type,status,project_id,source,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",(f"{format_name}: {source['title'] or 'Sin título'}",content.strip(),"Borrador" if format_name=="Resumen" else format_name,"Inbox",source["project_id"],f"Generado desde la nota: {source['title'] or source['id']}",stamp,stamp)); generated_id=inserted_id(conn,cur,"notes")
    set_tags(conn,generated_id,source["tags"]); conn.execute("INSERT OR IGNORE INTO note_links(source_note_id,target_note_id,relationship,created_at) VALUES(?,?,?,?)",(generated_id,note_id,"Amplía",stamp)); conn.commit(); generated=get_note(conn,generated_id); conn.close()
    return jsonify(generated),201


def export_data(conn):
    images=[]
    for image in conn.execute("SELECT * FROM note_images"):
        item=dict(image); item["data"]=base64.b64encode(item["data"]).decode("ascii"); images.append(item)
    return {"version":2,"exported_at":now(),"projects":[dict(r) for r in conn.execute("SELECT * FROM projects")],"notes":[row_note(conn,r) for r in conn.execute(NOTE_SQL)],"links":[dict(r) for r in conn.execute("SELECT * FROM note_links")],"images":images}


def md_note(note):
    def esc(v): return str(v).replace('"','\\"')
    tags="\n".join(f"  - {t}" for t in note["tags"]) or "  []"
    project=note.get("project") or ""
    return f'---\ntitle: "{esc(note["title"])}"\ntype: {note["note_type"]}\nstatus: {note["status"]}\nproject: "{esc(project)}"\ntags:\n{tags}\ncreated: {note["created_at"][:10]}\nupdated: {note["updated_at"][:10]}\nsource: "{esc(note.get("source") or "")}"\n---\n\n{note["content"]}\n'


@app.get("/api/export/json")
def export_json():
    conn=db(); result=export_data(conn); conn.close(); return Response(json.dumps(result,ensure_ascii=False,indent=2),mimetype="application/json",headers={"Content-Disposition":"attachment; filename=core-backup.json"})


@app.get("/api/export/markdown")
def export_markdown():
    conn=db(); notes=[row_note(conn,r) for r in conn.execute(NOTE_SQL)]; conn.close(); buf=io.BytesIO()
    with zipfile.ZipFile(buf,"w",zipfile.ZIP_DEFLATED) as z:
        for n in notes:
            folder=re.sub(r'[^\w -]','',n.get("project") or n["note_type"] or "Sin proyecto").strip() or "Sin proyecto"
            title=re.sub(r'[^\w -]','',n["title"] or f"Nota {n['id']}").strip() or f"Nota {n['id']}"
            z.writestr(f"CORE/{folder}/{title}-{n['id']}.md",md_note(n))
    buf.seek(0); return send_file(buf,mimetype="application/zip",as_attachment=True,download_name="core-markdown.zip")


@app.get("/api/export/zip")
def export_zip():
    conn=db(); data=export_data(conn); notes=data["notes"]; conn.close(); buf=io.BytesIO()
    with zipfile.ZipFile(buf,"w",zipfile.ZIP_DEFLATED) as z:
        z.writestr("core-backup.json",json.dumps(data,ensure_ascii=False,indent=2))
        for n in notes: z.writestr(f"markdown/{n['id']}.md",md_note(n))
    buf.seek(0); return send_file(buf,mimetype="application/zip",as_attachment=True,download_name="core-export.zip")


@app.get("/api/notes/<int:note_id>/export/markdown")
def export_single_markdown(note_id):
    conn=db(); note=get_note(conn,note_id); conn.close()
    if not note: return jsonify(error="Nota no encontrada."),404
    slug=re.sub(r'[^\w-]+','-',note["title"] or f"nota-{note_id}",flags=re.UNICODE).strip('-') or f"nota-{note_id}"
    return Response(md_note(note),mimetype="text/markdown",headers={"Content-Disposition":f"attachment; filename={slug}.md"})


def import_note(conn, data, project_map=None):
    content = str(data.get("content", "")).strip()
    if not content: return
    project_id = data.get("project_id")
    if project_map and project_id in project_map: project_id = project_map[project_id]
    project = data.get("project")
    if project and not project_id:
        conn.execute("INSERT OR IGNORE INTO projects(name,created_at,updated_at) VALUES(?,?,?)", (project, now(), now()))
        project_id = count_value(conn.execute("SELECT id FROM projects WHERE name=?", (project,)).fetchone())
    stamp=now()
    cur=conn.execute("INSERT INTO notes(title,content,note_type,status,project_id,source,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)", (data.get("title", ""),content,data.get("note_type") or data.get("type") or "Idea",data.get("status") or "Inbox",project_id,data.get("source", ""),data.get("created_at") or stamp,data.get("updated_at") or stamp))
    note_id=inserted_id(conn,cur,"notes")
    set_tags(conn,note_id,data.get("tags",[]))
    return note_id


def import_backup(conn, data, replace=False):
    if not isinstance(data.get("notes"), list): raise ValueError("El backup debe incluir una lista de notas.")
    if replace:
        conn.execute("DELETE FROM note_links"); conn.execute("DELETE FROM note_tags"); conn.execute("DELETE FROM notes"); conn.execute("DELETE FROM tags"); conn.execute("DELETE FROM projects")
    project_map={}
    for project in data.get("projects",[]):
        if not project.get("name"): continue
        conn.execute("INSERT OR IGNORE INTO projects(name,description,status,created_at,updated_at) VALUES(?,?,?,?,?)", (project["name"],project.get("description", ""),project.get("status", "activo"),project.get("created_at") or now(),project.get("updated_at") or now()))
        row=conn.execute("SELECT id FROM projects WHERE name=?",(project["name"],)).fetchone()
        if row and project.get("id") is not None: project_map[project["id"]]=row["id"]
    note_map={}
    for note in data["notes"]:
        new_id=import_note(conn,note,project_map)
        if note.get("id") is not None: note_map[note["id"]]=new_id
    for link in data.get("links",[]):
        source=note_map.get(link.get("source_note_id")); target=note_map.get(link.get("target_note_id"))
        if source and target and source != target:
            conn.execute("INSERT OR IGNORE INTO note_links(source_note_id,target_note_id,relationship,created_at) VALUES(?,?,?,?)",(source,target,link.get("relationship") or "Relacionada",link.get("created_at") or now()))
    for image in data.get("images",[]):
        note_id=note_map.get(image.get("note_id"))
        if not note_id or not image.get("data"): continue
        try: binary=base64.b64decode(image["data"])
        except (ValueError, TypeError): continue
        conn.execute("INSERT INTO note_images(note_id,filename,mime_type,data,created_at) VALUES(?,?,?,?,?)",(note_id,image.get("filename") or "imagen",image.get("mime_type") or "image/jpeg",binary,image.get("created_at") or now()))
    return len(note_map) if note_map else len(data["notes"])


@app.post("/api/import/json")
def import_json():
    data=payload()
    conn=db()
    try: count=import_backup(conn,data); conn.commit(); return jsonify(imported=count)
    except ValueError as error: return jsonify(error=str(error)),400
    finally: conn.close()


@app.post("/api/restore/json")
def restore_json():
    data=payload()
    if data.pop("confirm_replace", False) is not True: return jsonify(error="Confirmá explícitamente la restauración completa."),400
    conn=db()
    try: count=import_backup(conn,data,replace=True); conn.commit(); return jsonify(restored=count)
    except ValueError as error: return jsonify(error=str(error)),400
    finally: conn.close()


@app.post("/api/import/markdown")
def import_markdown():
    files=request.files.getlist("files")
    if not files: return jsonify(error="Adjuntá uno o más archivos Markdown."),400
    conn=db(); count=0
    for f in files:
        text=f.read().decode("utf-8",errors="replace"); meta={"title":Path(f.filename).stem,"tags":[]}; body=text
        match=re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$",text,re.S)
        if match:
            body=match.group(2); lines=match.group(1).splitlines(); in_tags=False
            for line in lines:
                if line.startswith("tags:"): in_tags=True; continue
                if in_tags and line.strip().startswith("-"): meta["tags"].append(line.split("-",1)[1].strip()); continue
                in_tags=False
                if ":" in line:
                    k,v=line.split(":",1); meta[k.strip()] = v.strip().strip('"')
        meta["content"]=body.strip()
        if meta["content"]: import_note(conn,meta); count+=1
    conn.commit();conn.close();return jsonify(imported=count)


if not VERCEL_SETUP_REQUIRED: init_db()
if __name__ == "__main__": app.run(host=os.environ.get("CORE_HOST","127.0.0.1"),port=int(os.environ.get("CORE_PORT","5050")),debug=os.environ.get("FLASK_DEBUG")=="1")
