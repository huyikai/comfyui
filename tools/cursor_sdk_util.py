"""Cursor SDK helpers shared by qc_agent and source_agent.

同步 API 在 Windows 上有 select() 管道 bug，调用方必须走 AsyncClient。
内容安全拒图是确定性的，换模型才有用，重试同一模型没用。
"""

from __future__ import annotations

import asyncio
import re
import subprocess
import sys
from pathlib import Path

RETRIES = 3
_NO_WINDOW = 0x08000000
_NEW_CONSOLE = 0x00000010
_hidden = False


def _rewrite_bridge_cmd(args):
    """`.cmd` 会再拉起 node.exe；CREATE_NO_WINDOW 不传给孙子，黑框还是会弹。直接起 node。"""
    if not args or isinstance(args, (str, bytes)):
        return args
    seq = list(args)
    first = str(seq[0]).replace("/", "\\")
    if not first.lower().endswith("cursor-sdk-bridge.cmd"):
        return args
    from pathlib import Path

    cmd_path = Path(seq[0])
    node = cmd_path.parent / "node.exe"
    js = cmd_path.parent.parent / "dist" / "bin" / "cursor-sdk-bridge.js"
    if node.is_file() and js.is_file():
        return [str(node), str(js), *seq[1:]]
    return args


def hide_child_windows() -> None:
    """Windows：本进程再 spawn 的控制台程序不要弹出黑框。

    统一走 studio.jobs.install_hidden_popen（含 SDK bridge 改直接起 node）。
    """
    global _hidden
    if _hidden or sys.platform != "win32":
        return
    try:
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from studio.jobs import install_hidden_popen

        install_hidden_popen()
        _hidden = True
        return
    except Exception:
        pass
    _hidden = True
    orig_init = subprocess.Popen.__init__

    def hidden_init(self, args, *rest, **kwargs):
        args = _rewrite_bridge_cmd(args)
        kwargs["creationflags"] = (int(kwargs.get("creationflags") or 0) | _NO_WINDOW) & ~_NEW_CONSOLE
        si = kwargs.get("startupinfo") or subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        kwargs["startupinfo"] = si
        orig_init(self, args, *rest, **kwargs)

    subprocess.Popen.__init__ = hidden_init  # type: ignore[method-assign]


if sys.platform == "win32":
    hide_child_windows()


def resolve_model_id(model: str) -> str:
    """GUI / 旧默认里的名字对到 SDK 现在认的 id。"""
    aliases = {
        "grok-4.6-high": "grok-4.6",
        "grok4.6high": "grok-4.6",
        "grok-4.6high": "grok-4.6",
        "cursor-grok-4.6-high": "grok-4.6",
        "composer-2.5-fast": "composer-2.5",
    }
    try:
        from studio.defaults import MODEL_ALIASES

        aliases = {**MODEL_ALIASES, **aliases}
    except Exception:
        pass
    return aliases.get(model.strip(), model.strip())


def list_sdk_model_ids(timeout: float = 40.0, retries: int = RETRIES) -> tuple[list[str], str | None]:
    """拉 SDK 模型目录。成功 (ids, None)；失败 ([], 原因)。必须走 AsyncClient。

    Cursor 云端偶发 Network request failed，单次失败不算死。超时 / 空列表同样重试。
    """
    hide_child_windows()
    last = "未知错误"

    async def _once() -> list[str]:
        from cursor_sdk import AsyncClient, AsyncCursor

        root = str(Path(__file__).resolve().parent.parent)
        async with await AsyncClient.launch_bridge(workspace=root) as client:
            items = await AsyncCursor.models.list(client=client)
        return [str(getattr(m, "id", "") or "") for m in items if getattr(m, "id", "")]

    async def _run() -> list[str] | None:
        nonlocal last
        for i in range(max(1, retries)):
            if i:
                await asyncio.sleep(2 * i)
            try:
                ids = await asyncio.wait_for(_once(), timeout=timeout)
            except Exception as e:  # noqa: BLE001
                last = f"{type(e).__name__}: {e}"
                continue
            if not ids:
                last = "SDK 模型列表是空的"
                continue
            return ids
        return None

    ids = asyncio.run(_run())
    if not ids:
        return [], last
    return ids, None


def probe_agent(model: str, timeout: float = 90.0) -> tuple[bool, str]:
    """一次极短 prompt，确认 AsyncAgent 通。成功 (True, 说明)；失败 (False, 原因)。"""
    hide_child_windows()
    want = resolve_model_id(model)
    cwd = str(Path(__file__).resolve().parent.parent)

    async def _run() -> str:
        from cursor_sdk import AsyncAgent, AsyncClient

        async with await AsyncClient.launch_bridge(workspace=cwd) as client:
            result = await asyncio.wait_for(
                AsyncAgent.prompt("Reply with exactly: SDK_OK", plan_opts(want, cwd), client=client),
                timeout=timeout,
            )
        status = getattr(result, "status", None) or "unknown"
        if status != "finished":
            raise RuntimeError(f"run 状态 {status}")
        return str(getattr(result, "result", "") or "")

    try:
        asyncio.run(_run())
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"
    return True, f"agent 探测通过（{want}）"


def model_selection(model: str, params: list[str]):
    """`--param effort=low` -> ModelSelection。不给 param 就用该模型的默认变体。"""
    from cursor_sdk import ModelParameterValue, ModelSelection

    model = resolve_model_id(model)
    if not params:
        return model
    vals = []
    for p in params:
        k, _, v = p.partition("=")
        if not v:
            raise SystemExit(f"--param 要写成 id=value，收到 {p!r}")
        vals.append(ModelParameterValue(id=k.strip(), value=v.strip()))
    return ModelSelection(id=model, params=tuple(vals))


def run_tag(model: str, params: list[str]) -> str:
    bits = [model] + [p.replace("=", "-") for p in sorted(params)]
    return re.sub(r"[^\w.-]+", "_", "-".join(bits))


def tokens_of(result) -> tuple[int, int] | None:
    """本地 run 只报 TokenUsage，不报钱。返回 (输入, 输出)。"""
    u = getattr(result, "usage", None)
    if u is None:
        return None
    return getattr(u, "input_tokens", 0) or 0, getattr(u, "output_tokens", 0) or 0


def plan_opts(model, cwd: str):
    from cursor_sdk import AgentOptions, LocalAgentOptions

    return AgentOptions(
        model=model,
        mode="plan",
        local=LocalAgentOptions(cwd=cwd),
    )


async def prompt_with_retry(client, msg, model, fallback, cwd: str, retries: int = RETRIES, timeout: int = 90):
    """成功返回 (result, used_model, None)；全失败返回 (None, None, error)。"""
    from cursor_sdk import AsyncAgent

    hide_child_windows()
    plan = [(model, i) for i in range(retries)]
    if fallback:
        plan.append((fallback, 0))

    result = last = used = None
    for m, i in plan:
        if i:
            await asyncio.sleep(2 * i)
        try:
            result = await asyncio.wait_for(
                AsyncAgent.prompt(msg, plan_opts(m, cwd), client=client),
                timeout=timeout,
            )
            used = m
            if result.status == "finished":
                return result, used, None
            last = f"run 状态 {result.status}"
        except TimeoutError:
            last = f"超时 {timeout}s"
        except Exception as e:  # noqa: BLE001
            last = f"{type(e).__name__}: {e}"
    extra = f" + 兜底 {fallback}" if fallback else ""
    return None, None, f"{last}（{retries} 次{extra}均失败）"
