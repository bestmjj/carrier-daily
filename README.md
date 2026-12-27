# carrier-daily · 中国联通 / 中国移动 每日任务（Docker + Web 管理台）

把「联通每日签到 + 任务中心 + 月签 + 通通乡村 + 福利商城 + 安全管家 + 沃云手机 …」和
「移动签到有礼」做成一个**常驻 Docker 容器**：

- **浏览器短信登录**：打开 `http://<服务器IP>:8788`，填手机号 → 收短信验证码 → 登录一次即可；
  登录态保存在 `data/` 并自动保活续期，之后每天定时跑，不用天天验证码。
- **每天定时执行**，每个账号的结果用 **pushplus(推送加)** 推到微信，标题与截图同款：
  `中国联通 v1.3.0 账号1 - pushplus(推送加)` / `中国移动 v1.3.0 账号1 - pushplus(推送加)`。
- **插件化多运营商**：`unicom`（联通）、`mobile`（移动）各自独立，可单独启用；后续加新运营商只需加一个子包并注册。

> 仅用于**你自己有权操作的账号**做个人自动化，别多号批量、别高频调用。风险与免责声明见文末。

---

## 一、它每天做什么

### 中国联通（`PROVIDERS` 含 `unicom`）

| 分组 | 任务 | 来源 |
|---|---|---|
| 签到区 | 每日签到、连签奖励、话费红包、任务中心（浏览任务 + 领奖）、月签有礼 | `unicom_signin.js` |
| 联通祝福 | 星座配对 / 大转盘 / 盲盒抽奖 | `chinaUnicom.py` |
| 天天领现金 | 每日打卡 / 抽奖 / 立减金 | `chinaUnicom.py` |
| 权益超市 | 浇水、浏览任务、会员中心、抽奖、自动领奖、最近抽奖记录 | `chinaUnicom.py` |
| 联通爱听 | 登录、8 个积分任务、阅读挂机、分享 | `chinaUnicom.py` |
| 安全管家 | 签到、积分任务（黑名单 / 号码标记 / 周报等）、积分领取 | `chinaUnicom.py` |
| 联通云盘 | 签到、AI 互动、上传、清理重复文件、话费红包查询 | `chinaUnicom.py` |
| 沃云手机 | 签到、积分签到、任务、抽奖、奖励领取 | `chinaUnicom.py` |
| 联通阅读 | 自动找书 / 心跳阅读 / 抽奖 / 红包余额 | `chinaUnicom.py`（默认开，耗时较长，可关） |
| 区域专区 | 新疆 / 河南（商都）/ 云南 本地活动，**按归属地自动识别** | `chinaUnicom.py` |
| **通通乡村** | 登录、签到、新手任务、种植 / 充能 / 收获、碳能量 | 扩展 `cu-tools` |
| **福利商城九宫格** | 每日免费抽奖（每轮最多 3 次） | 扩展 `cu-tools` |
| **福利商城好运开转** | 老虎机积分抽奖（每轮最多 3 次） | 扩展 `cu-tools` |

扩展任务只在主脚本没覆盖的地方补位；与主脚本重叠的不会重复跑。
截图里的「个人成长季」来自混淆并远程加载代码的 `Aellyt/kele`，出于安全考虑没有纳入，详见 `NOTICE.md`。

### 中国移动（`PROVIDERS` 含 `mobile`）

| 分组 | 任务 | 来源 |
|---|---|---|
| 签到有礼（wx.10086.cn，微信渠道） | 每日签到、奖品进度、本周期签到次数 | `app/providers/mobile`（管理台「去登录」） |
| 签到有礼 App 版（mark31） | App 身份签到、本月签到日历 / 累计天数、App 奖品池 | `app/providers/mobile/app_login.py`（管理台「App 登录」） |

说明：2026-12 起官方「签到有礼」活动（`qwhdmark/1021122301`）**只对微信内浏览器开放**：普通浏览器 UA 访问活动页会被 302 到
`h.app.coc.10086.cn` 的 App 拉端页，网页登录后换票接口也只会返回 `30011`（引导去 App）。
因此网页渠道按官方当前行为走**微信渠道（`wechat`）**：登录与签到请求使用微信 UA（`MicroMessenger`），
登录入口经微信 OAuth 回退到短信绑号页；登录后用 `user/info` 核对渠道必须是 `wechat` 才保存会话。

