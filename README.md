# SairSemDor

**Extraia o conhecimento do seu time antes que ele vá embora.**

## Como rodar

```bash
pip install -r requirements.txt
cp .env.example .env   # edite com suas credenciais
python app.py
```

Acesse `http://localhost:5000`.

## Features implementadas

- **Auth** — Cadastro e login com email+senha (hash via werkzeug)
- **Entrevista com IA** — Wizard de chat que extrai conhecimento tácito via LLM (Claude) e gera perguntas adaptativas
- **Geração de SOP** — IA consolida a entrevista em SOP estruturado (Markdown)
- **Biblioteca de SOPs** — Listagem com busca full-text e filtro por departamento
- **Offboarding Checklist** — Checklist automático por funcionário com toggle via htmx
- **Export/Share** — Exportar SOP como Markdown ou PDF (via impressão), compartilhar via link público temporário (7 dias)
- **Dashboard** — Painel com métricas e funcionários em offboarding
- **Modo demo** — Funciona sem API key (respostas placeholder)

## Stack

- Python 3 + Flask
- SQLite
- htmx + Tailwind CSS (CDN)
- Anthropic Claude API

## Próximos passos

- Reset de senha por email (SMTP)
- Edição e versionamento de SOPs
- Roles e permissões (admin, RH, gestor)
- Notificações por email de prazos do checklist
- Upload de documentos complementares
- API REST para integrações
- Deploy com Gunicorn + PostgreSQL
