"""Reusable premium UI components for the COE dashboard.

SVG factory floor visualizations, animated status indicators,
and professional card layouts.
"""
from __future__ import annotations
import re


def _clean_markup(markup: str) -> str:
    """Remove leading indentation from all lines to prevent markdown code-block parsing."""
    return "\n".join(line.strip() for line in markup.strip().splitlines())


def machine_svg(name: str, status: str = "ACTIVE", *,
                width: int = 120, height: int = 100,
                active_op: str | None = None,
                worker: str | None = None) -> str:
    """Render an animated SVG machine card.

    status: ACTIVE / OPERATIONAL | FAILED | MAINTENANCE
    """
    if status == "FAILED":
        fill = "#1a0a0a"
        stroke = "#f43f5e"
        glow = "rgba(244,63,94,0.4)"
        icon_color = "#f43f5e"
        pulse = '<animate attributeName="opacity" values="1;0.4;1" dur="1.5s" repeatCount="indefinite"/>'
        status_icon = "✕"
        status_label = "OFFLINE"
    elif status == "MAINTENANCE":
        fill = "#1a1500"
        stroke = "#f59e0b"
        glow = "rgba(245,158,11,0.3)"
        icon_color = "#f59e0b"
        pulse = '<animate attributeName="opacity" values="1;0.7;1" dur="2s" repeatCount="indefinite"/>'
        status_icon = "!"
        status_label = "MAINTENANCE"
    else:
        fill = "#0a1a0a"
        stroke = "#10b981"
        glow = "rgba(16,185,129,0.25)"
        icon_color = "#10b981"
        pulse = ""
        status_icon = "●"
        status_label = "RUNNING"

    worker_text = f'<text x="{width//2}" y="{height-8}" text-anchor="middle" fill="#94a3b8" font-size="9" font-family="Inter">Worker: {worker}</text>' if worker else ""
    op_text = f'<text x="{width//2}" y="{height-22}" text-anchor="middle" fill="#cbd5e1" font-size="9" font-family="Inter">{active_op}</text>' if active_op else ""

    gear_anim = ""
    if status in ("OPERATIONAL", "ACTIVE"):
        gear_anim = """<g transform="translate(60, 42)">
<animateTransform attributeName="transform" type="rotate" from="0 60 42" to="360 60 42" dur="4s" repeatCount="indefinite" additive="sum"/>
<circle cx="0" cy="0" r="12" fill="none" stroke="rgba(16,185,129,0.3)" stroke-width="1.5"/>
<circle cx="0" cy="-10" r="2" fill="rgba(16,185,129,0.5)"/>
<circle cx="8.66" cy="5" r="2" fill="rgba(16,185,129,0.5)"/>
<circle cx="-8.66" cy="5" r="2" fill="rgba(16,185,129,0.5)"/>
</g>"""

    svg = f"""<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg">
<defs>
<filter id="glow_{name}">
<feGaussianBlur stdDeviation="3" result="blur"/>
<feComposite in="SourceGraphic" in2="blur" operator="over"/>
</filter>
</defs>
<rect x="2" y="2" width="{width-4}" height="{height-4}" rx="12" ry="12"
fill="{fill}" stroke="{stroke}" stroke-width="1.5" filter="url(#glow_{name})"/>
<rect x="{width-38}" y="8" width="30" height="14" rx="4"
fill="{stroke}22" stroke="{stroke}" stroke-width="0.8"/>
<text x="{width-23}" y="18" text-anchor="middle" fill="{icon_color}"
font-size="8" font-weight="700" font-family="Inter">{status_label}</text>
<text x="14" y="22" fill="#e2e8f0" font-size="13" font-weight="700"
font-family="Inter">{name}</text>
{gear_anim}
<circle cx="14" cy="38" r="4" fill="{icon_color}">
{pulse}
</circle>
<text x="24" y="42" fill="{icon_color}" font-size="10" font-family="Inter">{status_icon}</text>
{op_text}
{worker_text}
</svg>"""
    return _clean_markup(svg)