若需要 App 身份（App 版签到 / 后续更多活动），在账号行点**「App 登录」**：走中国移动 App 的短信登录协议
（`client.app.coc.10086.cn`，AES 信封 + 签名头 + RSA 加密手机号），登录后保存 App 会话（`data/state/mobile_app.json`），
每 4 小时由保活自动续期；再用 `qwhdsso/appTokenLogin` 换活动票走 `mark31/markstatus` + `mark31/domark`。
登录时若官方触发风控要求滑块（`214100`），弹窗下方会直接内嵌官方滑块，手动滑过后自动继续提交。

### 风控告警与暂停账号

- **风控告警**：遇到官方风控 / 限流 / 要求安全验证（如 `214100` 滑块、`220230`、`TRAFFIC_LIMITED`、`USER_LIMITED`、
  `WORK_ORDER_RESTRIC_LIMIT`、`2046/8009`，或提示「操作频繁 / 限制参与 / 风控」等）时，会：
  写 `[风控告警]` 日志、通过 pushplus **单独推送**一条「⚠️ 风控告警」（不受 `PUSH_MODE=off` 或常规推送失败影响），
  并在管理台账号行显示红色 **风控** 标签；同账号同风控码 30 分钟内不重复推送。
- **暂停账号**：账号行点 **「暂停」** 后，该账号的定时签到、单账号执行、保活续期与手动校验全部跳过（日志写 `[暂停] … 已暂停，跳过…`），
  管理台显示「已暂停」且「执行」按钮禁用；确认安全后点 **「恢复」** 即可继续，恢复时同时清除风控标签。
  暂停状态保存在 `data/paused.json`，重启容器不丢失。

---

## 二、目录结构

```text
carrier-daily/
├── Dockerfile                  # node:22-bookworm-slim + python3（无 Chromium / Playwright）
├── docker-compose.yml
├── .env.example                # 复制成 .env 后填写
├── requirements.txt
├── app/
│   ├── main.py                 # 入口：常驻调度 + 保活 + Web；--check / --once / --login / --health
│   ├── core/
│   │   ├── config.py           # 配置（数据目录、定时、推送、运营商列表、Web）
│   │   ├── accounts_book.py    # data/accounts.json：管理台添加的号码名单
│   │   ├── pause.py            # data/paused.json：暂停账号名单
│   │   ├── risk.py             # 风控识别 + pushplus 告警（data/risk_alerts.json）
│   │   ├── scheduling.py       # 下次执行时间计算
│   │   ├── notify.py           # pushplus 发送
│   │   ├── webapp.py           # Web 管理台后端（REST API）
│   │   ├── webpage.py          # 管理台页面（单文件内联 HTML/CSS/JS）
│   │   └── logbook.py          # 运行日志落盘（data/logs/日期.log，按天切分）
│   └── providers/
│       ├── base.py             # CarrierProvider 插件接口
│       ├── __init__.py         # 注册表：unicom / mobile
│       ├── unicom/             # 联通：短信登录、执行引擎、扩展任务、推送文案、engines/{ohhh,cu}
│       └── mobile/             # 移动：网页渠道短信登录 + App 身份登录/签到（mark31）、推送文案
├── tests/                      # 离线单元测试（128 条，不发真实请求）
├── NOTICE.md                   # 上游来源与改动说明
└── data/                       # 运行后生成：账号名单、登录态、缓存、结果文件
    ├── accounts.json           # 管理台添加的号码（0600）
    ├── state/unicom.json       # 联通设备指纹 + 登录态（0600）
    ├── state/mobile.json       # 移动网页渠道活动会话 Cookie（0600）
    ├── state/mobile_app.json   # 移动 App 身份会话（0600）
    ├── paused.json             # 已暂停的账号名单
    ├── risk_alerts.json        # 最近风控告警与历史（管理台风控标签）
    ├── unicom_ck.json          # 联通 ecs_token 缓存
    ├── logs/2026-12-27.log     # 运行日志（按天一个文件，保留 LOG_KEEP_DAYS 天）
    ├── last_result.json        # 最近一轮的结构化结果
    └── last_push.json          # 最近一轮 pushplus 发送记录
```

---

## 三、跑起来

前置：已装好 `docker` 与 `docker compose`（v2），服务器能访问外网。

### 1. 启动容器

```bash
cd carrier-daily
cp .env.example .env
vi .env            # 至少填 PUSHPLUS_TOKEN；号码不用写进 .env，登录页里加更方便
docker compose up -d --build
docker compose logs -f
```

看到下面这样即启动成功：

```text
[Web] 管理台已启动：http://0.0.0.0:8788/
[调度] 下一次定时执行：2026-12-28 08:45
```

### 2. 打开管理台，短信登录

浏览器访问 `http://<服务器IP>:8788`（本机服务器为 `http://192.168.2.252:8788`）：

