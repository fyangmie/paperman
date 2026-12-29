#!/usr/bin/env python3
"""Configure local DeepSeek PDF verification credentials without API calls."""
import argparse
import getpass
import json
import os
from pathlib import Path
import sys
import tempfile
from urllib.parse import urlsplit

CONFIG = Path.home() / ".config/paperman/deepseek_verification.json"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--show-key", action="store_true", help="Show key while typing in your terminal")
    parser.add_argument("--status", action="store_true", help="Show non-secret configuration only")
    args = parser.parse_args()
    old = json.loads(CONFIG.read_text()) if CONFIG.exists() else {}
    if args.status:
        if not old:
            print("尚未配置。")
            return
        print(json.dumps({"config": str(CONFIG), "base_url": old.get("base_url"),
                          "model": old.get("model"), "key_configured": bool(old.get("api_key"))},
                         ensure_ascii=False, indent=2))
        return
    if not sys.stdin.isatty():
        raise SystemExit("请在交互式终端运行；不要把密钥写在命令参数中。")
    print("DeepSeek 文献核验配置：仅本地保存，不调用 API。")
    base = input("API 基础地址 [https://api.deepseek.com]：").strip() or "https://api.deepseek.com"
    parsed = urlsplit(base)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise SystemExit("请输入有效 HTTPS 基础地址，不含密钥、查询参数或账户信息。")
    model = input("模型 API 名称（填平台提供的准确名称）：").strip()
    if not model or any(c.isspace() for c in model):
        raise SystemExit("模型名称不能为空或包含空白。")
    prompt = "API Key" + ("（可见输入）" if args.show_key else "（隐藏输入，不显示字符）")
    prompt += "，已有配置可回车保留：" if old.get("api_key") else "："
    key = (input(prompt) if args.show_key else getpass.getpass(prompt)).strip()
    key = key or old.get("api_key", "")
    if not key or any(c.isspace() for c in key):
        raise SystemExit("API Key 不能为空或包含空白。")
    data = {"provider": "deepseek", "base_url": base.rstrip("/"), "model": model, "api_key": key,
            "purpose": "pdf_identity_verification"}
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".deepseek-", dir=CONFIG.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temporary, CONFIG)
    finally:
        Path(temporary).unlink(missing_ok=True)
    print("已保存：" + str(CONFIG))
    print("模型：" + model + "；密钥已保存（不回显）。")
    print("尚未验证连接，尚未调用模型；未产生 API 费用。")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\n已取消，配置未保存。", file=sys.stderr)
        raise SystemExit(130)