def worker_svg(name: str, status: str = "AVAILABLE", role: str = "Operator", *,
               width: int = 90, height: int = 80) -> str:
    """Render an animated SVG worker card."""
    if status in ("UNAVAILABLE", "ABSENT"):
        fill = "#1a1500"
        stroke = "#f59e0b"
        icon_letter = "ABS"
        label = "ABSENT"
        label_color = "#f59e0b"
    elif status == "BLOCKED":
        fill = "#1a0a0a"
        stroke = "#f43f5e"
        icon_letter = "BLK"
        label = "BLOCKED"
        label_color = "#f43f5e"
    else:
        fill = "#0a1a0a"
        stroke = "#10b981"
        icon_letter = "ACT"
        label = "ACTIVE"
        label_color = "#10b981"

    svg = f"""<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg">
<rect x="2" y="2" width="{width-4}" height="{height-4}" rx="10" ry="10"
fill="{fill}" stroke="{stroke}" stroke-width="1"/>
<rect x="{width//2 - 16}" y="14" width="32" height="18" rx="4"
fill="{stroke}22" stroke="{stroke}" stroke-width="0.8"/>
<text x="{width//2}" y="27" text-anchor="middle" fill="{label_color}" font-size="9" font-weight="700" font-family="Inter">{icon_letter}</text>
<text x="{width//2}" y="48" text-anchor="middle" fill="#e2e8f0"
font-size="11" font-weight="600" font-family="Inter">{name}</text>
<text x="{width//2}" y="63" text-anchor="middle" fill="{label_color}"
font-size="9" font-weight="500" font-family="Inter">{label}</text>
</svg>"""
    return _clean_markup(svg)


