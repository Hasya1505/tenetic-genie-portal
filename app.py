"""
Tenetic Comscore Multi-Agent Intelligence Web Portal
Flask backend + Databricks Genie API proxy.

Security:
- Secrets live only in .env (never in source, never sent to the frontend).
- Per-IP rate limit, input validation, security headers, friendly errors.
"""
import csv
import io
import json
import os
import time
import threading
from collections import defaultdict, deque

import requests
from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request, abort

load_dotenv()

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024  # small JSON payloads only

AGENTS = {
    "executive": "SPACE_ID_EXECUTIVE",
    "platform": "SPACE_ID_PLATFORM",
    "regional": "SPACE_ID_REGIONAL",
    "category": "SPACE_ID_CATEGORY",
    "engagement": "SPACE_ID_ENGAGEMENT",
    "orchestrator": "SPACE_ID_ORCHESTRATOR",
}

MAX_QUESTION_CHARS = 500
MAX_UI_ROWS = 500
POLL_TIMEOUT_SECONDS = 60
RATE_LIMIT_PER_MINUTE = 20

# --- lightweight in-memory per-IP rate limiter ---
_rate_lock = threading.Lock()
_rate_hits = defaultdict(deque)


def rate_limited(ip: str) -> bool:
    now = time.time()
    with _rate_lock:
        q = _rate_hits[ip]
        while q and q[0] <= now - 60:
            q.popleft()
        if len(q) >= RATE_LIMIT_PER_MINUTE:
            return True
        q.append(now)
        return False


@app.after_request
def security_headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return resp


def cfg():
    host = (os.getenv("DATABRICKS_HOST") or "").strip().rstrip("/")
    if host and not host.startswith("http"):
        host = "https://" + host
    token = (os.getenv("DATABRICKS_TOKEN") or "").strip()
    return host, token


def err(message, status):
    return jsonify({"ok": False, "error": message}), status


# ---------------- pages ----------------
@app.route("/")
def home():
    return render_template("home.html")


@app.route("/agent/<agent_key>")
def agent_page(agent_key):
    if agent_key not in AGENTS:
        abort(404)
    return render_template(f"{agent_key}.html")


@app.route("/health")
def health():
    host, token = cfg()
    spaces = {k: bool(os.getenv(v)) for k, v in AGENTS.items()}
    return jsonify({
        "ok": True,
        "databricks_configured": bool(host and token),
        "host_configured": bool(host),
        "token_configured": bool(token),
        "spaces_configured": spaces,
    })


# ---------------- Genie proxy ----------------
def db_request(method, url, token, **kwargs):
    kwargs.setdefault("timeout", 30)
    return requests.request(
        method, url,
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json"},
        **kwargs,
    )


def friendly_http_error(status):
    if status in (401, 403):
        return err("Databricks authentication failed (401/403). "
                   "Your DATABRICKS_TOKEN may be expired or missing Genie permissions. "
                   "Please check the .env file.", 502)
    if status == 429:
        return err("Databricks rate limit reached (429). Please wait a minute and try again.", 429)
    if status in (500, 503):
        return err("Databricks SQL Warehouse may be cold-starting (500/503). "
                   "Please wait 30–60 seconds and try again.", 503)
    return err(f"Databricks returned an error (HTTP {status}). Please try again.", 502)


def _rows_from_external_links(links, fmt):
    """Download result chunks Databricks returns as short-lived links.

    Genie may return rows either inline (data_array) or as EXTERNAL_LINKS.
    The presigned URL carries its own credential, so no Authorization
    header is sent, and the URL is never returned to the browser.
    """
    rows = []
    for link in links or []:
        if len(rows) > MAX_UI_ROWS:
            break
        url = (link or {}).get("external_link") or ""
        if not url.startswith("https://"):
            continue
        r = requests.get(url, timeout=30)
        if not r.ok:
            continue
        text = r.text.strip()
        if not text:
            continue
        if (fmt or "").upper() == "CSV":
            parsed = list(csv.reader(io.StringIO(text)))
            # CSV chunks may or may not carry a header row; the schema
            # columns are already known, so drop a matching header if present.
            rows.extend(parsed)
            continue
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = []
            for line in text.splitlines():
                line = line.strip().rstrip(",")
                if line:
                    try:
                        parsed.append(json.loads(line))
                    except ValueError:
                        pass
        if isinstance(parsed, list):
            rows.extend(row if isinstance(row, list) else [row] for row in parsed)
    return rows