1. 在「中国联通」卡片里输入手机号（备注可选）→ 点 **获取验证码**；
2. 如果弹出腾讯图形验证码窗口，按提示完成一次验证（联通风控要求时才会出现）；
3. 输入短信里的 6 位验证码 → 点 **登录**，状态变为「已登录」；
4. 移动号码同理，在「中国移动」卡片里操作。

登录成功后可以直接点页面顶部 **立即执行一轮** 验证，或点账号表格里该行的 **执行** 只跑这一个账号，再在下方「运行日志」卡片里看实时过程（脚本每输出一行就立刻写入日志，不必等整轮结束）；也可以等每天 `RUN_AT` 定时执行。之后登录态自动保活，无需再管。

> 管理台只暴露在局域网。若网络环境不完全可信，在 `.env` 设置 `WEB_ACCESS_KEY=某个口令`，页面会要求输入一次并记住。

### 3. 命令行辅助

```bash
# 自检配置、账号与引擎文件（不发任何请求）
docker compose exec carrier-daily python3 -m app.main --check

# 立即跑一轮（与常驻调度共用 data/ 登录态）
docker compose exec carrier-daily python3 -m app.main --once

# 终端短信登录（遇腾讯图形验证码时仍请回到管理台页面）
docker compose exec carrier-daily python3 -m app.main --login unicom 13800138000
docker compose exec carrier-daily python3 -m app.main --login mobile 13800138000

# 只看最近一轮结果
docker compose exec carrier-daily cat /app/data/last_result.json
```

### 4. 日志在哪看

有三处，内容一致：

1. **管理台页面最下方「运行日志」卡片**（推荐）：默认显示今天最新日志，可切换日期、点「刷新日志」；每 20 秒自动跟进新内容。
   执行过程中，脚本（联通主脚本 / cu-tools 扩展 / 移动签到）的每一行输出都会**实时**带时间戳写入日志（例如 `✅ 签到成功 +0.01元`、`📋 任务 [话费自动充…]`），
   整轮结束后还会按账号输出 `[结果] 中国联通 账号1 138****8000：成功` 并在下面缩进汇总该账号的签到明细，
   以及 `[推送]`、`[保活]`、`[登录态]`、`[扩展任务]` 等记录。
   点页面顶部「立即执行一轮」跑全部账号；点某一行账号的 **执行** 按钮只跑该账号（日志开头会写 `账号：138****8000`）。
2. **服务器上的日志文件**：`data/logs/日期.log`（容器内 `/app/data/logs/`），按天切分，默认保留 14 天（`LOG_KEEP_DAYS`）：
   ```bash
   docker compose exec carrier-daily tail -n 100 /app/data/logs/$(date +%F).log
   docker compose exec carrier-daily ls -l /app/data/logs
   ```
3. **容器标准输出**：`docker compose logs -f` / `docker compose logs --tail 100`（同样内容，受 compose 日志大小限制滚动）。

结构化结果：`data/last_result.json`（最近一轮每账号 `status/res/logs`，含未截断的明细）、`data/last_push.json`（推送记录）。

---

## 四、推送长什么样

默认 `PUSH_MODE=per-account`：**每个账号单独一条**，标题与截图同款：

```text
标题：中国联通 v1.3.0 账号1 - pushplus(推送加)

正文：
🛰 中国联通 · 每日任务  2026-12-27 08:47
👤 账号1 · 主号  138****8000
✅ 签到成功 · 连签 3 天 · 任务 5 个 · 本次 +0.11 元 · 红包 4.86 元 · 积分 741

签到区今天未签到
签到区-话费红包: 本次运行增加 0.11元
权益超市: 最近 10 条抽奖记录: ...
安全管家: 运行后积分741，本次运行获得0
通通乡村: 签到成功 +175g
福利商城九宫格: 抽奖结果: 未中奖
福利商城好运开转: 抽奖结果: 未中奖
```

```text
标题：中国移动 v1.3.0 账号1 - pushplus(推送加)

正文：
🛰 中国移动 · 每日签到  2026-12-27 08:47
👤 账号1  139****9000
✅ 签到成功 · 本周期 3/7 次
🎁 1元话费券（待领取）
今日签到成功
```

登录态失效的账号会显示 `🔐 需短信登录` 并提示去管理台重新获取验证码。
不想收多条：设 `PUSH_MODE=summary`（同一运营商合并成一条）；调试设 `PUSH_MODE=off`。

---

## 五、配置项速查（`.env`）