def pipeline_step_svg(steps: list[dict], *, width: int = 900) -> str:
    """Render horizontal pipeline visualization as SVG.

    steps: [{name, icon, status: pending|active|completed|failed}]
    """
    n = len(steps)
    step_w = min(width // n, 100)
    total_w = step_w * n + 20
    h = 80

    parts = [f'<svg width="{total_w}" height="{h}" viewBox="0 0 {total_w} {h}" xmlns="http://www.w3.org/2000/svg">']

    for i, step in enumerate(steps):
        x = 10 + i * step_w
        cx = x + step_w // 2

        status = step.get("status", "pending")
        if status == "completed":
            circle_fill = "rgba(16,185,129,0.2)"
            stroke = "#10b981"
            icon_badge = "✓"
            badge_color = "#10b981"
        elif status == "active":
            circle_fill = "rgba(99,102,241,0.25)"
            stroke = "#6366f1"
            icon_badge = "●"
            badge_color = "#6366f1"
        elif status == "failed":
            circle_fill = "rgba(244,63,94,0.2)"
            stroke = "#f43f5e"
            icon_badge = "✕"
            badge_color = "#f43f5e"
        else:
            circle_fill = "rgba(255,255,255,0.03)"
            stroke = "rgba(255,255,255,0.15)"
            icon_badge = "○"
            badge_color = "#64748b"

        if i < n - 1:
            line_stroke = "#10b981" if status == "completed" else "rgba(255,255,255,0.1)"
            parts.append(
                f'<line x1="{cx+18}" y1="32" x2="{cx+step_w-18}" y2="32" '
                f'stroke="{line_stroke}" stroke-width="2" stroke-dasharray="{"none" if status=="completed" else "3,3"}"/>'
            )

        step_icon = step.get("icon", "")
        # fallback to number or status icon if empty or emoji
        display_label = step_icon if step_icon and not any(ord(c) > 127 for c in step_icon) else str(i+1)

        parts.append(f"""<g>
<circle cx="{cx}" cy="32" r="18" fill="{circle_fill}" stroke="{stroke}" stroke-width="1.5"/>
<text x="{cx}" y="36" text-anchor="middle" fill="{stroke}" font-size="11" font-weight="700" font-family="Inter">{display_label}</text>
<text x="{cx}" y="62" text-anchor="middle" fill="#94a3b8" font-size="9"
font-family="Inter" font-weight="500">{step.get("name", "")[:10]}</text>
</g>""")

    parts.append('</svg>')
    return _clean_markup("".join(parts))


def disruption_alert_html(title: str, message: str, severity: str = "HIGH",
                          *, resource_type: str = "MACHINE",
                          resource_name: str = "") -> str:
    """Render a professional disruption alert card."""
    if severity == "HIGH":
        border_color = "rgba(244,63,94,0.5)"
        bg_color = "rgba(244,63,94,0.08)"
        badge_bg = "#f43f5e"
        badge_text = "CRITICAL"
    elif severity == "MEDIUM":
        border_color = "rgba(245,158,11,0.5)"
        bg_color = "rgba(245,158,11,0.08)"
        badge_bg = "#f59e0b"
        badge_text = "WARNING"
    else:
        border_color = "rgba(34,211,238,0.4)"
        bg_color = "rgba(34,211,238,0.06)"
        badge_bg = "#22d3ee"
        badge_text = "INFO"

    html = f"""<div style="background: {bg_color}; border: 1px solid {border_color};
border-radius: 12px; padding: 1rem 1.2rem; margin-bottom: 1rem;
display: flex; align-items: flex-start; gap: 1rem;">
<div style="flex: 1;">
<div style="display: flex; align-items: center; gap: 0.5rem; margin-bottom: 0.3rem;">
<span style="font-weight: 700; color: #e2e8f0; font-size: 0.95rem;">{title}</span>
<span style="background: {badge_bg}; color: #0a0e27; font-size: 0.65rem;
font-weight: 800; padding: 2px 7px; border-radius: 4px;
letter-spacing: 0.05em; text-transform: uppercase;">
{badge_text}
</span>
{f'<span style="color: #94a3b8; font-size: 0.8rem;">[{resource_type}: {resource_name}]</span>' if resource_name else ''}
</div>
<div style="color: #94a3b8; font-size: 0.85rem; line-height: 1.4;">
{message}
</div>
</div>
</div>"""
    return _clean_markup(html)


def schedule_comparison_header(
    before_makespan: int | dict | None = None,
    after_makespan: int | dict | None = None,
    before_tardiness: int | None = None,
    after_tardiness: int | None = None,
    before_version: int | None = None,
    after_version: int | None = None,
) -> str:
    """Render a side-by-side Before/After schedule comparison header."""
    if isinstance(before_makespan, dict):
        d_before = before_makespan
        d_after = after_makespan if isinstance(after_makespan, dict) else {}
        b_mk = d_before.get("makespan")
        a_mk = d_after.get("makespan")
        b_td = d_before.get("total_tardiness", d_before.get("tardiness"))
        a_td = d_after.get("total_tardiness", d_after.get("tardiness"))
        b_ver = d_before.get("version_number", d_before.get("version"))
        a_ver = d_after.get("version_number", d_after.get("version"))
    else:
        b_mk = before_makespan
        a_mk = after_makespan
        b_td = before_tardiness
        a_td = after_tardiness
        b_ver = before_version
        a_ver = after_version

    mk_delta = ""
    if b_mk is not None and a_mk is not None:
        diff = a_mk - b_mk
        color = "#f43f5e" if diff > 0 else "#10b981" if diff < 0 else "#94a3b8"
        sign = "+" if diff > 0 else ""
        mk_delta = f'<span style="color: {color}; font-size: 0.85rem; font-weight: 600;">({sign}{diff}m)</span>'

    td_delta = ""
    if b_td is not None and a_td is not None:
        diff = a_td - b_td
        color = "#f43f5e" if diff > 0 else "#10b981" if diff < 0 else "#94a3b8"
        sign = "+" if diff > 0 else ""
        td_delta = f'<span style="color: {color}; font-size: 0.85rem; font-weight: 600;">({sign}{diff}m)</span>'

    v_before = f"v{b_ver}" if b_ver else "Baseline"
    v_after = f"v{a_ver}" if a_ver else "Recovered"

    html = f"""<div style="background: rgba(17,22,56,0.7); border: 1px solid rgba(99,130,255,0.2);
border-radius: 12px; padding: 1.2rem; margin-bottom: 1.2rem;">
<div style="display: grid; grid-template-columns: 1fr auto 1fr; gap: 1rem; align-items: center;">
<div style="text-align: center; padding: 0.5rem; background: rgba(255,255,255,0.02); border-radius: 8px;">
<div style="color: #64748b; font-size: 0.75rem; text-transform: uppercase; letter-spacing: 0.08em;">
{v_before}
</div>
<div style="color: #e2e8f0; font-size: 1.8rem; font-weight: 700; margin-top: 0.2rem;">
{b_mk or '—'} <span style="font-size: 0.9rem; color: #94a3b8;">min</span>
</div>
{f'<div style="color: #94a3b8; font-size: 0.8rem;">Tardiness: {b_td}m</div>' if b_td is not None else ''}
</div>
<div style="text-align: center;">
<div style="color: #6366f1; font-size: 1.5rem; font-weight: 700;">→</div>
<div style="color: #94a3b8; font-size: 0.75rem;">RECOVERY</div>
</div>
<div style="text-align: center; padding: 0.5rem; background: rgba(99,102,241,0.08);
border: 1px solid rgba(99,102,241,0.2); border-radius: 8px;">
<div style="color: #22d3ee; font-size: 0.75rem; text-transform: uppercase; letter-spacing: 0.08em;">
{v_after}
</div>
<div style="color: #e2e8f0; font-size: 1.8rem; font-weight: 700; margin-top: 0.2rem;">
{a_mk or '—'} <span style="font-size: 0.9rem; color: #94a3b8;">min</span> {mk_delta}
</div>
{f'<div style="color: #94a3b8; font-size: 0.8rem;">Tardiness: {a_td}m {td_delta}</div>' if a_td is not None else ''}
</div>
</div>
</div>"""
    return _clean_markup(html)


def quantum_circuit_svg(p: int = 2, n_qubits: int = 4, *, width: int = 700) -> str:
    """Render a stylized QAOA circuit diagram in SVG."""
    qubit_h = 36
    h = (n_qubits + 1) * qubit_h + 30
    w = max(width, 600)

    parts = [f'<svg width="{w}" height="{h}" viewBox="0 0 {w} {h}" xmlns="http://www.w3.org/2000/svg">']
    parts.append('<defs>')
    parts.append("""<linearGradient id="q_grad" x1="0%" y1="0%" x2="100%" y2="100%">
<stop offset="0%" stop-color="#6366f1"/>
<stop offset="100%" stop-color="#22d3ee"/>
</linearGradient>""")
    parts.append('</defs>')

    for i in range(n_qubits):
        y = 30 + i * qubit_h
        parts.append(f'<text x="20" y="{y+5}" fill="#94a3b8" font-size="11" font-family="JetBrains Mono">|0⟩ q_{i}</text>')
        parts.append(f'<line x1="75" y1="{y}" x2="{w-40}" y2="{y}" stroke="rgba(255,255,255,0.15)" stroke-width="1.5"/>')
        parts.append(f'<rect x="90" y="{y-12}" width="24" height="24" rx="4" fill="rgba(99,102,241,0.3)" stroke="#6366f1" stroke-width="1"/>')
        parts.append(f'<text x="102" y="{y+4}" text-anchor="middle" fill="#e2e8f0" font-size="10" font-weight="600" font-family="Inter">H</text>')

    layer_w = (w - 200) // max(p, 1)

    for layer in range(p):
        lx = 140 + layer * layer_w
        parts.append(f"""<rect x="{lx}" y="18" width="{layer_w*0.55:.0f}" height="{n_qubits*qubit_h-6}" rx="8"
fill="rgba(34,211,238,0.1)" stroke="#22d3ee" stroke-width="1" stroke-dasharray="2,2"/>
<text x="{lx + layer_w*0.275:.0f}" y="{h-15}" text-anchor="middle" fill="#22d3ee"
font-size="9" font-family="Inter">e^{{-iγ_{layer+1} C}}</text>""")

        mx = lx + layer_w * 0.6
        parts.append(f"""<rect x="{mx:.0f}" y="18" width="{layer_w*0.35:.0f}" height="{n_qubits*qubit_h-6}" rx="8"
fill="rgba(139,92,246,0.1)" stroke="#8b5cf6" stroke-width="1" stroke-dasharray="2,2"/>
<text x="{mx + layer_w*0.175:.0f}" y="{h-15}" text-anchor="middle" fill="#8b5cf6"
font-size="9" font-family="Inter">e^{{-iβ_{layer+1} B}}</text>""")

    for i in range(n_qubits):
        y = 30 + i * qubit_h
        parts.append(f"""<rect x="{w-55}" y="{y-10}" width="20" height="20" rx="3"
fill="rgba(245,158,11,0.2)" stroke="#f59e0b" stroke-width="1"/>
<text x="{w-45}" y="{y+4}" text-anchor="middle" fill="#f59e0b" font-size="9" font-weight="700">M</text>""")

    parts.append('</svg>')
    return _clean_markup("".join(parts))
