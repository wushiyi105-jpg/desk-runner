"""Server-rendered multi-page workbench for Desk Runner."""

from __future__ import annotations

import html
import json
from typing import Any

from . import ai, domain


def esc(value: Any) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def badge(status: str) -> str:
    label = domain.STATUS_LABELS.get(status, status)
    return f'<span class="badge badge-{esc(status)}">{esc(label)}</span>'


def layout(title: str, body: str, active: str = "") -> str:
    nav = [
        ("/app", "工作台", "app"),
        ("/app/tasks", "任务", "tasks"),
        ("/app/tasks/new", "新建纪要", "new"),
        ("/app/ai", "AI 记录", "ai"),
        ("/app/settings/ai", "模型设置", "settings"),
        ("/help", "帮助", "help"),
    ]
    links = "".join(
        f'<a class="nav-link{" active" if key == active else ""}" href="{href}">{esc(label)}</a>'
        for href, label, key in nav
    )
    return f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)} · {esc(domain.TITLE)}</title>
<style>
:root{{--ink:#172033;--muted:#65758b;--line:#e3e9f2;--bg:#f4f7fb;--card:#fff;--blue:#2457d6;--blue-soft:#e8efff;--green:#147a55;--amber:#a15c00;--red:#b42318;--shadow:0 12px 30px #23375f12}}
*{{box-sizing:border-box}} body{{margin:0;font-family:Inter,"Segoe UI","PingFang SC","Microsoft YaHei",system-ui,sans-serif;background:var(--bg);color:var(--ink);line-height:1.55}}
a{{color:var(--blue)}} .skip{{position:absolute;left:-999px;top:8px;background:#fff;padding:8px 12px;z-index:10}} .skip:focus{{left:8px}}
.shell{{display:grid;grid-template-columns:220px minmax(0,1fr);min-height:100vh}}
.side{{background:#101a30;color:#dce6ff;padding:24px 18px;position:sticky;top:0;height:100vh}}
.brand{{font-weight:800;font-size:20px;letter-spacing:.2px}} .brand small{{display:block;color:#8fa4cc;font-weight:500;font-size:12px;margin-top:4px}}
.nav{{display:grid;gap:4px;margin-top:24px}} .nav-link{{color:#b9c8e8;text-decoration:none;padding:9px 11px;border-radius:8px;font-size:14px}}
.nav-link:hover,.nav-link.active{{background:#1c2b4d;color:#fff}} .side-foot{{position:absolute;bottom:18px;left:18px;right:18px;color:#7e91b6;font-size:11px}}
.main{{padding:28px clamp(16px,4vw,44px) 44px;min-width:0}} .top{{display:flex;justify-content:space-between;gap:16px;align-items:flex-start;margin-bottom:20px}}
h1{{font-size:clamp(24px,3vw,34px);line-height:1.2;margin:0 0 6px}} h2{{font-size:20px;margin:0 0 12px}} h3{{font-size:15px;margin:18px 0 8px}}
.muted{{color:var(--muted)}} .small{{font-size:12px}} .grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:14px}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:20px;box-shadow:var(--shadow);margin-bottom:16px}}
.metric{{font-size:30px;font-weight:800;line-height:1}} .metric-label{{color:var(--muted);font-size:12px;margin-top:6px}}
.btn{{display:inline-flex;align-items:center;justify-content:center;gap:6px;background:var(--blue);color:#fff;border:0;border-radius:9px;padding:9px 14px;font:inherit;font-weight:650;cursor:pointer;text-decoration:none}}
.btn:hover{{filter:brightness(.95)}} .btn.secondary{{background:#475569}} .btn.ghost{{background:#fff;color:var(--ink);border:1px solid var(--line)}} .btn.danger{{background:var(--red)}}
.btn:focus-visible,a:focus-visible,input:focus-visible,textarea:focus-visible,select:focus-visible{{outline:3px solid #8fb0ff;outline-offset:2px}}
label{{display:block;font-weight:650;margin:12px 0 0;font-size:14px}} input,textarea,select{{width:100%;margin-top:6px;padding:10px 11px;border:1px solid #cbd6e5;border-radius:9px;font:inherit;background:#fff}}
textarea{{resize:vertical}} .form-actions{{margin-top:16px;display:flex;gap:8px;flex-wrap:wrap}}
.badge{{display:inline-block;padding:3px 9px;border-radius:999px;font-size:12px;font-weight:700;background:#eef2f8;color:#475569;white-space:nowrap}}
.badge-generated{{background:#e8efff;color:#2457d6}} .badge-reviewed,.badge-completed,.badge-approved{{background:#e4f7ee;color:var(--green)}} .badge-needs_work{{background:#fff3d6;color:var(--amber)}} .badge-blocked,.badge-recovery_required{{background:#ffe7e4;color:var(--red)}} .badge-archived{{background:#eef2f8;color:#64748b}}
table{{width:100%;border-collapse:collapse}} th,td{{text-align:left;padding:10px 8px;border-bottom:1px solid var(--line);vertical-align:top}} th{{font-size:12px;color:var(--muted);font-weight:700}} .table-wrap{{overflow-x:auto}}
pre{{white-space:pre-wrap;word-break:break-word;background:#0f172a;color:#e2e8f0;padding:14px;border-radius:10px;overflow:auto;font-size:12px;line-height:1.5}}
.code{{font-family:ui-monospace,SFMono-Regular,Consolas,monospace}} .pill{{display:inline-block;padding:2px 8px;border-radius:999px;background:#eef2f8;font-size:11px;margin:2px 4px 2px 0}}
.kv{{display:grid;grid-template-columns:150px minmax(0,1fr);gap:6px 12px;font-size:14px}} .kv dt{{color:var(--muted)}} .kv dd{{margin:0;word-break:break-word}}
.split{{display:grid;grid-template-columns:minmax(0,1.6fr) minmax(280px,.9fr);gap:16px;align-items:start}}
.list{{display:grid;gap:8px}} .row{{display:flex;justify-content:space-between;gap:12px;align-items:center;padding:10px 0;border-bottom:1px solid var(--line)}} .row:last-child{{border-bottom:0}}
.hero{{background:linear-gradient(135deg,#101a30,#24458a);color:#fff;border-radius:22px;padding:clamp(24px,5vw,54px);box-shadow:0 18px 50px #17264a33}} .hero p{{color:#cdd9f4;max-width:680px}} .hero .btn{{margin-top:12px}}
.check{{display:flex;gap:9px;align-items:flex-start;padding:8px 0}} .dot{{width:9px;height:9px;border-radius:50%;background:var(--green);margin-top:7px;flex:0 0 auto}}
.empty{{color:var(--muted);padding:14px 0}} .flash{{padding:12px 14px;border-radius:10px;background:#fff3d6;color:#7a4700;margin-bottom:14px}}
@media(max-width:900px){{.shell{{grid-template-columns:1fr}} .side{{position:static;height:auto;padding:16px}} .nav{{grid-template-columns:repeat(3,minmax(0,1fr));display:grid}} .side-foot{{position:static;margin-top:12px}} .split{{grid-template-columns:1fr}}}}
@media(max-width:560px){{.main{{padding:18px 12px 32px}} .nav{{grid-template-columns:repeat(2,minmax(0,1fr))}} .top{{display:block}} .kv{{grid-template-columns:1fr}} table{{min-width:620px}}}}
</style></head>
<body><a class="skip" href="#main">跳到主要内容</a>
<div class="shell"><aside class="side"><div class="brand">Desk Runner<small>限定目录 · 纪要工作台</small></div><nav class="nav" aria-label="主导航">{links}</nav><div class="side-foot">本地单机工作台<br>v{esc(domain.VERSION)}</div></aside>
<main class="main" id="main"><div class="top"><div><h1>{esc(title)}</h1><div class="muted">{esc(domain.TAGLINE)}</div></div></div>{body}</main></div></body></html>'''


def status_badge(status: str) -> str:
    return badge(status)


def landing_page() -> str:
    body = '''
<div class="hero"><h2>会议纪要，先让模型写，程序只守边界。</h2>
<p>Desk Runner 在限定子目录内工作。模型生成纪要草稿、判断是否可用，程序校验路径，用户确认后才写盘。每次模型调用都要单独确认，失败不会静默换模型。</p>
<a class="btn" href="/app/tasks/new">新建纪要任务</a> <a class="btn ghost" href="/app">进入工作台</a></div>
<div class="grid" style="margin-top:16px">
<div class="card"><h3>限定目录</h3><p class="muted">只允许相对路径，越界直接拒绝；模型无法直接写文件。</p></div>
<div class="card"><h3>模型主路径</h3><p class="muted">没有模型生成和判断的纪要不能采用，规则不替代模型写正文。</p></div>
<div class="card"><h3>逐次确认</h3><p class="muted">每次外发前展示端点、模型、输入和输出上限；配置变化后确认作废。</p></div>
</div>'''
    return layout("在限定目录内生成会议纪要", body)


def metric(value: Any, label: str) -> str:
    return f'<div class="card"><div class="metric">{esc(value)}</div><div class="metric-label">{esc(label)}</div></div>'


def task_rows(records: list[dict[str, Any]]) -> str:
    if not records:
        return '<div class="empty">还没有任务。先新建一份会议纪要。</div>'
    rows = "".join(
        f'<tr><td><a href="/app/tasks/{esc(item["id"])}">{esc(item["result"].get("task", item["id"]))}</a></td>'
        f'<td>{status_badge(str(item["result"].get("status", "")))}</td>'
        f'<td class="code">{esc(item["result"].get("root", ""))}</td>'
        f'<td class="code">{esc(item["result"].get("filename", ""))}</td>'
        f'<td class="small muted">{esc(item["updated_at"])}</td></tr>'
        for item in records
    )
    return f'<div class="table-wrap"><table><thead><tr><th>任务</th><th>状态</th><th>限定目录</th><th>文件</th><th>更新时间</th></tr></thead><tbody>{rows}</tbody></table></div>'


def workbench_page(store) -> str:
    dashboard = store.dashboard()
    counts = dashboard["counts"]
    body = f'''
<div class="grid">{metric(dashboard["records"], "任务总数")}{metric(counts.get("completed", 0), "已写入")}{metric(sum(dashboard["runs"].values()), "模型运行")}{metric(dashboard["pending"].get("pending", 0), "待确认")}</div>
<div class="card"><div class="row"><div><h2>最近任务</h2><div class="muted small">模型生成、判断、采用和执行都在任务详情页完成。</div></div><a class="btn" href="/app/tasks/new">新建纪要</a></div>{task_rows(store.list(domain.KIND)[:8])}</div>
<div class="split"><div class="card"><h2>状态分布</h2><div class="list">{"".join(f'<div class="row"><span>{status_badge(k)}</span><strong>{v}</strong></div>' for k, v in sorted(counts.items())) or '<div class="empty">暂无任务</div>'}</div></div>
<div class="card"><h2>模型运行</h2><div class="list">{"".join(f'<div class="row"><span>{esc(k)}</span><strong>{v}</strong></div>' for k, v in sorted(dashboard["runs"].items())) or '<div class="empty">暂无运行</div>'}</div></div></div>'''
    return layout("工作台", body, "app")


def tasks_page(store) -> str:
    body = f'<div class="card"><div class="row"><div><h2>全部任务</h2><div class="muted small">共 {len(store.list(domain.KIND))} 条</div></div><a class="btn" href="/app/tasks/new">新建纪要</a></div>{task_rows(store.list(domain.KIND))}</div>'
    return layout("任务", body, "tasks")


def field_html(field: dict[str, Any]) -> str:
    name = esc(field["name"])
    label = esc(field["label"])
    required = " required" if field.get("required") else ""
    placeholder = esc(field.get("placeholder", ""))
    if field.get("type") == "textarea":
        control = f'<textarea id="{name}" name="{name}" rows="7" placeholder="{placeholder}"{required}></textarea>'
    else:
        control = f'<input id="{name}" name="{name}" type="text" placeholder="{placeholder}"{required}>'
    return f'<label for="{name}">{label}{control}</label>'


def new_page() -> str:
    fields = "".join(field_html(field) for field in domain.FIELDS)
    body = f'''<div class="card"><h2>新建会议纪要任务</h2><p class="muted">创建后只保存任务与会议原文，不写文件。下一步让模型生成纪要草稿。</p>
<form method="post" action="/app/tasks/new">{fields}<div class="form-actions"><button class="btn" type="submit">保存任务草稿</button><a class="btn ghost" href="/app/tasks">取消</a></div></form></div>'''
    return layout("新建纪要", body, "new")


def checks_html(result: dict[str, Any]) -> str:
    checks = result.get("checks") or []
    if not checks:
        return '<div class="empty">暂无检查项</div>'
    return "".join(
        f'<div class="check"><span class="dot" style="background:{"#147a55" if item.get("ok") else "#b42318"}"></span>'
        f'<div><strong>{esc(item.get("name"))}</strong><div class="muted small">{esc(item.get("detail"))}</div></div></div>'
        for item in checks
    )


def review_html(result: dict[str, Any]) -> str:
    review = result.get("review")
    if not review:
        return '<div class="empty">模型尚未判断。生成纪要后运行“判断纪要”。</div>'
    findings = "".join(f'<li>{esc(item.get("finding"))} <span class="pill">{esc(item.get("qid"))}</span></li>' for item in review.get("findings") or [])
    missing = "".join(f"<li>{esc(item)}</li>" for item in review.get("missing") or []) or "<li>无</li>"
    return f'''<dl class="kv"><dt>结论</dt><dd><strong>{esc(review.get("verdict"))}</strong></dd><dt>风险</dt><dd>{esc(review.get("risk"))}</dd><dt>置信度</dt><dd>{esc(review.get("confidence"))}</dd><dt>判断模型</dt><dd class="code">{esc(result.get("judged_by_model"))}</dd></dl>
<h3>发现</h3><ul>{findings or "<li>无</li>"}</ul><h3>缺失</h3><ul>{missing}</ul><h3>下一步</h3><p>{esc(review.get("next_action"))}</p>'''


def action_forms(record: dict[str, Any]) -> str:
    result = record["result"]
    status = result.get("status")
    forms = []
    if status == "reviewed":
        forms.append(
            f'<form method="post" action="/app/tasks/{esc(record["id"])}/act"><input type="hidden" name="action" value="approve"><button class="btn" type="submit">采用这份纪要</button></form>'
        )
    if status == "approved":
        forms.append(
            f'<form method="post" action="/app/tasks/{esc(record["id"])}/act"><input type="hidden" name="action" value="execute"><button class="btn" type="submit">写入限定目录</button></form>'
        )
    if status == "recovery_required":
        forms.append(
            f'<form method="post" action="/app/tasks/{esc(record["id"])}/recover"><button class="btn" type="submit">重试恢复旧文件</button></form>'
        )
    if status not in {"draft", "generated", "archived", "writing", "recovery_required"}:
        forms.append(
            f'<form method="post" action="/app/tasks/{esc(record["id"])}/act"><input type="hidden" name="action" value="archive"><button class="btn ghost" type="submit">归档</button></form>'
        )
    if not forms:
        return '<div class="empty">当前状态没有可执行动作。</div>'
    return '<div class="form-actions">' + "".join(forms) + "</div>"


def ai_forms(record: dict[str, Any]) -> str:
    result = record["result"]
    status = result.get("status")
    allowed = []
    if status in {"draft", "generated", "needs_work", "blocked"}:
        allowed.append(("generate", "生成纪要"))
    if status in {"generated", "needs_work"}:
        allowed.append(("judge", "判断纪要"))
    if status not in {"draft", "archived"}:
        allowed.append(("explain", "解释依据"))
    allowed.append(("observe", "观察目录"))
    forms = []
    for capability, label in allowed:
        extra = ""
        if capability == "observe":
            extra = '<input type="hidden" name="note" value="先列目录，再按需读取文件，最后结束">'
        forms.append(
            f'<form method="post" action="/app/tasks/{esc(record["id"])}/ai/{capability}">{extra}<button class="btn secondary" type="submit">{esc(label)}</button></form>'
        )
    return '<div class="form-actions">' + "".join(forms) + "</div>"


def detail_page(record: dict[str, Any], runs: list[dict[str, Any]], pendings: list[dict[str, Any]]) -> str:
    result = record["result"]
    content = result.get("draft_content") or ""
    draft = f'<pre>{esc(content)}</pre>' if content else '<div class="empty">尚未生成纪要正文。模型生成后才会出现草稿。</div>'
    receipt = result.get("receipt") or []
    receipt_html = f'<pre>{esc(json.dumps(receipt, ensure_ascii=False, indent=2))}</pre>' if receipt else '<div class="empty">尚未写入文件。</div>'
    write_error = str(result.get("write_error") or "")
    write_html = (
        f'<div class="card"><h3>写入状态</h3><p>{esc(write_error)}</p>'
        '<p class="small muted">恢复失败时不会显示“已回滚”；文件现场保留，任务保持待恢复状态。</p></div>'
        if write_error and result.get("status") in {"approved", "recovery_required", "writing"}
        else ""
    )
    runs_html = "".join(
        f'<div class="row"><div><a href="/app/ai/runs/{esc(run["id"])}">{esc(ai.CAP_LABELS.get(run["capability"], run["capability"]))}</a><div class="small muted">{esc(run["created_at"])} · {esc(run["model"])}</div></div><span class="badge">{esc(run["status"])}</span></div>'
        for run in runs[:8]
    ) or '<div class="empty">暂无模型运行</div>'
    pending_html = "".join(
        f'<div class="row"><div><a href="/app/ai/pending/{esc(p["id"])}">{esc(ai.CAP_LABELS.get(p["capability"], p["capability"]))}</a><div class="small muted">{esc(p["created_at"])}</div></div><span class="badge">{esc(p["status"])}</span></div>'
        for p in pendings
        if p["status"] == "pending"
    ) or '<div class="empty">没有待确认请求</div>'
    body = f'''
<div class="top"><div><h2>{esc(result.get("task"))}</h2><div class="muted small">记录 {esc(record["id"])} · 版本 {esc(record["version"])}</div></div><div>{status_badge(str(result.get("status")))} <a class="btn ghost" href="/app/tasks/{esc(record["id"])}/export">导出 JSON</a></div></div>
<div class="split"><div>
<div class="card"><h3>目录与文件</h3><dl class="kv"><dt>限定目录</dt><dd class="code">{esc(result.get("root"))}</dd><dt>纪要文件</dt><dd class="code">{esc(result.get("filename"))}</dd><dt>生成模型</dt><dd class="code">{esc(result.get("generated_by_model") or "尚未生成")}</dd><dt>判断模型</dt><dd class="code">{esc(result.get("judged_by_model") or "尚未判断")}</dd></dl></div>
<div class="card"><h3>模型生成的纪要草稿</h3>{draft}</div>
{write_html}
<div class="card"><h3>写入回执</h3>{receipt_html}</div>
<div class="card"><h3>模型运行</h3><div class="list">{runs_html}</div></div>
</div><div>
<div class="card"><h3>模型判断</h3>{review_html(result)}</div>
<div class="card"><h3>路径与内容检查</h3>{checks_html(result)}</div>
<div class="card"><h3>下一步动作</h3>{action_forms(record)}</div>
<div class="card"><h3>调用模型</h3><p class="muted small">所有调用都要在预览页再次确认；配置或记录变化会拒绝发送。</p>{ai_forms(record)}</div>
<div class="card"><h3>待确认</h3><div class="list">{pending_html}</div></div>
</div></div>'''
    return layout(str(result.get("task")), body, "tasks")


def ai_page(store) -> str:
    runs = store.list_runs()
    rows = "".join(
        f'<tr><td><a href="/app/ai/runs/{esc(run["id"])}">{esc(run["id"])}</a></td><td>{esc(ai.CAP_LABELS.get(run["capability"], run["capability"]))}</td>'
        f'<td>{esc(run["status"])}</td><td class="code">{esc(run["model"])}</td><td>{esc(run["latency_ms"])} ms</td><td class="small muted">{esc(run["created_at"])}</td></tr>'
        for run in runs
    ) or '<tr><td colspan="6" class="empty">暂无模型运行</td></tr>'
    pending = store.list_pending()
    pending_rows = "".join(
        f'<div class="row"><div><a href="/app/ai/pending/{esc(p["id"])}">{esc(ai.CAP_LABELS.get(p["capability"], p["capability"]))}</a><div class="small muted">{esc(p["created_at"])}</div></div><span class="badge">{esc(p["status"])}</span></div>'
        for p in pending
        if p["status"] == "pending"
    ) or '<div class="empty">没有待确认请求</div>'
    body = f'<div class="card"><h2>模型运行记录</h2><div class="table-wrap"><table><thead><tr><th>ID</th><th>能力</th><th>状态</th><th>模型</th><th>耗时</th><th>时间</th></tr></thead><tbody>{rows}</tbody></table></div></div><div class="card"><h2>待确认</h2><div class="list">{pending_rows}</div></div>'
    return layout("AI 记录", body, "ai")


def run_page(run: dict[str, Any], record: dict[str, Any] | None) -> str:
    output = json.dumps(run["output"], ensure_ascii=False, indent=2)
    record_link = f'<a href="/app/tasks/{esc(record["id"])}">{esc(record["result"].get("task"))}</a>' if record else "记录已删除"
    body = f'''<div class="card"><div class="row"><div><h2>{esc(ai.CAP_LABELS.get(run["capability"], run["capability"]))}</h2><div class="muted small">运行 {esc(run["id"])} · {esc(run["status"])}</div></div>{record_link}</div>
<dl class="kv"><dt>请求模型</dt><dd class="code">{esc(run["requested_model"])}</dd><dt>实际模型</dt><dd class="code">{esc(run["actual_model"])}</dd><dt>耗时</dt><dd>{esc(run["latency_ms"])} ms</dd><dt>Token</dt><dd>{esc(run["input_tokens"])} / {esc(run["output_tokens"])}</dd><dt>发送摘要</dt><dd class="code small">{esc(run["send_digest"])}</dd><dt>配置摘要</dt><dd class="code small">{esc(run["config_digest"])}</dd></dl></div>
<div class="card"><h3>模型输出</h3><pre>{esc(output)}</pre></div>'''
    return layout("运行详情", body, "ai")


def pending_page(pending: dict[str, Any], record: dict[str, Any]) -> str:
    preview = pending["preview"]
    body = f'''<div class="card"><div class="row"><div><h2>确认外发：{esc(preview.get("label"))}</h2><div class="muted small">任务 {esc(record["result"].get("task"))} · 第 {int(preview.get("step", 0)) + 1} 步</div></div>{status_badge(str(record["result"].get("status")))}</div>
<dl class="kv"><dt>端点</dt><dd class="code">{esc(preview.get("target", {}).get("base_url"))}</dd><dt>模型</dt><dd class="code">{esc(preview.get("target", {}).get("model"))}</dd><dt>输出上限</dt><dd>{esc(preview.get("max_output_tokens"))} tokens</dd><dt>超时</dt><dd>{esc(preview.get("timeout_seconds"))} 秒</dd><dt>输入字符</dt><dd>{esc(preview.get("input_chars"))}</dd></dl></div>
<div class="card"><h3>系统提示</h3><pre>{esc(preview.get("system"))}</pre><h3>用户输入</h3><pre>{esc(preview.get("user"))}</pre></div>
<div class="card"><form method="post" action="/app/ai/pending/{esc(pending["id"])}/confirm"><button class="btn" type="submit">确认并发送</button></form><form method="post" action="/app/ai/pending/{esc(pending["id"])}/cancel" style="margin-top:8px"><button class="btn ghost" type="submit">取消</button></form></div>'''
    return layout("确认模型请求", body, "ai")


def settings_page(settings: dict[str, Any]) -> str:
    mode = settings["mode"]
    body = f'''<div class="card"><h2>模型设置</h2><p class="muted">Key 使用 AES-GCM 加密保存，页面和导出都不会回显明文。每次调用仍需在预览页确认。</p>
<dl class="kv"><dt>当前模式</dt><dd>{esc(mode)}</dd><dt>Key 状态</dt><dd>{"已保存 · " + esc(settings["key_fingerprint"]) if settings.get("has_key") else "未保存"}</dd><dt>配置代际</dt><dd>{esc(settings["generation"])}</dd></dl>
<form method="post" action="/app/settings/ai">
<label for="mode">模式<select id="mode" name="mode"><option value="local"{" selected" if mode == "local" else ""}>local（只读规划）</option><option value="byok"{" selected" if mode == "byok" else ""}>byok（调用模型）</option></select></label>
<label for="base_url">兼容端点 base_url<input id="base_url" name="base_url" value="{esc(settings["base_url"])}" required></label>
<label for="model_name">模型名<input id="model_name" name="model_name" value="{esc(settings["model_name"])}" required></label>
<label for="timeout_seconds">超时秒<input id="timeout_seconds" name="timeout_seconds" value="{esc(settings["timeout_seconds"])}" required></label>
<label for="max_output_tokens">输出上限<input id="max_output_tokens" name="max_output_tokens" value="{esc(settings["max_output_tokens"])}" required></label>
<label for="daily_limit">每日调用上限<input id="daily_limit" name="daily_limit" value="{esc(settings["daily_limit"])}" required></label>
<label for="api_key">新的 API Key（留空保持不变）<input id="api_key" name="api_key" type="password" autocomplete="off" placeholder="sk-..."></label>
<label style="display:flex;gap:8px;align-items:center"><input type="checkbox" name="clear_key" value="1" style="width:auto">清除已保存 Key</label>
<div class="form-actions"><button class="btn" type="submit">保存设置</button></div></form></div>'''
    return layout("模型设置", body, "settings")


def help_page() -> str:
    body = '''<div class="card"><h2>使用顺序</h2><ol><li>新建任务：填写任务名、限定目录、纪要文件名和会议原文。</li><li>生成纪要：模型根据原文写 Markdown，程序只保存草稿，不写文件。</li><li>判断纪要：模型检查是否忠实、是否含议题/结论/行动项；只有 usable 才能采用。</li><li>采用：用户点击“采用这份纪要”。</li><li>写入：用户点击“写入限定目录”，程序再次校验路径并写盘，返回 SHA-256 回执。</li></ol></div>
<div class="card"><h2>边界</h2><ul><li>只允许限定目录内的相对路径，绝对路径和 ../ 越界都会拒绝。</li><li>模型不能直接写文件；写入只发生在用户确认后的程序执行。</li><li>BYOK Key 加密保存，不进入页面、导出或运行输出。</li><li>失败不会自动换模型或自动重试。</li></ul></div>'''
    return layout("帮助", body, "help")


def error_page(message: str) -> str:
    body = f'<div class="card"><h2>请求未完成</h2><p>{esc(message)}</p><a class="btn" href="/app">返回工作台</a></div>'
    return layout("请求未完成", body)
