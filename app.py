import os
import sqlite3
import secrets
from datetime import datetime, timedelta
from functools import wraps

from flask import (
    Flask, request, session, redirect, url_for, render_template,
    flash, g, jsonify, Response, abort
)
from werkzeug.security import generate_password_hash, check_password_hash
from markupsafe import Markup

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-secret-change-me")
DATABASE = os.environ.get("DATABASE_URL", "sairssemdor.db")
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")

# --------------- DB helpers ---------------

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA journal_mode=WAL")
        g.db.execute("PRAGMA foreign_keys=ON")
    return g.db


@app.teardown_appcontext
def close_db(exc):
    db = g.pop("db", None)
    if db:
        db.close()


def init_db():
    db = sqlite3.connect(DATABASE)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        email TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        company_name TEXT NOT NULL DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS employees (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id),
        name TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT '',
        department TEXT NOT NULL DEFAULT '',
        exit_date TEXT,
        status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','offboarding','exited')),
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS interviews (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        employee_id INTEGER NOT NULL REFERENCES employees(id),
        started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        completed_at TIMESTAMP,
        status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','in_progress','done'))
    );
    CREATE TABLE IF NOT EXISTS interview_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        interview_id INTEGER NOT NULL REFERENCES interviews(id),
        role TEXT NOT NULL CHECK(role IN ('system','assistant','user')),
        content TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS sops (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        employee_id INTEGER NOT NULL REFERENCES employees(id),
        interview_id INTEGER REFERENCES interviews(id),
        title TEXT NOT NULL,
        department TEXT NOT NULL DEFAULT '',
        content TEXT NOT NULL DEFAULT '',
        share_token TEXT,
        share_expires_at TIMESTAMP,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS checklist_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        employee_id INTEGER NOT NULL REFERENCES employees(id),
        title TEXT NOT NULL,
        is_done INTEGER NOT NULL DEFAULT 0,
        due_date TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    db.close()


# --------------- Auth helpers ---------------

def login_required(f):
    @wraps(f)
    def wrapped(*args, **kwargs):
        if "user_id" not in session:
            flash("Faça login para continuar.", "warning")
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return wrapped


def current_user():
    if "user_id" not in session:
        return None
    return get_db().execute("SELECT * FROM users WHERE id=?", (session["user_id"],)).fetchone()


# --------------- LLM helper ---------------

def call_llm(messages, max_tokens=1024):
    """Call Anthropic API. Falls back to a canned response when key is missing."""
    if not ANTHROPIC_API_KEY:
        return "[Modo demo] Configure ANTHROPIC_API_KEY para respostas reais da IA."
    try:
        import anthropic
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        system_msg = ""
        api_msgs = []
        for m in messages:
            if m["role"] == "system":
                system_msg = m["content"]
            else:
                api_msgs.append({"role": m["role"], "content": m["content"]})
        resp = client.messages.create(
            model="claude-sonnet-4-20250514",
            max_tokens=max_tokens,
            system=system_msg,
            messages=api_msgs,
        )
        return resp.content[0].text
    except Exception as e:
        return f"[Erro LLM] {e}"


# --------------- Routes: Landing / Auth ---------------

@app.route("/")
def landing():
    if "user_id" in session:
        return redirect(url_for("dashboard"))
    return render_template("landing.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        company = request.form.get("company_name", "").strip()
        if not email or not password:
            flash("Email e senha são obrigatórios.", "error")
            return render_template("register.html")
        db = get_db()
        if db.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone():
            flash("Email já cadastrado.", "error")
            return render_template("register.html")
        db.execute(
            "INSERT INTO users (email, password_hash, company_name) VALUES (?,?,?)",
            (email, generate_password_hash(password), company),
        )
        db.commit()
        flash("Conta criada! Faça login.", "success")
        return redirect(url_for("login"))
    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        db = get_db()
        user = db.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        if user and check_password_hash(user["password_hash"], password):
            session["user_id"] = user["id"]
            return redirect(url_for("dashboard"))
        flash("Email ou senha inválidos.", "error")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("landing"))


# --------------- Dashboard ---------------

@app.route("/dashboard")
@login_required
def dashboard():
    db = get_db()
    employees = db.execute(
        "SELECT * FROM employees WHERE user_id=? ORDER BY created_at DESC",
        (session["user_id"],),
    ).fetchall()
    stats = {
        "total": len(employees),
        "offboarding": sum(1 for e in employees if e["status"] == "offboarding"),
        "exited": sum(1 for e in employees if e["status"] == "exited"),
    }
    sop_count = 0
    for e in employees:
        sop_count += db.execute("SELECT COUNT(*) as c FROM sops WHERE employee_id=?", (e["id"],)).fetchone()["c"]
    stats["sops"] = sop_count
    return render_template("dashboard.html", employees=employees, stats=stats)


# --------------- Employees CRUD ---------------

@app.route("/employees", methods=["GET", "POST"])
@login_required
def employees():
    db = get_db()
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        role = request.form.get("role", "").strip()
        department = request.form.get("department", "").strip()
        if not name:
            flash("Nome é obrigatório.", "error")
        else:
            db.execute(
                "INSERT INTO employees (user_id, name, role, department) VALUES (?,?,?,?)",
                (session["user_id"], name, role, department),
            )
            db.commit()
            flash("Funcionário adicionado.", "success")
        return redirect(url_for("employees"))
    rows = db.execute(
        "SELECT * FROM employees WHERE user_id=? ORDER BY created_at DESC",
        (session["user_id"],),
    ).fetchall()
    return render_template("employees.html", employees=rows)


@app.route("/employees/<int:id>/offboard", methods=["POST"])
@login_required
def start_offboard(id):
    db = get_db()
    emp = db.execute(
        "SELECT * FROM employees WHERE id=? AND user_id=?", (id, session["user_id"])
    ).fetchone()
    if not emp:
        abort(404)
    exit_date = request.form.get("exit_date", "")
    db.execute(
        "UPDATE employees SET status='offboarding', exit_date=? WHERE id=?",
        (exit_date or None, id),
    )
    existing = db.execute("SELECT id FROM checklist_items WHERE employee_id=?", (id,)).fetchone()
    if not existing:
        default_items = [
            "Entrevista de extração de conhecimento",
            "Documentar processos críticos (SOP)",
            "Transferir acessos e credenciais",
            "Fazer handoff com substituto",
            "Devolver equipamentos",
            "Revogar acessos aos sistemas",
            "Entrevista de desligamento (RH)",
        ]
        due = exit_date or None
        for title in default_items:
            db.execute(
                "INSERT INTO checklist_items (employee_id, title, due_date) VALUES (?,?,?)",
                (id, title, due),
            )
    db.commit()
    flash(f"Offboarding iniciado para {emp['name']}.", "success")
    return redirect(url_for("checklist", employee_id=id))


# --------------- Interview Wizard ---------------

INTERVIEW_SYSTEM_PROMPT = """Você é um entrevistador especializado em extração de conhecimento tácito.
Seu objetivo é entrevistar um funcionário que está saindo da empresa para documentar todo o conhecimento crítico que ele possui.
Faça perguntas adaptativas, uma de cada vez. Cubra:
- Processos diários e semanais que só essa pessoa domina
- Contatos-chave e relacionamentos importantes
- Workarounds e soluções não documentadas
- Decisões históricas e o contexto por trás delas
- Ferramentas, scripts ou automações pessoais
- Riscos e pontos de atenção para o sucessor
Seja empático, objetivo e extraia o máximo de detalhes práticos.
Funcionário: {name}, Cargo: {role}, Departamento: {department}
Comece se apresentando brevemente e fazendo a primeira pergunta."""


@app.route("/interview/<int:employee_id>")
@login_required
def interview_ui(employee_id):
    db = get_db()
    emp = db.execute(
        "SELECT * FROM employees WHERE id=? AND user_id=?",
        (employee_id, session["user_id"]),
    ).fetchone()
    if not emp:
        abort(404)
    interview = db.execute(
        "SELECT * FROM interviews WHERE employee_id=? ORDER BY id DESC LIMIT 1",
        (employee_id,),
    ).fetchone()
    if not interview:
        db.execute(
            "INSERT INTO interviews (employee_id, status) VALUES (?, 'in_progress')",
            (employee_id,),
        )
        db.commit()
        interview = db.execute(
            "SELECT * FROM interviews WHERE employee_id=? ORDER BY id DESC LIMIT 1",
            (employee_id,),
        ).fetchone()
        sys_prompt = INTERVIEW_SYSTEM_PROMPT.format(
            name=emp["name"], role=emp["role"], department=emp["department"]
        )
        db.execute(
            "INSERT INTO interview_messages (interview_id, role, content) VALUES (?,?,?)",
            (interview["id"], "system", sys_prompt),
        )
        msgs = [{"role": "system", "content": sys_prompt}]
        first_reply = call_llm(msgs)
        db.execute(
            "INSERT INTO interview_messages (interview_id, role, content) VALUES (?,?,?)",
            (interview["id"], "assistant", first_reply),
        )
        db.commit()
    messages = db.execute(
        "SELECT * FROM interview_messages WHERE interview_id=? AND role != 'system' ORDER BY created_at",
        (interview["id"],),
    ).fetchall()
    return render_template(
        "interview.html", employee=emp, interview=interview, messages=messages
    )


@app.route("/interview/<int:employee_id>/message", methods=["POST"])
@login_required
def interview_message(employee_id):
    db = get_db()
    emp = db.execute(
        "SELECT * FROM employees WHERE id=? AND user_id=?",
        (employee_id, session["user_id"]),
    ).fetchone()
    if not emp:
        abort(404)
    interview = db.execute(
        "SELECT * FROM interviews WHERE employee_id=? ORDER BY id DESC LIMIT 1",
        (employee_id,),
    ).fetchone()
    if not interview:
        abort(404)
    user_msg = request.form.get("message", "").strip()
    if not user_msg:
        return ""
    db.execute(
        "INSERT INTO interview_messages (interview_id, role, content) VALUES (?,?,?)",
        (interview["id"], "user", user_msg),
    )
    db.commit()
    all_msgs = db.execute(
        "SELECT role, content FROM interview_messages WHERE interview_id=? ORDER BY created_at",
        (interview["id"],),
    ).fetchall()
    msgs = [{"role": m["role"], "content": m["content"]} for m in all_msgs]
    reply = call_llm(msgs)
    db.execute(
        "INSERT INTO interview_messages (interview_id, role, content) VALUES (?,?,?)",
        (interview["id"], "assistant", reply),
    )
    db.commit()
    return render_template("_message_pair.html", user_msg=user_msg, assistant_msg=reply)


@app.route("/interview/<int:employee_id>/generate-sop", methods=["POST"])
@login_required
def generate_sop(employee_id):
    db = get_db()
    emp = db.execute(
        "SELECT * FROM employees WHERE id=? AND user_id=?",
        (employee_id, session["user_id"]),
    ).fetchone()
    if not emp:
        abort(404)
    interview = db.execute(
        "SELECT * FROM interviews WHERE employee_id=? ORDER BY id DESC LIMIT 1",
        (employee_id,),
    ).fetchone()
    if not interview:
        flash("Nenhuma entrevista encontrada.", "error")
        return redirect(url_for("interview_ui", employee_id=employee_id))
    all_msgs = db.execute(
        "SELECT role, content FROM interview_messages WHERE interview_id=? ORDER BY created_at",
        (interview["id"],),
    ).fetchall()
    transcript = "\n".join(f"[{m['role']}]: {m['content']}" for m in all_msgs if m["role"] != "system")
    sop_prompt = [
        {"role": "system", "content": """Você é um especialista em documentação de processos.
A partir da transcrição de uma entrevista de extração de conhecimento, gere um SOP (Standard Operating Procedure) completo e estruturado em Markdown.
Inclua: Título, Objetivo, Escopo, Pré-requisitos, Procedimento passo-a-passo, Contatos-chave, Riscos e Mitigações, FAQs.
Seja detalhado e prático."""},
        {"role": "user", "content": f"Transcrição da entrevista com {emp['name']} ({emp['role']}, {emp['department']}):\n\n{transcript}"},
    ]
    sop_content = call_llm(sop_prompt, max_tokens=4096)
    title_line = sop_content.split("\n")[0].replace("#", "").strip() or f"SOP - {emp['name']} - {emp['role']}"
    db.execute(
        "INSERT INTO sops (employee_id, interview_id, title, department, content) VALUES (?,?,?,?,?)",
        (emp["id"], interview["id"], title_line, emp["department"], sop_content),
    )
    db.execute(
        "UPDATE interviews SET status='done', completed_at=CURRENT_TIMESTAMP WHERE id=?",
        (interview["id"],),
    )
    db.commit()
    flash("SOP gerado com sucesso!", "success")
    return redirect(url_for("sop_library"))


# --------------- SOP Library ---------------

@app.route("/sops")
@login_required
def sop_library():
    db = get_db()
    q = request.args.get("q", "").strip()
    dept = request.args.get("department", "").strip()
    query = """SELECT sops.*, employees.name as emp_name FROM sops
               JOIN employees ON sops.employee_id = employees.id
               WHERE employees.user_id = ?"""
    params = [session["user_id"]]
    if q:
        query += " AND (sops.title LIKE ? OR sops.content LIKE ?)"
        params += [f"%{q}%", f"%{q}%"]
    if dept:
        query += " AND sops.department = ?"
        params.append(dept)
    query += " ORDER BY sops.created_at DESC"
    sops = db.execute(query, params).fetchall()
    departments = db.execute(
        """SELECT DISTINCT sops.department FROM sops
           JOIN employees ON sops.employee_id = employees.id
           WHERE employees.user_id = ? AND sops.department != ''""",
        (session["user_id"],),
    ).fetchall()
    return render_template("sop_library.html", sops=sops, departments=departments, q=q, dept=dept)


@app.route("/sops/<int:id>")
@login_required
def sop_detail(id):
    db = get_db()
    sop = db.execute(
        """SELECT sops.*, employees.name as emp_name, employees.role as emp_role
           FROM sops JOIN employees ON sops.employee_id = employees.id
           WHERE sops.id = ? AND employees.user_id = ?""",
        (id, session["user_id"]),
    ).fetchone()
    if not sop:
        abort(404)
    return render_template("sop_detail.html", sop=sop)


@app.route("/sops/<int:id>/export")
@login_required
def sop_export(id):
    db = get_db()
    sop = db.execute(
        """SELECT sops.*, employees.name as emp_name
           FROM sops JOIN employees ON sops.employee_id = employees.id
           WHERE sops.id = ? AND employees.user_id = ?""",
        (id, session["user_id"]),
    ).fetchone()
    if not sop:
        abort(404)
    fmt = request.args.get("format", "markdown")
    if fmt == "markdown":
        return Response(
            sop["content"],
            mimetype="text/markdown",
            headers={"Content-Disposition": f'attachment; filename="{sop["title"]}.md"'},
        )
    return render_template("sop_print.html", sop=sop)


@app.route("/sops/<int:id>/share", methods=["POST"])
@login_required
def sop_share(id):
    db = get_db()
    sop = db.execute(
        """SELECT sops.id FROM sops JOIN employees ON sops.employee_id = employees.id
           WHERE sops.id = ? AND employees.user_id = ?""",
        (id, session["user_id"]),
    ).fetchone()
    if not sop:
        abort(404)
    token = secrets.token_urlsafe(32)
    expires = datetime.utcnow() + timedelta(days=7)
    db.execute(
        "UPDATE sops SET share_token=?, share_expires_at=? WHERE id=?",
        (token, expires.isoformat(), id),
    )
    db.commit()
    link = request.host_url.rstrip("/") + url_for("sop_public", token=token)
    return f'<div class="mt-2 p-3 bg-gray-800 rounded"><span class="text-green-400 text-sm">Link válido por 7 dias:</span><br><input type="text" value="{link}" readonly class="w-full mt-1 bg-gray-900 text-gray-200 px-2 py-1 rounded text-sm" onclick="this.select()"></div>'


@app.route("/s/<token>")
def sop_public(token):
    db = get_db()
    sop = db.execute(
        "SELECT * FROM sops WHERE share_token=?", (token,)
    ).fetchone()
    if not sop:
        abort(404)
    if sop["share_expires_at"]:
        expires = datetime.fromisoformat(sop["share_expires_at"])
        if datetime.utcnow() > expires:
            abort(404)
    return render_template("sop_public.html", sop=sop)


# --------------- Checklist ---------------

@app.route("/checklist/<int:employee_id>", methods=["GET", "PATCH"])
@login_required
def checklist(employee_id):
    db = get_db()
    emp = db.execute(
        "SELECT * FROM employees WHERE id=? AND user_id=?",
        (employee_id, session["user_id"]),
    ).fetchone()
    if not emp:
        abort(404)
    if request.method == "PATCH":
        item_id = request.form.get("item_id")
        if item_id:
            item = db.execute("SELECT * FROM checklist_items WHERE id=? AND employee_id=?", (item_id, employee_id)).fetchone()
            if item:
                new_val = 0 if item["is_done"] else 1
                db.execute("UPDATE checklist_items SET is_done=? WHERE id=?", (new_val, item_id))
                db.commit()
        items = db.execute(
            "SELECT * FROM checklist_items WHERE employee_id=? ORDER BY created_at", (employee_id,)
        ).fetchall()
        return render_template("_checklist_items.html", items=items, employee=emp)
    items = db.execute(
        "SELECT * FROM checklist_items WHERE employee_id=? ORDER BY created_at", (employee_id,)
    ).fetchall()
    progress = 0
    if items:
        progress = int(sum(1 for i in items if i["is_done"]) / len(items) * 100)
    return render_template("checklist.html", employee=emp, items=items, progress=progress)


# --------------- Template filters ---------------

@app.template_filter("nl2br")
def nl2br_filter(s):
    if not s:
        return ""
    return Markup(s.replace("\n", "<br>"))


# --------------- Main ---------------

if __name__ == "__main__":
    init_db()
    app.run(debug=True, port=5000)
