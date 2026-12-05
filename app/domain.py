import hashlib
import os
from pathlib import Path

TITLE = "Desk Runner"
TAGLINE = "在限定目录内执行可审计的电脑任务，交付实际文件与操作回执。"
KIND = "desktop_task"
FIELDS = [
    {"name": "task", "label": "任务名称", "type": "text", "required": True, "placeholder": "生成一份会议纪要"},
    {"name": "root", "label": "限定子目录", "type": "text", "required": True, "placeholder": "meeting-notes"},
    {"name": "steps", "label": "步骤（每行：write 文件名 | 内容 / list）", "type": "textarea", "required": True, "placeholder": "write notes.md | 会议纪要\nlist"},
]
ACTIONS = [{"value": "run", "label": "执行并生成回执"}]


def _base():
    return Path(os.environ.get("DESK_ROOT", "data/desk-root")).resolve()


def _safe(base, relative):
    target = (base / relative).resolve()
    if base != target and base not in target.parents:
        raise ValueError("路径越界")
    return target


def create(p, existing=None):
    root = str(p.get("root", "")).strip()
    if not root:
        raise ValueError("限定子目录不能为空")
    _safe(_base(), root)
    steps = []
    for line in str(p.get("steps", "")).splitlines():
        if not line.strip():
            continue
        if line.strip() == "list":
            steps.append({"op": "list"})
        elif line.lower().startswith("write "):
            name, _, content = line[6:].partition("|")
            if not name.strip():
                raise ValueError("write 步骤缺少文件名")
            steps.append({"op": "write", "name": name.strip(), "content": content.strip()})
        else:
            raise ValueError(f"不支持的步骤: {line}")
    if not steps:
        raise ValueError("至少需要一个步骤")
    return {"task": p.get("task", ""), "root": root, "steps": steps, "status": "pending", "summary": f"{p.get('task', '')}: {len(steps)} 步待执行"}


def act(record, action, form):
    if action != "run":
        raise ValueError("未知操作")
    base = _base()
    root = _safe(base, record["result"]["root"])
    root.mkdir(parents=True, exist_ok=True)
    receipt = []
    for step in record["result"]["steps"]:
        if step["op"] == "write":
            target = _safe(root, step["name"])
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(step["content"], encoding="utf-8")
            digest = hashlib.sha256(target.read_bytes()).hexdigest()
            receipt.append({"op": "write", "path": str(target.relative_to(base)), "sha256": digest})
        else:
            receipt.append({"op": "list", "files": sorted(str(p.relative_to(base)) for p in root.rglob("*") if p.is_file())})
    result = dict(record["result"])
    result["receipt"] = receipt
    result["status"] = "completed"
    result["summary"] = f"{result['task']}: 执行 {len(receipt)} 步"
    return result


def demo():
    created = create({"task": "生成会议纪要", "root": "demo", "steps": "write notes.md | 会议纪要\nlist"})
    return {"created": created, "action": act({"result": created}, "run", {})}
