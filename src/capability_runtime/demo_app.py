from __future__ import annotations

import html
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

MEMBERS = {
    "DEMO-1007": {
        "name": "Avery Morgan",
        "masked_id": "•••• 1007",
        "account": "Savings",
        "balance": "$8,420.18",
        "preference": "Paper",
    },
    "DEMO-2002": {
        "name": "Jordan Lee",
        "masked_id": "•••• 2002",
        "account": "Savings",
        "balance": "$2,104.63",
        "preference": "Paperless",
    },
    "DEMO-ESCALATE": {
        "name": "Casey Rivera",
        "masked_id": "•••• 4419",
        "account": "Savings",
        "balance": "$5,912.04",
        "preference": "Paper",
    },
}


class DemoServer:
    def __init__(self, host: str = "127.0.0.1", port: int = 8765) -> None:
        self.host = host
        self.requested_port = port
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        if self._server is None:
            return self.requested_port
        return int(self._server.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def __enter__(self) -> DemoServer:
        self._server = ThreadingHTTPServer((self.host, self.requested_port), DemoRequestHandler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()
        if self._thread:
            self._thread.join(timeout=3)

    def serve_forever(self) -> None:
        with self:
            assert self._thread is not None
            self._thread.join()


class DemoRequestHandler(BaseHTTPRequestHandler):
    server_version = "LedgerDeskDemo/1.0"

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        routes = {
            "/": self._shell,
            "/member-search": self._member_search,
            "/member-results": self._member_results,
            "/account": self._account,
            "/review": self._review,
            "/health": self._health,
        }
        handler = routes.get(parsed.path)
        if handler is None:
            self._send(_page("Not found", "<h1>Page not found</h1>"), HTTPStatus.NOT_FOUND)
            return
        handler(query)

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _shell(self, query: dict[str, list[str]]) -> None:
        notice = ""
        if query.get("notice") == ["1"]:
            notice = """
            <div class="modal-backdrop" id="system-notice">
              <section class="dialog" role="dialog" aria-labelledby="notice-title">
                <span class="eyebrow">System notice</span>
                <h2 id="notice-title">Nightly processing completed</h2>
                <p>Some balances may take a moment to refresh. You may continue.</p>
                <button type="button" onclick="document.getElementById('system-notice').remove()">Dismiss notice</button>
              </section>
            </div>
            """
        body = f"""
        <div class="app-shell">
          <header class="topbar">
            <div class="brand-mark">LD</div>
            <div><strong>LedgerDesk</strong><span>Operations Console</span></div>
            <div class="environment">TRAINING · SYNTHETIC DATA</div>
          </header>
          <aside class="sidebar" aria-label="Primary navigation">
            <div class="branch"><span>Northshore Demo CU</span><small>Branch 014</small></div>
            <nav>
              <a class="active" href="/member-search" target="workspace">Member servicing</a>
              <a href="#">Accounts</a><a href="#">Documents</a><a href="#">Operations</a>
            </nav>
            <div class="operator"><span class="avatar">OP</span><span>Demo Operator<small>Servicing role</small></span></div>
          </aside>
          <main class="workspace-shell">
            <div class="crumbs">Member servicing <span>/</span> Statement preferences</div>
            <iframe name="workspace" title="Member servicing workspace" src="/member-search"></iframe>
          </main>
        </div>
        {notice}
        """
        self._send(_page("LedgerDesk Operations", body, shell=True))

    def _member_search(self, query: dict[str, list[str]]) -> None:
        body = """
        <div class="panel-heading">
          <span class="eyebrow">Member servicing</span>
          <h1>Find a member</h1>
          <p>Search the training directory before changing an account preference.</p>
        </div>
        <div class="card search-card">
          <form action="/member-results" method="get">
            <label for="member-field">Member ID</label>
            <div class="field-row">
              <input id="member-field" name="member_id" autocomplete="off" placeholder="e.g. DEMO-1007" required>
              <button type="submit">Search member</button>
            </div>
            <p class="field-help">Training IDs only. No production member data is available.</p>
          </form>
        </div>
        <div class="audit-note"><strong>Audit mode enabled</strong><span>All preference reviews are recorded.</span></div>
        """
        self._send(_page("Find a member", body))

    def _member_results(self, query: dict[str, list[str]]) -> None:
        member_id = query.get("member_id", [""])[0].strip().upper()
        if not member_id:
            body = _state_panel(
                "Validation error",
                "A member ID is required.",
                "Return to member search",
                "/member-search",
                "warning",
            )
            self._send(_page("Validation error", body))
            return
        member = MEMBERS.get(member_id)
        if member is None:
            body = _state_panel(
                "No member found",
                "The training directory has no member matching that identifier.",
                "Search again",
                "/member-search",
                "neutral",
            )
            self._send(_page("No member found", body))
            return
        safe_id = html.escape(member_id)
        body = f"""
        <div class="panel-heading">
          <span class="eyebrow">Search result</span>
          <h1>Member profile</h1>
          <p>One exact match in the training directory.</p>
        </div>
        <section class="member-summary">
          <div class="member-avatar">{html.escape(str(member["name"])[0])}</div>
          <div><h2>{html.escape(str(member["name"]))}</h2><p>Member {html.escape(str(member["masked_id"]))} · Active</p></div>
          <span class="status-pill">Verified training record</span>
        </section>
        <section class="card">
          <div class="section-title"><div><span class="eyebrow">Deposit accounts</span><h2>Open accounts</h2></div><span>1 account</span></div>
          <table><thead><tr><th>Type</th><th>Available balance</th><th>Statements</th><th></th></tr></thead>
          <tbody><tr><td><strong>Savings</strong><small>Share 01</small></td><td>{html.escape(str(member["balance"]))}</td><td>{html.escape(str(member["preference"]))}</td>
          <td><a class="button-link" href="/account?{urlencode({"member_id": member_id})}">Open savings account</a></td></tr></tbody></table>
        </section>
        <a class="back-link" href="/member-search">← Search another member</a>
        """
        self._send(_page(f"Member {safe_id}", body))

    def _account(self, query: dict[str, list[str]]) -> None:
        member_id = query.get("member_id", [""])[0].strip().upper()
        member = MEMBERS.get(member_id)
        if member is None:
            self._send(_page("Permission denied", _permission_denied()), HTTPStatus.FORBIDDEN)
            return
        body = f"""
        <div class="panel-heading">
          <span class="eyebrow">Savings · Share 01</span>
          <h1>Savings account</h1>
          <p>{html.escape(str(member["name"]))} · {html.escape(str(member["masked_id"]))}</p>
        </div>
        <div class="two-column">
          <section class="card balance-card"><span>Available balance</span><strong>{html.escape(str(member["balance"]))}</strong><small>Training data · updated today</small></section>
          <section class="card">
            <span class="eyebrow">Statement settings</span><h2>Delivery preference</h2>
            <form id="preference-form" action="/review" method="get">
              <input type="hidden" name="member_id" value="{html.escape(member_id)}">
              <label for="delivery-field">Statement delivery</label>
              <select id="delivery-field" name="delivery_method">
                <option{" selected" if member["preference"] == "Paper" else ""}>Paper</option>
                <option{" selected" if member["preference"] == "Paperless" else ""}>Paperless</option>
              </select>
              <p class="field-help">This demo stops at review. It never commits the change.</p>
              <button type="submit">Continue to review</button>
            </form>
          </section>
        </div>
        <a class="back-link" href="/member-results?{urlencode({"member_id": member_id})}">← Back to member profile</a>
        {_escalation_script(member_id)}
        """
        self._send(_page("Savings account", body))

    def _review(self, query: dict[str, list[str]]) -> None:
        member_id = query.get("member_id", [""])[0].strip().upper()
        delivery = query.get("delivery_method", [""])[0]
        approved = query.get("approved", [""])[0] == "1"
        member = MEMBERS.get(member_id)
        if member is None or delivery not in {"Paper", "Paperless"}:
            body = _state_panel(
                "Validation error",
                "The review request was incomplete or invalid.",
                "Return to member search",
                "/member-search",
                "warning",
            )
            self._send(_page("Validation error", body), HTTPStatus.BAD_REQUEST)
            return
        if member_id == "DEMO-ESCALATE" and not approved:
            self._send(_page("Permission denied", _permission_denied()), HTTPStatus.FORBIDDEN)
            return
        body = f"""
        <div class="panel-heading review-heading">
          <span class="eyebrow">Review only · no change submitted</span>
          <h1>Review statement preference</h1>
          <p>Confirm the requested values before a separately authorized commit.</p>
        </div>
        <section class="card review-card">
          <div class="review-row"><span>Member reference</span><strong id="review-member">{html.escape(str(member["masked_id"]))}</strong></div>
          <div class="review-row"><span>Account type</span><strong id="review-account">Savings</strong></div>
          <div class="review-row"><span>Current delivery</span><strong>{html.escape(str(member["preference"]))}</strong></div>
          <div class="review-row changed"><span>Requested delivery</span><strong id="review-delivery">{html.escape(delivery)}</strong></div>
          <div class="review-row"><span>Workflow state</span><strong id="review-status" class="status-text">Ready for authorized review</strong></div>
        </section>
        <div class="review-footer"><span>✓ Checkpoint reached</span><p>No irreversible action was executed.</p></div>
        """
        self._send(_page("Review statement preference", body))

    def _health(self, query: dict[str, list[str]]) -> None:
        self._send("ok", content_type="text/plain")

    def _send(
        self,
        content: str,
        status: HTTPStatus = HTTPStatus.OK,
        *,
        content_type: str = "text/html; charset=utf-8",
    ) -> None:
        encoded = content.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(encoded)


def _escalation_script(member_id: str) -> str:
    if member_id != "DEMO-ESCALATE":
        return ""
    return """
    <script>
      document.getElementById('preference-form').addEventListener('submit', (event) => {
        if (document.getElementById('supervisor-dialog')) return;
        event.preventDefault();
        const form = event.currentTarget;
        const dialog = document.createElement('div');
        dialog.id = 'supervisor-dialog';
        dialog.className = 'modal-backdrop';
        dialog.innerHTML = `<section class="dialog" role="dialog" aria-labelledby="supervisor-title">
          <span class="eyebrow">Manual control required</span>
          <h2 id="supervisor-title">Supervisor confirmation required</h2>
          <p>This training record is flagged for a one-time operator review.</p>
          <button type="button" id="approve-once">Approve once and continue</button>
        </section>`;
        document.body.appendChild(dialog);
        dialog.querySelector('#approve-once').addEventListener('click', () => {
          const params = new URLSearchParams(new FormData(form));
          params.set('approved', '1');
          window.location.assign('/review?' + params.toString());
        });
      });
    </script>
    """


def _permission_denied() -> str:
    return _state_panel(
        "Permission denied",
        "The current training role cannot open this account.",
        "Return to member search",
        "/member-search",
        "danger",
    )


def _state_panel(
    title: str,
    message: str,
    link_text: str,
    link: str,
    tone: str,
) -> str:
    return f"""
    <section class="state-panel {html.escape(tone)}" role="alert">
      <div class="state-icon">!</div><span class="eyebrow">Workflow stopped</span>
      <h1>{html.escape(title)}</h1><p>{html.escape(message)}</p>
      <a class="button-link" href="{html.escape(link)}">{html.escape(link_text)}</a>
    </section>
    """


def _page(title: str, body: str, *, shell: bool = False) -> str:
    body_class = "shell-page" if shell else "workspace-page"
    return f"""<!doctype html>
    <html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>{html.escape(title)}</title><style>{_CSS}</style></head>
    <body class="{body_class}">{body}</body></html>"""


_CSS = """
:root{--ink:#17322d;--muted:#61736f;--line:#d9e1de;--paper:#f6f8f7;--white:#fff;--teal:#087f6b;--teal-dark:#056452;--gold:#e7b84e;--danger:#aa3b3b;--shadow:0 14px 40px rgba(22,53,47,.08)}
*{box-sizing:border-box}body{margin:0;color:var(--ink);font:15px/1.5 Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif;background:var(--paper)}button,input,select{font:inherit}.shell-page{overflow:hidden}.app-shell{display:grid;grid-template:68px calc(100vh - 68px)/230px 1fr;min-height:100vh}.topbar{grid-column:1/3;background:#102b26;color:white;display:flex;align-items:center;padding:0 25px;gap:12px;box-shadow:0 2px 10px rgba(0,0,0,.16);z-index:2}.brand-mark{width:34px;height:34px;border-radius:8px;display:grid;place-items:center;background:var(--gold);color:#17322d;font-weight:900;letter-spacing:-1px}.topbar strong{display:block;font-size:15px;letter-spacing:.2px}.topbar span{display:block;color:#a9c3bd;font-size:11px;text-transform:uppercase;letter-spacing:1.4px}.environment{margin-left:auto;border:1px solid #3d5d56;border-radius:999px;padding:6px 11px;color:#d7e5e1!important;font-size:10px!important}.sidebar{background:#e9efed;border-right:1px solid #cfdad6;display:flex;flex-direction:column}.branch{padding:22px 20px;border-bottom:1px solid #ccd8d4}.branch span,.operator span{display:block;font-weight:700}.branch small,.operator small{display:block;color:var(--muted);font-weight:500}.sidebar nav{padding:15px 10px;display:grid;gap:5px}.sidebar nav a{text-decoration:none;color:#425752;padding:10px 12px;border-radius:6px;font-weight:650;font-size:13px}.sidebar nav a.active{background:#d2e4df;color:var(--teal-dark);border-left:3px solid var(--teal)}.operator{margin:auto 14px 16px;padding-top:14px;border-top:1px solid #cbd6d2;display:flex;align-items:center;gap:9px;font-size:12px}.avatar{width:31px;height:31px;border-radius:50%;background:#c5d9d4;display:grid!important;place-items:center;font-size:10px}.workspace-shell{padding:13px 22px 22px;min-width:0}.crumbs{height:31px;color:#61736f;font-size:12px}.crumbs span{padding:0 6px;color:#91a09d}.workspace-shell iframe{border:1px solid #cad7d3;background:white;border-radius:7px;width:100%;height:calc(100vh - 134px);box-shadow:var(--shadow)}.workspace-page{padding:34px 42px 50px;background:#fbfcfc;min-height:100vh}.panel-heading{border-bottom:1px solid var(--line);padding-bottom:19px;margin-bottom:23px}.eyebrow{display:block;color:var(--teal);font-weight:800;font-size:11px;letter-spacing:1.25px;text-transform:uppercase;margin-bottom:5px}h1,h2,p{margin-top:0}h1{font-family:Georgia,serif;font-size:30px;line-height:1.15;margin-bottom:7px;letter-spacing:-.4px}h2{font-size:17px;margin-bottom:5px}.panel-heading p{color:var(--muted);margin-bottom:0}.card{background:var(--white);border:1px solid var(--line);border-radius:7px;padding:24px;box-shadow:0 6px 22px rgba(33,65,58,.05)}.search-card{max-width:760px}label{display:block;font-weight:750;font-size:13px;margin-bottom:7px}.field-row{display:flex;gap:10px}input,select{border:1px solid #aebeba;border-radius:5px;background:white;color:var(--ink);padding:11px 12px;min-height:44px;outline:none}input{flex:1}select{width:100%;margin-bottom:14px}input:focus,select:focus{border-color:var(--teal);box-shadow:0 0 0 3px rgba(8,127,107,.12)}button,.button-link{border:0;border-radius:5px;background:var(--teal);color:white;padding:11px 17px;min-height:43px;font-weight:750;cursor:pointer;text-decoration:none;display:inline-flex;align-items:center;justify-content:center}button:hover,.button-link:hover{background:var(--teal-dark)}.field-help{font-size:12px;color:var(--muted);margin:8px 0 0}.audit-note{margin-top:17px;max-width:760px;border-left:3px solid var(--gold);padding:10px 14px;background:#fffaf0;font-size:12px}.audit-note strong{margin-right:8px}.member-summary{display:flex;align-items:center;gap:13px;margin-bottom:20px}.member-avatar{width:48px;height:48px;border-radius:50%;background:#d4e6e1;color:var(--teal-dark);font:700 22px Georgia;display:grid;place-items:center}.member-summary h2{margin:0;font-size:18px}.member-summary p{margin:2px 0 0;color:var(--muted)}.status-pill{margin-left:auto;border-radius:999px;background:#e6f4ef;color:#08715f;padding:5px 10px;font-size:11px;font-weight:750}.section-title{display:flex;justify-content:space-between;align-items:end;margin-bottom:14px}.section-title h2{margin:0}.section-title>span{font-size:12px;color:var(--muted)}table{border-collapse:collapse;width:100%;font-size:13px}th{text-align:left;color:var(--muted);font-size:10px;text-transform:uppercase;letter-spacing:.8px;padding:10px;border-bottom:1px solid var(--line)}td{padding:15px 10px;border-bottom:1px solid #edf1f0}td small{display:block;color:var(--muted)}td:last-child{text-align:right}.back-link{display:inline-block;margin-top:18px;color:var(--teal-dark);font-weight:700;text-decoration:none;font-size:13px}.two-column{display:grid;grid-template-columns:minmax(240px,.7fr) minmax(360px,1.3fr);gap:18px}.balance-card{display:flex;flex-direction:column}.balance-card>span{color:var(--muted);font-size:12px}.balance-card>strong{font:700 32px Georgia;margin:10px 0}.balance-card>small{margin-top:auto;color:var(--muted)}.review-card{max-width:760px;padding:0;overflow:hidden}.review-row{display:flex;justify-content:space-between;padding:15px 21px;border-bottom:1px solid var(--line)}.review-row span{color:var(--muted)}.review-row.changed{background:#f0f8f5}.status-text{color:var(--teal)}.review-footer{max-width:760px;display:flex;align-items:center;gap:10px;padding:15px 20px;background:#e5f4ef;border-radius:0 0 7px 7px}.review-footer span{font-weight:800;color:var(--teal-dark)}.review-footer p{margin:0 0 0 auto;color:var(--muted);font-size:12px}.state-panel{max-width:620px;margin:60px auto;text-align:center;background:white;border:1px solid var(--line);border-top:4px solid #889995;border-radius:7px;padding:38px;box-shadow:var(--shadow)}.state-panel.warning{border-top-color:var(--gold)}.state-panel.danger{border-top-color:var(--danger)}.state-icon{width:42px;height:42px;border-radius:50%;margin:0 auto 12px;background:#f4e9e9;color:var(--danger);display:grid;place-items:center;font-weight:900}.state-panel p{color:var(--muted)}.modal-backdrop{position:fixed;inset:0;background:rgba(8,29,25,.68);display:grid;place-items:center;z-index:20;backdrop-filter:blur(2px)}.dialog{width:min(440px,calc(100% - 40px));background:white;border-radius:8px;border-top:4px solid var(--gold);padding:29px;box-shadow:0 30px 80px rgba(0,0,0,.3)}.dialog p{color:var(--muted);margin-bottom:20px}@media(max-width:760px){.two-column{grid-template-columns:1fr}.workspace-page{padding:24px}.field-row{display:block}.field-row button{margin-top:9px;width:100%}}
"""
