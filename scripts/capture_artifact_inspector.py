# ruff: noqa: E501

from __future__ import annotations

import argparse
import json
from html import escape
from pathlib import Path
from typing import Any

from playwright.sync_api import sync_playwright


def _step_card(step: dict[str, Any]) -> str:
    action = step["action"]
    target = action.get("target") or {}
    checks = ", ".join(
        escape(str(item["expected"])) for item in step.get("postconditions", [])
    ) or "No postcondition"
    return f"""
      <article class="step">
        <div class="step-id">{escape(step["id"])}</div>
        <div>
          <strong>{escape(step["description"])}</strong>
          <p><span>{escape(action["type"])}</span> {escape(target.get("semantic_name", ""))}</p>
          <small>Verify: {checks}</small>
        </div>
      </article>
    """


def render(artifact_path: Path, screenshot_path: Path) -> None:
    artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
    metadata = artifact["metadata"]
    policy = artifact["policy"]
    target = artifact["target"]
    target_name = f"{target['vendor']} {target['product']}"
    inputs = artifact["inputs"]
    steps = "".join(_step_card(step) for step in artifact["steps"])
    input_cards = "".join(
        f"""
        <div class="input-card">
          <code>{escape(item["name"])}</code>
          <strong>{escape(item["value_type"])}</strong>
          <small>{escape(item["sensitivity"])}</small>
        </div>
        """
        for item in inputs
    )
    actions = " · ".join(sorted(policy["allowed_actions"]))
    origin = " · ".join(policy["allowed_origins"])
    document = f"""<!doctype html>
    <html><head><meta charset="utf-8"><style>
      :root{{--ink:#172824;--muted:#667a75;--line:#d7e2df;--paper:#f4f7f6;
        --teal:#087f6b;--dark:#12332d;--gold:#d7a63d}}
      *{{box-sizing:border-box}} body{{margin:0;background:var(--paper);color:var(--ink);
        font:14px/1.45 Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif}}
      header{{height:76px;background:var(--dark);color:white;display:flex;align-items:center;
        padding:0 38px;gap:15px}} .mark{{width:38px;height:38px;border-radius:9px;background:var(--gold);
        color:var(--dark);display:grid;place-items:center;font-weight:900}} header h1{{font-size:18px;margin:0}}
      header p{{margin:2px 0 0;color:#b8cbc6;font-size:12px}} .valid{{margin-left:auto;border:1px solid #527069;
        border-radius:999px;padding:7px 12px;color:#dff3ee;font-size:11px;font-weight:700}}
      main{{max-width:1240px;margin:25px auto;padding:0 25px 35px}} .hero{{display:flex;gap:20px;
        justify-content:space-between;align-items:flex-start;margin-bottom:18px}} .eyebrow{{color:var(--teal);
        text-transform:uppercase;letter-spacing:1.3px;font-weight:800;font-size:10px}} h2{{font:700 28px Georgia,serif;
        margin:5px 0}} .hero p{{margin:0;color:var(--muted)}} .provenance{{background:white;border:1px solid var(--line);
        border-radius:8px;padding:14px 17px;min-width:315px;box-shadow:0 7px 20px rgba(25,59,51,.05)}}
      .provenance strong,.provenance small{{display:block}} .provenance small{{color:var(--muted);margin-top:3px}}
      .grid{{display:grid;grid-template-columns:1.25fr .75fr;gap:18px}} .panel{{background:white;border:1px solid var(--line);
        border-radius:8px;padding:20px;box-shadow:0 7px 20px rgba(25,59,51,.05)}} h3{{font-size:13px;text-transform:uppercase;
        letter-spacing:.8px;margin:0 0 14px;color:#425d56}} .step{{display:grid;grid-template-columns:58px 1fr;
        border-top:1px solid #e7eeec;padding:12px 0;gap:10px}} .step:first-of-type{{border-top:0;padding-top:0}}
      .step-id{{color:var(--teal);font:700 11px ui-monospace,monospace;padding-top:2px}} .step strong{{font-size:13px}}
      .step p{{margin:3px 0;color:var(--muted);font-size:12px}} .step p span{{display:inline-block;background:#e8f4f1;
        color:#08705f;border-radius:4px;padding:1px 6px;margin-right:5px;font-weight:800}} .step small{{color:#71847f}}
      .inputs{{display:grid;grid-template-columns:1fr 1fr;gap:9px}} .input-card{{border:1px solid var(--line);border-radius:6px;
        padding:11px}} .input-card code,.input-card strong,.input-card small{{display:block}} .input-card code{{color:var(--teal)}}
      .input-card strong{{margin-top:5px;font-size:12px}} .input-card small{{color:var(--muted)}} .rule{{border-top:1px solid var(--line);
        margin-top:17px;padding-top:15px}} dl{{display:grid;grid-template-columns:92px 1fr;gap:8px;margin:0}}
      dt{{color:var(--muted);font-size:11px}} dd{{margin:0;font-size:12px;font-weight:650;word-break:break-word}}
      .zero{{margin-top:17px;background:#eaf6f2;border-left:4px solid var(--teal);padding:13px 14px;border-radius:4px}}
      .zero strong{{display:block;color:#096e5d}} .zero small{{color:#536e67}} footer{{margin-top:15px;color:#748680;font-size:11px}}
    </style></head><body>
      <header><div class="mark">CR</div><div><h1>Capability Runtime</h1><p>Artifact inspector</p></div>
        <div class="valid">VALIDATED · schema {escape(artifact["schema_version"])}</div></header>
      <main><section class="hero"><div><span class="eyebrow">Compiled capability</span>
        <h2>{escape(artifact["name"])}</h2><p><code>{escape(artifact["capability_id"])}</code></p></div>
        <aside class="provenance"><strong>{escape(metadata["discovery_provider"])} · {escape(metadata["discovery_model"])}</strong>
          <small>{metadata["discovery_model_calls"]} discovery decisions · goal stored as SHA-256 only</small></aside></section>
      <div class="grid"><section class="panel"><h3>Deterministic action plan</h3>{steps}</section>
      <aside><section class="panel"><h3>Invocation contract</h3><div class="inputs">{input_cards}</div>
        <div class="rule"><h3>Target & policy</h3><dl><dt>Application</dt><dd>{escape(target_name)}</dd>
          <dt>Origin</dt><dd>{escape(origin)}</dd><dt>Actions</dt><dd>{escape(actions)}</dd>
          <dt>Risk ceiling</dt><dd>{escape(policy["maximum_risk"])}</dd><dt>Max steps</dt><dd>{policy["max_steps"]}</dd></dl></div>
        <div class="zero"><strong>Replay model calls: 0</strong><small>Runtime consumes only this validated artifact and invocation inputs.</small></div>
      </section></aside></div><footer>Rendered from {escape(artifact_path.as_posix())}; no raw model response or credential is stored.</footer>
      </main></body></html>"""

    screenshot_path.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1365, "height": 900})
        page.set_content(document, wait_until="domcontentloaded")
        page.screenshot(path=screenshot_path, full_page=True)
        browser.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("artifact", type=Path)
    parser.add_argument("screenshot", type=Path)
    args = parser.parse_args()
    render(args.artifact, args.screenshot)


if __name__ == "__main__":
    main()
