from __future__ import annotations

import argparse
import json
from urllib.error import URLError
from urllib.request import Request, urlopen
from urllib.parse import quote


def ask(base_url: str, message: str, player_name: str, companion_id: str = "lumi", token: str = "") -> dict:
    payload = json.dumps(
        {"companion_id": companion_id, "player_name": player_name, "message": message},
        ensure_ascii=False,
    ).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-MCAI-Token"] = token
    request = Request(f"{base_url.rstrip('/')}/v1/chat", data=payload, headers=headers, method="POST")
    with urlopen(request, timeout=60) as response:
        return json.loads(response.read().decode("utf-8"))


def get_json(base_url: str, path: str, token: str = "") -> dict:
    headers = {"X-MCAI-Token": token} if token else {}
    request = Request(f"{base_url.rstrip('/')}{path}", headers=headers)
    with urlopen(request, timeout=10) as response:
        return json.loads(response.read().decode("utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description="在控制台与赛博伙伴对话")
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--name", default="玩家")
    parser.add_argument("--companion-id", default="lumi")
    parser.add_argument("--token", default="")
    args = parser.parse_args()
    print("MCAI 伙伴控制台。/state 查看状态，/actions 查看能力，/quit 退出。")
    while True:
        try:
            message = input("\n你 > ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if message in {"/quit", "/exit"}:
            return
        if message == "/state":
            try:
                payload = get_json(args.url, f"/v1/state?companion_id={quote(args.companion_id)}", args.token)
                print(json.dumps(payload["state"], ensure_ascii=False, indent=2))
            except (URLError, TimeoutError, json.JSONDecodeError) as error:
                print(f"无法读取状态：{error}")
            continue
        if message == "/actions":
            try:
                payload = get_json(args.url, "/v1/actions", args.token)
                print("可用动作：" + "、".join(item["name"] for item in payload["actions"]))
            except (URLError, TimeoutError, json.JSONDecodeError) as error:
                print(f"无法读取动作：{error}")
            continue
        if not message:
            continue
        try:
            response = ask(args.url, message, args.name, args.companion_id, args.token)
            print(f"露米 > {response.get('reply', '……')}")
            print(f"  情绪：{response.get('mood', '未知')}  动作：{json.dumps(response.get('actions', []), ensure_ascii=False)}")
            for warning in response.get("warnings", []):
                print(f"  [动作被拦截] {warning}")
        except (URLError, TimeoutError, json.JSONDecodeError) as error:
            print(f"无法连接伙伴服务：{error}")


if __name__ == "__main__":
    main()
