#!/usr/bin/env python3
"""
sync_bdi.py — 把解析好的 BDI JSON 同步到 navgreen API

接口（用专用账号登录获取 token，兼容旧的 SYNC_TOKEN 配置）：
    POST https://miniapi.navgreen.cn/api/data/baltic_exchange_index/sync
请求体即 output/json/bdi_<date>.json 的原样内容（字段逐一对应，无需映射）。

用法：
    python sync_bdi.py --check-login               # 只验证账号登录，不推送数据
    python sync_bdi.py --date 2026-05-20            # 同步指定日期
    python sync_bdi.py --last 3                     # 同步最近 3 个「完整」JSON（默认）
    python sync_bdi.py --all                        # 同步全部 JSON
    python sync_bdi.py --last 5 --allow-incomplete  # 连未完成（BDI 为空）的也推

接口地址可用环境变量 SYNC_URL 覆盖。HTTP 和业务 code 均成功才算同步成功。
"""
import argparse
import base64
from datetime import datetime, timezone
import json
import os
import re
import sys
from pathlib import Path

import requests

HERE     = Path(__file__).resolve().parent
JSON_DIR = HERE / "output" / "json"
LOGIN_URL = "https://miniapi.navgreen.cn/api/auth/login"
DEFAULT_SYNC_URL = "https://miniapi.navgreen.cn/api/data/baltic_exchange_index/sync"
SYNC_URL = os.getenv("SYNC_URL") or DEFAULT_SYNC_URL
SYNC_TOKEN = (os.getenv("SYNC_TOKEN") or "").strip()

JSON_RE = re.compile(r"^bdi_(\d{4}-\d{2}-\d{2})\.json$")


def warn_token_expiry():
    """Read the JWT expiry as an advisory; the API still validates the token."""
    try:
        encoded = SYNC_TOKEN.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        expiry = datetime.fromtimestamp(float(claims["exp"]), timezone.utc)
    except (IndexError, KeyError, ValueError, TypeError, OverflowError, OSError):
        return
    remaining = (expiry - datetime.now(timezone.utc)).total_seconds()
    if remaining < 7 * 86400:
        print(f"::warning::SYNC_TOKEN 到期时间 {expiry.isoformat()}；请在到期前更新凭据。")


def list_json_files():
    """Return [(date_str, Path), ...] sorted ascending by date."""
    out = []
    if not JSON_DIR.exists():
        return out
    for p in sorted(JSON_DIR.iterdir()):
        m = JSON_RE.match(p.name)
        if m:
            out.append((m.group(1), p))
    return out


def is_complete(payload: dict) -> bool:
    """完整 = 干散总指数 BDI 已到齐（BRS Daily 滞后字段不为空）。"""
    return payload.get("BDI") not in (None, "")


class AuthError(Exception):
    """Safe to log. Never include credentials, raw server messages or request details."""


def _post(url, payload, token=None):
    headers = {"accept": "application/json", "Content-Type": "application/json"}
    if token:
        headers["token"] = token
    resp = requests.post(url, headers=headers, json=payload, timeout=30, allow_redirects=False)
    try:
        data = resp.json()
    except ValueError:
        data = None
    return resp.status_code, data if isinstance(data, dict) else {}


def _status(status, body):
    code = body.get("code")
    # Never print arbitrary fields from a response, including an echoed token.
    return f"HTTP {status}  code={code if type(code) is int else 'invalid'}"


