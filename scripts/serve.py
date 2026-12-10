"""启动本地 Web 界面。

用法：
    python scripts/serve.py            # http://127.0.0.1:8000
    python scripts/serve.py --port 9000 --reload
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import uvicorn  # noqa: E402

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def _check_host(host: str, allow_remote: bool) -> None:
    """没有认证的界面不能顺手暴露到局域网。

    角色、租户、站点都由请求方声明，只适合本机演示；对外提供必须显式授权，
    并在反向代理层补认证。
    """
    if allow_remote:
        print("⚠ 该界面没有身份认证：角色、租户、站点由请求方声明，仅可在受信网络使用。")
        return
    if host not in LOOPBACK:
        raise SystemExit(
            f"拒绝绑定 {host}：Web 界面没有身份认证，角色与作用域由请求方自行声明。\n"
            "如确需对外提供，请加 --allow-remote，并在反向代理层自行完成认证。"
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true", help="改代码后自动重启（开发用）")
    parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="允许绑定非回环地址；界面无认证，风险自负",
    )
    args = parser.parse_args()

    _check_host(args.host, args.allow_remote)
    uvicorn.run("mmem.api.app:app", host=args.host, port=args.port, reload=args.reload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
