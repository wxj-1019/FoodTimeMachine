#!/usr/bin/env python3
"""RunningHub image-generation MCP server.

Stdio JSON-RPC MCP server using only the Python standard library.
The API key is read from RUNNINGHUB_API_KEY or the Windows user environment.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

SERVER_NAME = "runninghub-image"
SERVER_VERSION = "0.1.0"
DEFAULT_HOST = "https://www.runninghub.ai"
MODELS = {
    "qwen-image-3.0": {
        "label": "Qwen Image 3.0",
        "endpoint": "/openapi/v2/alibaba/qwen-image-3.0/text-to-image",
        "description": "Chinese/English text-to-image, supports negative prompt and up to 6 images per task.",
    },
    "seedream-v5-pro": {
        "label": "Seedream V5 Pro",
        "endpoint": "/openapi/v2/seedream-v5-pro/text-to-image",
        "description": "High-detail text-to-image with 1K/2K resolution presets.",
    },
}


class ToolError(RuntimeError):
    pass


def log(message: str) -> None:
    print(f"[runninghub-image] {message}", file=sys.stderr, flush=True)


def get_api_key() -> str:
    key = (os.environ.get("RUNNINGHUB_API_KEY") or "").strip()
    if key:
        return key
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as registry_key:
                key = str(winreg.QueryValueEx(registry_key, "RUNNINGHUB_API_KEY")[0]).strip()
        except OSError:
            key = ""
    if not key:
        raise ToolError(
            "未配置 RUNNINGHUB_API_KEY。请在 PowerShell 中运行 "
            "[Environment]::SetEnvironmentVariable('RUNNINGHUB_API_KEY','你的密钥','User')，"
            "然后重启 ZCode。"
        )
    return key


def api_host() -> str:
    return (os.environ.get("RUNNINGHUB_API_HOST") or DEFAULT_HOST).rstrip("/")


def api_request(path: str, payload: dict) -> dict:
    request = urllib.request.Request(
        api_host() + path,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {get_api_key()}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": f"zcode-runninghub-mcp/{SERVER_VERSION}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            body = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:2000]
        raise ToolError(f"RunningHub HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise ToolError(f"无法连接 RunningHub: {exc.reason}") from exc
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ToolError(f"RunningHub 返回了非 JSON 内容: {body[:500]}") from exc
    if not isinstance(data, dict):
        raise ToolError(f"RunningHub 返回格式异常: {body[:500]}")
    return data


def submit_task(args: dict) -> dict:
    model = args.get("model") or "qwen-image-3.0"
    if model not in MODELS:
        raise ToolError(f"不支持的 model: {model}")
    prompt = str(args.get("prompt") or "").strip()
    if not prompt:
        raise ToolError("prompt 不能为空")
    width = int(args.get("width") or 1280)
    height = int(args.get("height") or 720)
    if not (256 <= width <= 4096 and 256 <= height <= 4096):
        raise ToolError("width/height 必须在 256 到 4096 之间")
    count = int(args.get("count") or 1)

    if model == "qwen-image-3.0":
        if not 1 <= count <= 6:
            raise ToolError("qwen-image-3.0 的 count 必须在 1 到 6 之间")
        payload = {
            "prompt": prompt,
            "size": f"{width}*{height}",
            "imageNum": str(count),
            "promptExtend": bool(args.get("prompt_extend", True)),
            "promptExtendMode": "direct",
            "enableThinking": bool(args.get("enable_thinking", True)),
        }
        negative = str(args.get("negative_prompt") or "").strip()
        if negative:
            payload["negativePrompt"] = negative
        if args.get("seed") is not None:
            payload["seed"] = int(args["seed"])
    else:
        if count != 1:
            raise ToolError("seedream-v5-pro 每次任务只生成 1 张图片；请设置 count=1")
        payload = {
            "prompt": prompt,
            "width": width,
            "height": height,
            "resolution": str(args.get("resolution") or "2k"),
            "outputFormat": str(args.get("output_format") or "png"),
        }
        if payload["resolution"] not in ("1k", "2k"):
            raise ToolError("resolution 必须是 1k 或 2k")
        if payload["outputFormat"] not in ("png", "jpeg"):
            raise ToolError("output_format 必须是 png 或 jpeg")

    result = api_request(MODELS[model]["endpoint"], payload)
    task_id = result.get("taskId") or (result.get("data") or {}).get("taskId")
    if not task_id:
        raise ToolError(f"提交任务未返回 taskId: {json.dumps(result, ensure_ascii=False)[:1500]}")
    return {"taskId": str(task_id), "submitStatus": result.get("status") or "QUEUED", "raw": result}


def query_task(task_id: str) -> dict:
    return api_request("/openapi/v2/query", {"taskId": str(task_id)})


def wait_for_task(task_id: str, timeout_seconds: int) -> dict:
    deadline = time.monotonic() + max(5, min(int(timeout_seconds), 600))
    delay = 2.0
    while True:
        result = query_task(task_id)
        status = str(result.get("status") or "").upper()
        if status in ("SUCCESS", "FAILED"):
            return result
        if time.monotonic() >= deadline:
            return {
                "taskId": task_id,
                "status": status or "UNKNOWN",
                "timeout": True,
                "errorMessage": f"等待超时；可稍后调用 check_task(task_id='{task_id}') 继续查询。",
            }
        time.sleep(delay)
        delay = min(delay + 1, 5)


def safe_extension(value: str) -> str:
    extension = str(value or "png").lower().lstrip(".")
    if extension == "jpeg":
        return "jpg"
    if extension not in ("png", "jpg", "webp"):
        return "png"
    return extension


def resolve_output_dir(raw: Any) -> Path:
    if raw:
        output = Path(str(raw)).expanduser()
        if not output.is_absolute():
            output = Path.cwd() / output
    else:
        configured = os.environ.get("RUNNINGHUB_OUTPUT_DIR")
        output = Path(configured).expanduser() if configured else Path.cwd() / "output" / "runninghub"
    output.mkdir(parents=True, exist_ok=True)
    return output.resolve()


def download_results(task: dict, task_id: str, output_dir: Path) -> list[dict]:
    downloaded = []
    for index, item in enumerate(task.get("results") or []):
        url = item.get("url") if isinstance(item, dict) else None
        if not url:
            continue
        extension = safe_extension(item.get("outputType") or Path(urllib.parse.urlparse(url).path).suffix)
        target = output_dir / f"runninghub-{task_id}-{index + 1}.{extension}"
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                data = response.read()
            target.write_bytes(data)
        except Exception as exc:
            raise ToolError(f"图片下载失败 {url}: {exc}") from exc
        downloaded.append({
            "url": url,
            "path": str(target),
            "bytes": len(data),
            "output_type": item.get("outputType"),
        })
    return downloaded


def finish_task(task_id: str, args: dict) -> dict:
    if bool(args.get("wait", True)):
        result = wait_for_task(task_id, int(args.get("timeout_seconds") or 180))
    else:
        result = query_task(task_id)
    status = str(result.get("status") or "").upper()
    response = {
        "taskId": str(task_id),
        "status": status,
        "errorCode": result.get("errorCode"),
        "errorMessage": result.get("errorMessage"),
        "results": result.get("results"),
        "usage": result.get("usage"),
        "timeout": bool(result.get("timeout")),
    }
    if status == "SUCCESS" and bool(args.get("download", True)):
        output_dir = resolve_output_dir(args.get("output_dir"))
        response["downloaded"] = download_results(result, str(task_id), output_dir)
        response["output_dir"] = str(output_dir)
    if status == "FAILED":
        raise ToolError(json.dumps(response, ensure_ascii=False))
    return response


TOOLS = [
    {
        "name": "generate_image",
        "description": "使用 RunningHub 提交文生图任务；默认等待完成并下载图片到本地。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "完整图片提示词。"},
                "model": {"type": "string", "enum": list(MODELS), "default": "qwen-image-3.0"},
                "width": {"type": "integer", "minimum": 256, "maximum": 4096, "default": 1280},
                "height": {"type": "integer", "minimum": 256, "maximum": 4096, "default": 720},
                "count": {"type": "integer", "minimum": 1, "maximum": 6, "default": 1},
                "negative_prompt": {"type": "string", "description": "qwen-image-3.0 的反向提示词。"},
                "seed": {"type": "integer"},
                "prompt_extend": {"type": "boolean", "default": True},
                "enable_thinking": {"type": "boolean", "default": True},
                "resolution": {"type": "string", "enum": ["1k", "2k"], "description": "seedream-v5-pro 的分辨率。"},
                "output_format": {"type": "string", "enum": ["png", "jpeg"], "description": "seedream-v5-pro 输出格式。"},
                "wait": {"type": "boolean", "default": True},
                "timeout_seconds": {"type": "integer", "minimum": 5, "maximum": 600, "default": 180},
                "download": {"type": "boolean", "default": True},
                "output_dir": {"type": "string", "description": "绝对路径或相对当前工作目录的输出目录。"},
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "check_task",
        "description": "查询已有 RunningHub 任务，可选择等待完成并下载结果。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "RunningHub taskId。"},
                "wait": {"type": "boolean", "default": True},
                "timeout_seconds": {"type": "integer", "minimum": 5, "maximum": 600, "default": 180},
                "download": {"type": "boolean", "default": True},
                "output_dir": {"type": "string"},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "list_models",
        "description": "列出此 MCP 内置的 RunningHub 文生图模型和默认参数。",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def call_tool(name: str, args: dict) -> dict:
    if name == "generate_image":
        submitted = submit_task(args)
        response = finish_task(submitted["taskId"], args)
        response["model"] = args.get("model") or "qwen-image-3.0"
        response["submitStatus"] = submitted["submitStatus"]
        return response
    if name == "check_task":
        return finish_task(str(args.get("task_id") or "").strip(), args)
    if name == "list_models":
        return {"default": "qwen-image-3.0", "models": MODELS}
    raise ToolError(f"未知工具: {name}")


def send(message: dict) -> None:
    sys.stdout.write(json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def respond(message_id: Any, result: dict) -> None:
    send({"jsonrpc": "2.0", "id": message_id, "result": result})


def respond_error(message_id: Any, code: int, message: str) -> None:
    send({"jsonrpc": "2.0", "id": message_id, "error": {"code": code, "message": message}})


def handle(message: dict) -> None:
    method = message.get("method")
    message_id = message.get("id")
    params = message.get("params") or {}
    if method == "initialize":
        respond(message_id, {
            "protocolVersion": params.get("protocolVersion") or "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        })
        return
    if method in ("notifications/initialized", "notifications/cancelled"):
        return
    if method == "ping":
        respond(message_id, {})
        return
    if method == "tools/list":
        respond(message_id, {"tools": TOOLS})
        return
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        try:
            result = call_tool(name, arguments)
            respond(message_id, {
                "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=2)}],
                "isError": False,
            })
        except ToolError as exc:
            respond(message_id, {"content": [{"type": "text", "text": str(exc)}], "isError": True})
        except Exception as exc:
            log(f"tool failed: {type(exc).__name__}: {exc}")
            respond(message_id, {
                "content": [{"type": "text", "text": f"RunningHub 工具异常: {type(exc).__name__}: {exc}"}],
                "isError": True,
            })
        return
    if message_id is not None:
        respond_error(message_id, -32601, f"Method not found: {method}")


def main() -> int:
    log(f"ready (host={api_host()}, models={','.join(MODELS)})")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            log(f"invalid JSON input: {exc}")
            continue
        if isinstance(message, dict):
            handle(message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
