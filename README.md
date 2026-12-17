# Aquabridge BDI 一键抓取脚本

每天运行一次，自动从阿里云企业邮拉取 Baltic Exchange 报告 → 解析 → 写入 Excel/CSV + 输出 JSON。

## 一次性安装

```bash
cd ~/Downloads/bdi_pipeline
pip3 install pdfplumber
```

## 日常使用

```bash
cd ~/Downloads/bdi_pipeline
python3 run_bdi.py
```

默认会抓最近 7 天里"还没入库"的 BDI 邮件并写入。

## 常用参数

```bash
# 只处理指定日期
python3 run_bdi.py --date 2026-04-22

# 回溯 30 天（首次跑或补漏用）
python3 run_bdi.py --days 30

# 强制重新解析（覆盖已有日期）
python3 run_bdi.py --date 2026-04-22 --force
```

## 输出

```
bdi_pipeline/
├── baltic_exchange_index_history.csv   ← 主数据文件，每天追加 1 行
├── output/
│   ├── json/
│   │   ├── bdi_2026-04-22.json         ← 当日完整解析结果（供 Shane 接口 POST）
│   │   └── bdi_2026-04-23.json
│   └── attachments/
│       └── 2026-04-22/                 ← 当日 PDF 附件备份
│           ├── Baltic Dry Index.pdf
│           └── ...
```

## JSON 字段示例

```json
{
  "date": "2026-04-22",
  "BDI": 2675, "BCI": 4356, "BPI": 1971, "BSI": 1484, "BHSI": 781,
  "C5TC": 39505, "P5TC": 17744, "S11TC": 18760, "HS7TC": 14050,
  "C3": 33.268, "C5": 13.25, "C7": 18.875,
  "P1A_82": 14530, "P2A_82": 25837, "P3A_82": 18592, ...
  "S1B": 17775, "S1C": 23964, "S2": 18625, ...
  "HS1_38": 7914, "HS2_38": 10079, ...
  "updated_at": "2026-04-26 11:30:15"
}
```

## 自动化（可选）

如果想"每天早上 9:30 自动跑"，把以下加到 macOS 定时任务（终端执行）：

```bash
( crontab -l 2>/dev/null; echo "30 9 * * * cd ~/Downloads/bdi_pipeline && /usr/bin/python3 run_bdi.py >> run.log 2>&1" ) | crontab -
```

取消：`crontab -e` 删除那一行。

## 修改邮箱密码

打开 `run_bdi.py`，改 `IMAP_PWD = "..."` 那行即可。

## 同步到 navgreen 接口

解析出的 JSON 可原样推送到数据接口（请求体字段与 `bdi_<date>.json` 一一对应）：

```bash
python sync_bdi.py --check-login            # 仅验证专用账号登录，不写入数据
python sync_bdi.py --date 2026-05-20      # 同步指定日期
python sync_bdi.py --last 3               # 同步最近 3 个「完整」JSON（默认）
python sync_bdi.py --all                  # 同步全部
python sync_bdi.py --last 5 --allow-incomplete   # 连未完成（BDI 为空）的也推
```

默认只推送 `BDI` 非空的记录。当天指数未齐时会跳过，后续采集补齐后再同步。
接口按 `date` 更新或新增记录。HTTP 2xx 且 JSON 业务码为数字 `200` 才算成功。

### 配置 Navgreen 自动登录

