"""AI Assistant help endpoints and widget, installed by the guarded integration script."""

import re
from urllib.parse import urlsplit

from agents.job_agent import _job_agent_dir
from tools.job_help_store import HelpStore


def allowed(handler):
    port = handler.server.server_address[1]
    host = handler.headers.get("Host", "").lower()
    if host not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
        return False
    if handler.headers.get("Sec-Fetch-Site", "none") not in {"none", "same-origin"}:
        return False
    origin = handler.headers.get("Origin")
    return not origin or (
        urlsplit(origin).scheme == "http" and urlsplit(origin).netloc.lower() == host
    )


def job_help_get(handler, path):
    if not path.startswith("/api/job/help"):
        return False
    if not allowed(handler):
        handler._send_json({"error": "Open help from the local AI Assistant page."}, 403)
        return True
    root = _job_agent_dir()
    pending = HelpStore(root / "application_help.sqlite3").pending()
    if path == "/api/job/help":
        handler._send_json({"requests": pending})
        return True
    match = re.fullmatch(r"/api/job/help/([a-f0-9]{32})/screenshot", path)
    if match and any(item["id"] == match[1] for item in pending):
        image = root / "help_screenshots" / f"{match[1]}.png"
        if image.is_file():
            data = image.read_bytes()
            handler.send_response(200)
            handler.send_header("Content-Type", "image/png")
            handler.send_header("Cache-Control", "no-store")
            handler.send_header("Content-Length", str(len(data)))
            handler.end_headers()
            handler.wfile.write(data)
            return True
    handler._send_json({"error": "This screenshot is no longer available."}, 404)
    return True


def job_help_post(handler, path, body):
    match = re.fullmatch(r"/api/job/help/([a-f0-9]{32})/reply", path)
    if not match:
        return False
    if not allowed(handler) or not handler.headers.get("Content-Type", "").startswith(
        "application/json"
    ):
        handler._send_json({"error": "Reply from the local AI Assistant help panel."}, 403)
        return True
    try:
        HelpStore(_job_agent_dir() / "application_help.sqlite3").reply(match[1], body)
        handler._send_json({"accepted": True})
    except ValueError as error:
        handler._send_json({"error": str(error)}, 409)
    return True


HELP_WIDGET = r"""
<section id="applicationHelp" aria-live="polite" style="display:none;position:fixed;right:18px;
bottom:18px;width:min(460px,92vw);max-height:82vh;overflow:auto;background:white;color:#172033;
border:2px solid #2563eb;border-radius:12px;padding:18px;box-shadow:0 6px 28px #0003;z-index:9999">
</section>
<script>
(() => {
  let signature = '';
  const panel = document.getElementById('applicationHelp');
  const escape = v => String(v ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;')
    .replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'",'&#039;');
  async function refresh() {
    try {
      const data = await (await fetch('/api/job/help', {cache:'no-store'})).json();
      if (!Array.isArray(data.requests)) return;
      const next = JSON.stringify(data.requests);
      if (signature === next) return; // Never overwrite an answer while it is being typed.
      signature = next;
      panel.style.display = data.requests.length ? 'block' : 'none';
      panel.innerHTML = data.requests.map(q => `<article data-help-id="${q.id}">
        <h3>${q.kind === 'final_review' ? 'Ready for your review' : 'Needs your help'}</h3>
        <strong>${escape(q.title)} · ${escape(q.company)}</strong>
        <p>${escape(q.reason)}</p><p><strong>${escape(q.question)}</strong></p>
        <details><summary>View the current page</summary>
          <img src="/api/job/help/${q.id}/screenshot" alt="Current application page"
            style="width:100%" onerror="this.style.display='none'"></details>
        ${q.can_answer ? (q.choices.length
          ? `<select data-answer style="width:100%"><option value="">Choose an answer</option>` +
            q.choices.map(c => `<option value="${escape(c)}">${escape(c)}</option>`).join('') + '</select>'
          : '<textarea data-answer rows="3" maxlength="2000" aria-label="Your answer" style="width:100%"></textarea>') +
          `<label>Remember this answer <select data-remember>
            <option value="once">Use once</option>${q.can_remember ?
            '<option value="employer">For this employer</option><option value="all">For future applications</option>' : ''}
          </select></label><p><button data-action="answer">Use answer and continue</button></p>` : ''}
        ${q.kind === 'profile_share' ?
          '<p><button data-action="approve">Allow profile sharing and continue</button></p>' : ''}
        ${q.kind === 'final_review' ? '<p><button data-action="resume">Close review</button></p>' : `
        <p><button data-takeover>I’ll handle this in the browser</button></p>
        <p data-manual hidden>Use the open application browser to fix this step.
          Leave the final Submit button untouched, then choose Resume.</p>
        <p><button data-action="resume">Resume after my changes</button>
          <button data-action="skip">Skip this job</button></p>`}<p data-error role="alert"></p>
        <small>Help expires after 10 minutes. Final submission still requires your review.</small>
      </article>`).join('<hr>');
    } catch (_) { /* Existing dashboard remains usable during a transient connection error. */ }
  }
  panel.addEventListener('click', async event => {
    const button = event.target.closest('button');
    if (!button) return;
    const card = button.closest('[data-help-id]');
    if (button.hasAttribute('data-takeover')) {
      card.querySelector('[data-manual]').hidden = false;
      return; // The agent remains paused until Resume is explicitly selected.
    }
    const action = button.dataset.action;
    const body = {action};
    if (action === 'answer') {
      body.answer = card.querySelector('[data-answer]').value;
      body.remember = card.querySelector('[data-remember]').value;
    }
    button.disabled = true;
    try {
      const response = await fetch(`/api/job/help/${card.dataset.helpId}/reply`, {
        method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Could not send the response.');
      signature = ''; await refresh();
    } catch (error) { card.querySelector('[data-error]').textContent = error.message; }
    finally { button.disabled = false; }
  });
  refresh(); setInterval(refresh, 1500);
})();
</script>
"""