class SyncClient:
    """One in-memory login per batch, with one renewal if a session is invalidated."""

    def __init__(self, require_login=False):
        self.username = os.getenv("NAVGREEN_USERNAME", "").strip()
        self.password = os.getenv("NAVGREEN_PASSWORD", "")
        self.renewed = False
        if self.username or self.password or require_login:
            if not (self.username and self.password):
                raise AuthError("请同时配置 NAVGREEN_USERNAME 和 NAVGREEN_PASSWORD")
            if SYNC_URL != DEFAULT_SYNC_URL:
                raise AuthError("自动登录仅支持 Navgreen 正式同步接口，请检查 SYNC_URL")
            self.token = self._login()
        elif SYNC_TOKEN:
            self.token = SYNC_TOKEN
            warn_token_expiry()
        else:
            raise AuthError("请配置 Navgreen 专用账号或 SYNC_TOKEN")

    def _login(self):
        try:
            status, body = _post(LOGIN_URL, {"username": self.username, "password": self.password})
        except requests.RequestException as e:
            raise AuthError(f"Navgreen 登录请求失败，{type(e).__name__}") from None
        if not 200 <= status < 300 or body.get("code") != 200:
            raise AuthError(f"Navgreen 登录失败，{_status(status, body)}，请检查登录配置")
        data = body.get("data")
        token = data.get("token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not re.fullmatch(r"[!-~]+", token):
            raise AuthError("Navgreen 登录响应缺少有效的 data.token")
        return token

    def post_one(self, date_str, payload):
        while True:
            try:
                status, body = _post(SYNC_URL, payload, self.token)
            except requests.RequestException as e:
                print(f"  [ERR]  {date_str}  请求异常: {type(e).__name__}")
                return False
            code = body.get("code")
            detail = _status(status, body)
            if 200 <= status < 300 and code == 200:
                print(f"  [OK ] {date_str}  {detail}")
                return True

            # Navgreen also uses 4002 for permission errors. Do not switch identities.
            message = str(body.get("msg") or body.get("message") or body.get("detail") or "")
            denied = re.search(r"权限|开通|navken|forbidden|permission|access denied", message, re.I)
            if status == 403 or code in (4003, "4003") or (code in (4002, "4002") and denied):
                raise AuthError(f"{date_str} 同步权限不足，{detail}，请核对账号授权")
            if status == 401 or (200 <= status < 300 and code in (4002, 4007, "4002", "4007")):
                if not self.username or self.renewed:
                    raise AuthError(f"{date_str} 同步鉴权失败，{detail}，停止本批同步")
                print(f"[sync] {date_str} 登录失效，重新登录后重试一次")
                self.renewed = True
                self.token = self._login()
                continue
            print(f"  [ERR] {date_str}  {detail}")
            return False


def post_one(date_str: str, payload: dict) -> bool:
    """Single-record entry point. The CLI shares one client across all dates."""
    try:
        return SyncClient().post_one(date_str, payload)
    except AuthError as e:
        print(f"  [ERR] {date_str}  {e}")
        return False


def verify_sync(date_str):
    """Exercise the actual write permission with the existing latest record only."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_str):
        raise AuthError("请填写要验证的线上最新交易日 YYYY-MM-DD")
    client = SyncClient(require_login=True)
    try:
        response = requests.get(DEFAULT_SYNC_URL.removesuffix("/sync"),
                                params={"limit": 10}, timeout=30, allow_redirects=False)
        body = response.json()
    except (requests.RequestException, ValueError):
        raise AuthError("无法读取线上最新记录，已停止写入") from None
    if response.status_code != 200 or not isinstance(body, dict) or body.get("code") != 200:
        raise AuthError("线上查询失败，已停止写入")
    rows = body.get("data")
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
        raise AuthError("线上记录格式异常，已停止写入")
    latest = rows[0]
    if latest.get("date") != date_str or not is_complete(latest):
        raise AuthError("最新记录日期不匹配或缺少 BDI，已停止写入")
    if not client.post_one(date_str, latest):
        raise AuthError("同步权限验证失败")
    print(f"[sync] 专用账号登录及写入验证成功，原样同步 {date_str} 一条记录")


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--date", type=str, help="只同步指定日期 YYYY-MM-DD")
    g.add_argument("--last", type=int, help="同步最近 N 个 JSON（默认 3）")
    g.add_argument("--all",  action="store_true", help="同步全部 JSON")
    g.add_argument("--check-login", action="store_true", help="只验证专用账号登录，不同步数据")
    g.add_argument("--verify-sync", metavar="YYYY-MM-DD", help="仅原样回写指定的线上最新记录验证写权限")
    ap.add_argument("--allow-incomplete", action="store_true",
                    help="连 BDI 为空的未完成记录也推送")
    args = ap.parse_args()

    if args.check_login or args.verify_sync is not None:
        try:
            if args.check_login:
                SyncClient(require_login=True)
                print("[sync] Navgreen 登录成功。未写入数据，未验证同步权限。")
            else:
                verify_sync(args.verify_sync)
        except AuthError as e:
            print(f"::error::{e}")
            sys.exit(1)
        return

    files = list_json_files()
    if not files:
        print(f"[sync] {JSON_DIR} 下没有 bdi_*.json，无可同步内容")
        sys.exit(1)

    if args.date:
        selected = [(d, p) for d, p in files if d == args.date]
        if not selected:
            print(f"[sync] 找不到 output/json/bdi_{args.date}.json")
            sys.exit(1)
    elif args.all:
        selected = files
    else:
        n = args.last if args.last else 3
        selected = files[-n:]

    print(f"[sync] 候选 {len(selected)} 个日期")

    posted, skipped, failed = [], [], []
    client = None
    for date_str, path in selected:
        with path.open(encoding="utf-8") as source:
            payload = json.load(source)
        if not args.allow_incomplete and not is_complete(payload):
            print(f"  [SKIP] {date_str}  BDI 未到齐（滞后未完成）—— 次日重跑会自动补推")
            skipped.append(date_str)
            continue
        try:
            if client is None:
                client = SyncClient()
            ok = client.post_one(date_str, payload)
        except AuthError as e:
            print(f"::error::{e}")
            sys.exit(1)
        if ok:
            posted.append(date_str)
        else:
            failed.append(date_str)

    print(f"\n[sync] 完成。成功 {len(posted)}，跳过 {len(skipped)}，失败 {len(failed)}")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