def extract_result(host, token, space_id, conversation_id, message):
    """Pull text, SQL, columns and rows out of a COMPLETED Genie message."""
    text_parts, answer_parts, sql, columns, rows = [], [], "", [], []
    total_rows = None
    manifest_truncated = False
    message_id = message.get("message_id") or message.get("id")
    for att in message.get("attachments") or []:
        text = att.get("text") or {}
        if text.get("content"):
            text_parts.append(text["content"])
            if text.get("purpose") == "TEXT_ATTACHMENT_PURPOSE_ANSWER":
                answer_parts.append(text["content"])
        query = att.get("query") or {}
        if query.get("query"):
            sql = query["query"]
        meta = query.get("query_result_metadata") or {}
        if meta.get("row_count") is not None:
            total_rows = meta["row_count"]
        manifest_truncated = manifest_truncated or bool(meta.get("is_truncated"))
        att_id = att.get("attachment_id")
        if att_id and query and message_id:
            url = (f"{host}/api/2.0/genie/spaces/{space_id}"
                   f"/conversations/{conversation_id}"
                   f"/messages/{message_id}"
                   f"/attachments/{att_id}/query-result")
            try:
                r = db_request("GET", url, token)
                if r.ok:
                    payload = r.json()
                    # statement_response shape (also tolerate flatter shapes)
                    sr = payload.get("statement_response") or payload
                    manifest = sr.get("manifest") or {}
                    schema = manifest.get("schema") or {}
                    columns = [c.get("name", "") for c in schema.get("columns", [])]
                    if manifest.get("total_row_count") is not None:
                        total_rows = manifest["total_row_count"]
                    manifest_truncated = manifest_truncated or bool(manifest.get("truncated"))
                    result = sr.get("result") or {}
                    rows = result.get("data_array") or []
                    if not rows and result.get("external_links"):
                        rows = _rows_from_external_links(
                            result["external_links"], manifest.get("format"))
                        # Drop a CSV header row if it repeats the column names.
                        if rows and columns and [str(c) for c in rows[0]] == columns:
                            rows = rows[1:]
            except requests.RequestException:
                pass  # text/SQL still returned; table simply empty
    chosen_text = answer_parts or text_parts
    if not chosen_text and message.get("content"):
        chosen_text.append(message["content"])
    row_count = total_rows if total_rows is not None else len(rows)
    truncated = manifest_truncated or len(rows) > MAX_UI_ROWS or row_count > MAX_UI_ROWS
    return {
        "ok": True,
        "conversation_id": conversation_id,
        "status": message.get("status", "COMPLETED"),
        "text": "\n\n".join(chosen_text).strip(),
        "sql": sql,
        "columns": columns,
        "rows": rows[:MAX_UI_ROWS],
        "row_count": row_count,
        "truncated": truncated,
    }


@app.route("/api/chat/<agent_key>", methods=["POST"])
def chat(agent_key):
    if agent_key not in AGENTS:
        return err("Unknown agent.", 404)
    if rate_limited(request.remote_addr or "unknown"):
        return err("Too many requests. Please wait a minute and try again.", 429)

    data = request.get_json(silent=True) or {}
    question = str(data.get("question") or "").strip()
    conversation_id = str(data.get("conversation_id") or "").strip()
    if not question:
        return err("Please type a question first.", 400)
    if len(question) > MAX_QUESTION_CHARS:
        return err(f"Question is too long. Please keep it within {MAX_QUESTION_CHARS} characters.", 400)

    host, token = cfg()
    space_id = (os.getenv(AGENTS[agent_key]) or "").strip()
    if not host or not token:
        return err("Databricks is not configured yet. Add DATABRICKS_HOST and "
                   "DATABRICKS_TOKEN to the .env file, then restart the app.", 503)
    if not space_id:
        return err(f"This agent is not configured yet. Add {AGENTS[agent_key]} "
                   "to the .env file, then restart the app.", 503)

    base = f"{host}/api/2.0/genie/spaces/{space_id}"
    try:
        if conversation_id:
            r = db_request("POST",
                           f"{base}/conversations/{conversation_id}/messages",
                           token, json={"content": question})
            if not r.ok:
                return friendly_http_error(r.status_code)
            message = r.json()
            message_id = message.get("id") or message.get("message_id")
        else:
            r = db_request("POST", f"{base}/start-conversation",
                           token, json={"content": question})
            if not r.ok:
                return friendly_http_error(r.status_code)
            payload = r.json()
            conversation_id = (payload.get("conversation_id")
                               or (payload.get("conversation") or {}).get("id") or "")
            message = payload.get("message") or {}
            message_id = (message.get("message_id") or message.get("id")
                          or payload.get("message_id"))

        if not conversation_id or not message_id:
            return err("Databricks Genie did not return a conversation. Please try again.", 502)

        # poll with exponential backoff: 1.2s -> capped 3.0s, max 60s
        deadline = time.time() + POLL_TIMEOUT_SECONDS
        delay = 1.2
        while True:
            status = (message.get("status") or "").upper()
            if status == "COMPLETED":
                return jsonify(extract_result(host, token, space_id,
                                              conversation_id, message))
            if status == "QUERY_RESULT_EXPIRED":
                return err("This Genie result has expired. Please ask the "
                           "question again to run it fresh.", 502)
            if status in ("FAILED", "CANCELLED"):
                return err("Genie could not complete this query "
                           f"({status.lower()}). Try rephrasing the question "
                           "or asking something within this agent's scope.", 502)
            if time.time() >= deadline:
                return err("This query is taking longer than 60 seconds "
                           "(possible SQL Warehouse cold start). Please try again.", 504)
            time.sleep(delay)
            delay = min(delay * 1.5, 3.0)
            r = db_request("GET",
                           f"{base}/conversations/{conversation_id}/messages/{message_id}",
                           token)
            if not r.ok:
                return friendly_http_error(r.status_code)
            message = r.json()
    except requests.Timeout:
        return err("Databricks request timed out. Please try again in a moment.", 504)
    except requests.RequestException:
        return err("Could not reach Databricks. Check DATABRICKS_HOST in .env "
                   "and your network, then try again.", 502)


@app.errorhandler(404)
def not_found(_e):
    if request.path.startswith("/api/"):
        return err("Not found.", 404)
    return ("<h1>404 — Page not found</h1><p><a href='/'>← Back to Tenetic Intelligence home</a></p>", 404)


if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))
    app.run(host="127.0.0.1", port=port, debug=False)