1. 准备可登录正式环境、获准写入波罗的海指数的专用账号。只授予同步所需权限。
2. 在 [Actions Secrets](https://github.com/xxblxs/bdi-pipeline/settings/secrets/actions)
   创建 `NAVGREEN_USERNAME`（登录手机号）和 `NAVGREEN_PASSWORD`（密码）。
   本地执行时用同名环境变量。不要将密码或 Token 写入代码、命令行参数、JSON 或日志。
3. 在 Actions 的 **Daily BDI fetch & sync** 页面选择 **Run workflow**，勾选
   `check_login`。此模式仅验证登录及返回的 Token 格式，跳过采集、数据同步和提交。
4. 如需单独验证写权限，取消勾选 `check_login`，在 `verify_sync_date` 输入线上最新
   交易日（YYYY-MM-DD）。该模式会登录并**原样回写线上最新一条记录**，日期不符则停止。
   两种检查都不会使用旧 Token，也不会跑邮箱采集或提交文件。确认成功后可以移除旧的 `SYNC_TOKEN`。

脚本在每批首次同步前通过 HTTPS 向 `https://miniapi.navgreen.cn/api/auth/login`
提交账号和密码，把返回的 `data.token` 原样放入同步请求的 `token` 头。
Token 仅在当前进程中复用，不写回仓库或 Secrets。同步过程中若收到 HTTP 401 或
登录失效业务码 4007、4002，整批最多重新登录一次，并重试原日期。
权限不足、重复鉴权失败或登录失败会停止该批次并使任务失败。

账号模式仅支持默认正式同步地址。两项账号配置都为空时才使用旧版 `SYNC_TOKEN`
（含完整前缀），此时可用 `SYNC_URL` 覆盖同步地址。只设置一项账号配置或登录失败时，
不会切换到旧 Token。手动 Token 模式无法自动续期。

### BDI/BCI/BPI/BSI/BHSI 快源

`run_bdi.py` 默认会在写入 CSV/JSON 前，用公开快源覆盖 5 个 headline 指数：

- 东方财富行业指数：`BDI`、`BCI`、`BPI`、`BSI`
- StockQ：`BHSI`

快源只在日期精确匹配时覆盖，避免补历史数据时误用最新值；采集失败时会保留邮箱/PDF 解析值。
如需临时关闭：

```bash
python run_bdi.py --date 2026-05-21 --no-fast-indices
FAST_BALTIC_INDICES=0 python run_bdi.py --days 7
```

## 每日自动化（GitHub Actions）

`.github/workflows/daily-bdi.yml` 计划每天北京时间 23:17 执行，实际开始时间取决于 GitHub 调度。
抓取 BRS 邮件 → 解析 → `sync_bdi.py` 推送 → 把更新后的 CSV/JSON 提交回仓库。
也可在仓库 Actions 页 `Run workflow` 手动触发。

**一次性配置：**

1. 推送到私有 GitHub 仓库（IMAP 密码已在 git 历史中，务必用 **private**）。
2. 配置 Secrets（仓库 Settings → Secrets and variables → Actions）：
   - `IMAP_PWD` — 阿里云三方客户端专用密码（必需）
   - `NAVGREEN_USERNAME`、`NAVGREEN_PASSWORD` — 专用账号及密码，推荐使用
   - `SYNC_TOKEN`、`SYNC_URL` — 仅使用手动 Token 模式时需要配置 Token，地址可选
3. **接入自建 runner**：阿里云邮箱对境外 IP 的 IMAP 登录会风控，GitHub 托管 runner
   多在境外，故必须用国内常开机器做 self-hosted runner。
   在该机器上：仓库 Settings → Actions → Runners → New self-hosted runner，
   按页面指引 `./config.sh --url <repo> --token <token>` 后
   `./run.sh`（或 `./svc.sh install && ./svc.sh start` 装成后台服务）。
   该机器应保持在线，以便接收可能延迟的定时任务。

凭据通过环境变量 `IMAP_PWD` / `IMAP_USER` / `IMAP_HOST` / `IMAP_PORT` 注入，
未设置时回退到 `run_bdi.py` 内的默认值（方便本地直接运行）。

同步失败时，成功抓取的 CSV/JSON 仍会提交保存，工作流保留失败状态，修复凭据后可重跑补推。

## 故障排查

- **`socket.gaierror: Name or service not known`** → 没联网或 DNS 故障
- **`imaplib.IMAP4.error: Login failed`** → 应用专用密码错或被禁用
- **某些字段没解析出来** → Baltic Exchange 改了 PDF 模板，给 Claude 发新样本即可
- **Actions 里 IMAP 登录失败/超时** → runner 不在国内或被风控，确认用的是国内 self-hosted runner

## 中断恢复与凭据到期

- 单日补跑可在 Actions 的 `Run workflow` 中填写 `target_date`（如 `2026-12-15`），保持两个验证输入关闭或留空。只采集和同步指定交易日，默认重新查收附件。报告日期不符、五项指数或四项期租均值缺失时停止，不会补推旧 JSON。本地可用 `python run_bdi.py --date 2026-12-15 --require-complete` 校验，再用 `python sync_bdi.py --date 2026-12-15` 单独同步。
- 常规任务优先解析最新交易日，历史表仍按日期升序保存。专用报告已提供全部汇总字段时，跳过 BRS 综合日报。需要补缺时，只提取其前两页的日期和收盘表。
- Actions 会保留 runner 的 `output/attachments/`，相同附件内容不会重复保存。邮箱连接/读取有 60 秒超时，日志实时输出。
- 每次任务先采集，再统一同步最近 30 个已保存日期。采集步骤失败时仍会尝试同步并提交已生成的数据。同步失败时仍会尝试提交。任务被取消或执行机失联时，后续步骤可能无法执行。
- 手动运行 workflow 时可勾选 `parse_only`，直接解析缓存报告，跳过邮箱连接。也可本地执行 `python run_bdi.py --date 2026-12-07 --parse-only`。
- `SYNC_TOKEN` 距到期不足 7 天时，Actions 日志会产生 warning。此提示只读取到期时间，服务端仍负责验证签名和权限。
- 自动登录失败时检查专用账号状态和两项 Secrets。提示同步权限不足时核对后端授权。修复后可先运行 `check_login`，再正常运行补推。
- 没有可解析报告或有日期解析失败时，采集步骤返回失败，避免把未产出数据报告为成功。