| 变量 | 默认 | 说明 |
|---|---|---|
| `PROVIDERS` | `unicom` | 启用的运营商：`unicom` / `mobile`，逗号分隔，如 `unicom,mobile` |
| `PUSHPLUS_TOKEN` | 空 | pushplus token；为空则只写日志与 `data/last_result.json` |
| `PUSHPLUS_TOPIC` | 空 | pushplus 一对多群组编码 |
| `PUSHPLUS_TEMPLATE` | `txt` | `txt`（纯文本，和截图一致）/ `html` / `markdown` |
| `PUSH_MODE` | `per-account` | `per-account` 每账号一条 / `summary` 合并一条 / `off` 不推送 |
| `RUN_AT` | `08:45` | 每天执行时间（`TZ` 时区），可多个：`08:45,20:10` |
| `RUN_ON_START` | `false` | 容器启动后先立刻跑一轮再进入定时 |
| `KEEPALIVE_INTERVAL_MIN` | `30` | 登录态保活巡检间隔（分钟） |
| `UNICOM_TOKEN_REFRESH_HOURS` | `12` | 联通 `token_online` 轮换间隔（小时），`0` = 只在每天执行前刷新 |
| `LOG_KEEP_DAYS` | `14` | 运行日志（`data/logs/日期.log`）保留天数，1~365 |
| `WEB_PORT` | `8788` | 容器内管理台端口（宿主机映射见 `docker-compose.yml`） |
| `WEB_BIND` | `0.0.0.0` | 宿主机监听地址（`127.0.0.1` 则仅本机可访问） |
| `WEB_ACCESS_KEY` | 空 | 管理台访问口令（可选） |
| `UNICOM_ACCOUNTS` | 空 | 可选：预置联通手机号（只填 11 位手机号；多个用字面量 `\n` 或逗号分隔）；写在 env 的号码不能在页面删除 |
| `MOBILE_ACCOUNTS` | 空 | 可选：预置移动手机号（格式同上） |
| `UNICOM_EXTRAS` | `on` | 联通扩展任务总开关 |
| `EXTRAS_TASKS` | `farm,welfare,slot` | 扩展任务单项开关，如 `farm,welfare` |
| `EXTRAS_TIMEOUT` / `EXTRAS_TOTAL_TIMEOUT` | `600` / `1800` | 扩展任务单任务 / 整组超时（秒） |
| `UNICOM_ENGINE_TIMEOUT` | `5400` | 联通主任务整体超时（秒） |
| `unicom_delay` | `5-15` | 联通多账号之间的随机等待（秒） |
| `unicom_all_skip` | 空 | 跳过主脚本某几个模块，如 `market,security` |
| `unicom_woread` | `on` | 联通阅读开关（耗时较长，可 `off`） |
| `TZ` | `Asia/Shanghai` | 时区，`RUN_AT` 按它计算 |

旧版的 `UNICOM_ACCOUNTS=手机号:密码` 写法已不再支持（会报错提示）：现在统一走短信登录，号码在管理台添加。

---

## 六、排错

