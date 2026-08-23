"""Cursor SDK helpers shared by qc_agent and source_agent.

同步 API 在 Windows 上有 select() 管道 bug，调用方必须走 AsyncClient。
内容安全拒图是确定性的，换模型才有用，重试同一模型没用。
"""

from __future__ import annotations

import asyncio
import re
import subprocess
import sys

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


def model_selection(model: str, params: list[str]):
    """`--param effort=low` -> ModelSelection。不给 param 就用该模型的默认变体。"""
    from cursor_sdk import ModelParameterValue, ModelSelection

    aliases = {
        "grok4.6high": "grok-4.6-high",
        "grok-4.6high": "grok-4.6-high",
        "cursor-grok-4.6-high": "grok-4.6-high",
    }
    model = aliases.get(model.strip(), model.strip())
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
