from __future__ import annotations

import argparse
import logging
from pathlib import Path

from .bootstrap import create_server
from .providers import ProviderError


def main() -> None:
    parser = argparse.ArgumentParser(description="MCAI 赛博伙伴服务")
    parser.add_argument("--config", type=Path, help="配置文件路径，默认 config/companion.toml")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        server, settings = create_server(args.config)
    except (OSError, ValueError, ProviderError) as error:
        raise SystemExit(f"启动失败：{error}") from error
    print(f"MCAI 伙伴服务已启动：http://{settings.host}:{settings.port}")
    print(f"模型提供方：{settings.provider_name}；按 Ctrl+C 停止")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在停止……")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