| 现象 | 原因 / 处理 |
|---|---|
| 管理台点「获取验证码」后弹出腾讯验证码窗口 | 正常，联通风控要求；按提示完成验证即可，验证通过会自动继续发短信 |
| 提示「无法加载腾讯图形验证码」 | 浏览器需能访问外网 `turing.captcha.qcloud.com`；用手机流量或其他浏览器打开管理台 |
| 提示「验证码已发送，请 N 秒后再试」 | 联通/移动都有 60 秒冷却，等倒计时结束再点「重新获取」 |
| 提示「验证码有误 / 已过期」 | 输入最新一条短信里的 6 位数字；过期就点「重新获取」 |
| 联通登录报 `ECS99999` / 需要图形验证码 | 正常，管理台会引导过腾讯验证码；若反复出现可稍后再试，别高频点 |
| 登录成功但第二天推送显示「需短信登录」 | 联通保活靠 `token_online` 轮换，请确认 `KEEPALIVE_INTERVAL_MIN` 未设得过大、`UNICOM_TOKEN_REFRESH_HOURS` 未被设为 0；移动会话没有续期接口，失效属正常，重新登录一次即可 |
| 推送显示「不存在 / 登录过期」 | 该账号的登录态已失效，到管理台「重新登录」 |
| 移动提示「该渠道会话已失效」/「官方返回登录渠道不一致」 | 会话过期或官方渠道变化，重新登录；仍失败说明官方接口有变，看日志 |
| 移动提示「官方把本次登录引到中国移动 App（30011）…」 | 官方换票接口没有签发网页渠道会话（`singleAuth` 返回 30011）。当前版本已固定使用微信渠道（`wechat`）与微信 UA，正常不会再出现；若仍出现请把日志 `[web] 中国移动 短信登录未成功：…` 发给维护者 |
| 移动登录提示「官方登录跳转到了非预期地址（某域名）/ 官方避开了短信登录页、跳到了微信授权」 | 官方登录跳转到了非中国移动官方域名（消息里会带上实际域名）。`wx.10086.cn`、`h.app.coc.10086.cn` 等 `*.10086.cn` 官方子域会被正常跟随；若落地页跳到微信授权或站外域名，程序不跟随，改为调用 `user/info` 核对身份——核对通过就照常登录，核对不通过会在提示里同时给出跳转异常与会话未取得的原因。仍失败时看 `data/logs` 里同一时间的 `[web] 中国移动 短信登录未成功：…` 行，把域名和完整提示发出来再处理 |
| 推送没收到 | 确认 pushplus 微信已关注公众号、`PUSHPLUS_TOKEN` 正确、`PUSH_MODE` 不是 `off`；看日志 `[推送]` 行与 `data/last_push.json` |
| 到点没执行 / 时间不对 | 看日志 `[调度] 下一次定时执行`；确认 `TZ=Asia/Shanghai` 与 `RUN_AT` |
| 改完 `.env` 不生效 | `docker compose up -d` 重建容器；`data/` 数据卷保留登录态 |
| 页面打不开 | 确认 `docker compose ps` 健康、`ports` 映射的宿主端口未被占用、`WEB_BIND` 不是 `127.0.0.1` |
| 云服务器上频繁失败 | 联通/移动对机房 IP 风控更严，尽量放家里宽带上跑 |
| 忘记 `WEB_ACCESS_KEY` | 改 `.env` 后 `docker compose up -d`；浏览器清一下该站点的本地存储再打开页面 |

日志：管理台页面底部「运行日志」卡片可直接看；文件在 `data/logs/日期.log`（保留 `LOG_KEEP_DAYS` 天）；也可 `docker compose logs -f`。每轮结果在 `data/last_result.json`，推送记录在 `data/last_push.json`。

---

## 七、升级与维护

- **更新上游脚本**：到 `NOTICE.md` 里的仓库比对 `unicom_signin.js` / `chinaUnicom.py` / `cu_tasks/` 的更新，覆盖
  `app/providers/unicom/engines/` 对应文件后 `docker compose up -d --build`。注意保留两处 `[unicom-daily patch]` 标记
  （`unicom_signin.js` 的结果导出、`unicom_tasks.py` 的 `get_city_info()`）。
- **新增运营商**：在 `app/providers/<key>/` 实现 `CarrierProvider` 子类（`key/name/load/run/compose`，按需实现
  `status_lines/check_lines/keepalive/refresh_all/web_accounts/web_send_sms/web_login/web_remove_account/cli_login`），
  在 `app/providers/__init__.py` 的 `registry()` 注册，再把 key 加进 `PROVIDERS`。
- **本地回归**（Python 3.10+）：

  ```bash
  python3 -m pip install -r requirements.txt
  python3 -m unittest discover -s tests                              # 本项目逻辑，68 条
  cd app/providers/unicom/engines/cu && python3 -m unittest discover -s tests   # cu-tools 上游逻辑，118 条
  ```

- **备份**：需要保留登录态时备份 `data/` 目录（含凭据，注意权限 600，勿外传）。

---

## 八、安全与免责声明

1. 本项目只是把公开学习脚本串起来并加了定时、短信登录与推送壳，**不保证**联通/移动接口长期不变；接口改动可能导致部分任务失败，属正常现象。
2. 这类自动化通常违反平台《用户协议》，存在账号被风控、活动资格被取消、红包被清零等风险，**后果由使用者自行承担**。
3. 仅限给你自己有权操作的账号使用；请勿批量注册、代挂、售卖或任何商业用途；不要高频调用，默认每天一轮即可。
4. 登录态、Cookie、token 只保存在你本机的 `data/` 目录（`state/*.json`、`accounts.json` 权限 0600）与 `.env`，
   不会上传到任何第三方（除了运营商自己的接口和 pushplus）；不要把 `data/`、`.env` 提交到公开仓库或发给别人，`.gitignore` 已默认忽略。
5. 管理台默认无口令，请只在可信局域网使用；需要时设置 `WEB_ACCESS_KEY`，或把 `WEB_BIND` 改为 `127.0.0.1` 再通过 SSH 隧道访问。
6. 上游脚本版权归各自作者所有（见 `NOTICE.md`），本项目未修改其业务逻辑，仅做本地集成与登录态管理。
