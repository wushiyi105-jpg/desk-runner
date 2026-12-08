"""HTTP workbench for Desk Runner."""

from __future__ import annotations

import argparse
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import ai, domain, ui
from .store import BudgetError, ConflictError, Store

STORE: Store | None = None


def _json_bytes(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    server_version = f"DeskRunner/{domain.VERSION}"

    def _send(self, code: int, body: str, content_type: str = "text/html; charset=utf-8") -> None:
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json(self, code: int, value) -> None:
        data = _json_bytes(value)
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _redirect(self, location: str) -> None:
        self.send_response(303)
        self.send_header("Location", location)
        self.end_headers()

    def _read_form(self) -> dict[str, str]:
        length = min(int(self.headers.get("Content-Length", "0")), 1_000_000)
        raw = self.rfile.read(length).decode("utf-8")
        return {key: values[-1] for key, values in parse_qs(raw, keep_blank_values=True).items()}

    def do_GET(self) -> None:
        assert STORE is not None
        path = urlparse(self.path).path
        if path == "/api/health":
            return self._json(200, {"ok": True, "version": domain.VERSION})
        if path == "/api/records":
            return self._json(200, STORE.list(domain.KIND))
        if path == "/":
            return self._send(200, ui.landing_page())
        if path == "/app":
            return self._send(200, ui.workbench_page(STORE))
        if path == "/app/tasks":
            return self._send(200, ui.tasks_page(STORE))
        if path == "/app/tasks/new":
            return self._send(200, ui.new_page())
        if path == "/app/ai":
            return self._send(200, ui.ai_page(STORE))
        if path == "/app/settings/ai":
            return self._send(200, ui.settings_page(STORE.settings()))
        if path == "/help":
            return self._send(200, ui.help_page())
        match = re.fullmatch(r"/app/tasks/([a-f0-9]+)/export", path)
        if match:
            record = STORE.get(match.group(1))
            if not record:
                return self._send(404, ui.error_page("任务不存在"))
            runs = STORE.list_runs(record["id"])
            payload = {
                "version": domain.VERSION,
                "record": record,
                "runs": runs,
                "boundary": domain.model_provenance(runs),
            }
            data = _json_bytes(payload)
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{record["id"]}.json"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            return self.wfile.write(data)
        match = re.fullmatch(r"/app/tasks/([a-f0-9]+)", path)
        if match:
            record = STORE.get(match.group(1))
            if record:
                runs = STORE.list_runs(record["id"])
                return self._send(200, ui.detail_page(record, runs, STORE.list_pending(record["id"])))
            return self._send(404, ui.error_page("任务不存在"))
        match = re.fullmatch(r"/app/ai/runs/([a-f0-9]+)", path)
        if match:
            run = STORE.get_run(match.group(1))
            if run:
                return self._send(200, ui.run_page(run, STORE.get(run["record_id"])))
            return self._send(404, ui.error_page("运行不存在"))
        match = re.fullmatch(r"/app/ai/pending/([a-f0-9]+)", path)
        if match:
            pending = STORE.get_pending(match.group(1))
            if pending:
                record = STORE.get(pending["record_id"])
                if record:
                    return self._send(200, ui.pending_page(pending, record))
            return self._send(404, ui.error_page("待确认请求不存在"))
        return self._send(404, ui.error_page("页面不存在"))

    def do_POST(self) -> None:
        assert STORE is not None
        path = urlparse(self.path).path
        form = self._read_form()
        try:
            if path == "/app/tasks/new":
                result = domain.create(form, existing=STORE.list(domain.KIND))
                record = STORE.save(domain.KIND, form, result)
                return self._redirect(f"/app/tasks/{record['id']}")
            match = re.fullmatch(r"/app/tasks/([a-f0-9]+)/act", path)
            if match:
                record = STORE.get(match.group(1))
                if not record:
                    raise ValueError("任务不存在")
                action = form.get("action", "")
                if action == "execute":
                    completed = domain.execute(STORE, record, expected_version=record["version"])
                    return self._redirect(f"/app/tasks/{completed['id']}")
                result = domain.act(record, action, form)
                STORE.update_result(record["id"], result, expected_version=record["version"])
                return self._redirect(f"/app/tasks/{record['id']}")
            match = re.fullmatch(r"/app/tasks/([a-f0-9]+)/recover", path)
            if match:
                record = STORE.get(match.group(1))
                if not record:
                    raise ValueError("任务不存在")
                domain.recover_executions(STORE)
                return self._redirect(f"/app/tasks/{record['id']}")
            match = re.fullmatch(r"/app/tasks/([a-f0-9]+)/ai/(judge|explain|generate|observe)", path)
            if match:
                record = STORE.get(match.group(1))
                if not record:
                    raise ValueError("任务不存在")
                payload = {"note": form.get("note", "")} if form.get("note") else {}
                pending = ai.preview(STORE, record, match.group(2), payload)["pending"]
                return self._redirect(f"/app/ai/pending/{pending['id']}")
            match = re.fullmatch(r"/app/ai/pending/([a-f0-9]+)/confirm", path)
            if match:
                pending = STORE.get_pending(match.group(1))
                if not pending:
                    raise ValueError("待确认请求不存在")
                record = STORE.get(pending["record_id"])
                if not record:
                    raise ValueError("任务不存在")
                outcome = ai.confirm(STORE, pending["id"], record)
                if outcome["kind"] == "run":
                    return self._redirect(f"/app/ai/runs/{outcome['run']['id']}")
                return self._redirect(f"/app/ai/pending/{outcome['pending']['id']}")
            match = re.fullmatch(r"/app/ai/pending/([a-f0-9]+)/cancel", path)
            if match:
                STORE.cancel_pending(match.group(1))
                pending = STORE.get_pending(match.group(1))
                return self._redirect(f"/app/tasks/{pending['record_id']}" if pending else "/app/ai")
            if path == "/app/settings/ai":
                if form.get("clear_key") == "1":
                    STORE.clear_api_key()
                STORE.save_settings(form, api_key=form.get("api_key"))
                return self._redirect("/app/settings/ai")
        except (ai.AIError, BudgetError) as exc:
            return self._send(400, ui.error_page(str(exc)))
        except ConflictError as exc:
            return self._send(409, ui.error_page(str(exc)))
        except ValueError as exc:
            return self._send(400, ui.error_page(str(exc)))
        return self._send(404, ui.error_page("路径不存在"))

    def log_message(self, fmt, *args):
        return


def make_server(host: str = "127.0.0.1", port: int = 0, db: str | None = None) -> ThreadingHTTPServer:
    global STORE
    STORE = Store(db)
    return ThreadingHTTPServer((host, port), Handler)


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=domain.TITLE)
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--db", default=None)
    args = parser.parse_args(argv)
    server = make_server(port=args.port, db=args.db)
    print(f"{domain.TITLE} running at http://127.0.0.1:{server.server_address[1]}")
    server.serve_forever()


if __name__ == "__main__":
    main()
