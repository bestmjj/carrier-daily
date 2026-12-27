# 第三方来源与改动说明

本项目（carrier-daily）是「调度壳 + 短信登录凭据管理 + Web 管理台 + pushplus 推送」，
每日任务与登录协议的实现参考/引入了以下公开项目。脚本仅用于**你自己有权操作的账号**，请勿商用、批量或二次分发。

## 1. 中国联通 · 任务脚本（签到区 / 任务中心 / 10 个扩展模块）

- 项目：`yang7758258/ohhh_QL-Script`（与 `Pullautumn/ohhh_QL-Script` 同源）
- 地址：https://github.com/yang7758258/ohhh_QL-Script
- 版本：commit `6bda2ec`（2026-12-22）
- 引入位置：`app/providers/unicom/engines/ohhh/`
  - `unicom_signin.js`（v1.3）：ecs_token 登录 / 签到区 / 任务中心 / 月签 / 话费红包
  - `unicom_tasks.py`：把 `chinaUnicom.py` 的模块接到主脚本，复用 ecs_token
  - `chinaUnicom.py`（v1.0.5）：联通祝福 / 天天领现金 / 权益超市 / 联通阅读 / 联通爱听 / 安全管家 / 联通云盘 / 沃云手机 / 区域专区
  - `unicom_auto_login.py` + `cap_solver.py`：上游自带的「密码登录 + 腾讯点选验证码」脚本；本项目已改用短信验证码登录（见 §3），这两个文件仅作原样保留，运行时不调用
  - `sendNotify.js`：原项目自带推送模块（本项目里被关闭 `unicom_push=off`，统一由 `app/core/notify.py` 推送）
- 本地改动（两处，补丁注释沿用 `[unicom-daily patch]` 标记）：
  1. `unicom_signin.js`：主流程结束前，按环境变量 `unicom_result_json` 导出一份结构化结果 JSON，供外层拼推送文案。
  2. `unicom_tasks.py`：注入 ecs_token 后补调 `get_city_info()`，让「区域专区（新疆/河南/云南）」在跳过 onLine 的情况下也能识别归属地。
- 未引入：`unicom_cmf.py`（依赖未随仓库发布的 `lt_cmf2026.py`，且「乘风破浪 2026」活动已结束）。

## 2. 中国联通 · 扩展任务（通通乡村 / 福利商城九宫格 / 福利商城好运开转）

- 项目：`yule153604/cu-tools`
- 地址：https://github.com/yule153604/cu-tools
- 版本：commit `c79ee65`（2026-11-18）
- 引入位置：`app/providers/unicom/engines/cu/`（`cu_tasks/` 全部模块与 `tests/`，未改动源码）
- 本项目只调用其中 3 个主脚本没有的模块：`farm`（通通乡村）、`welfare`（福利商城九宫格）、`slot`（好运开转）；
  其余与主脚本重叠的模块（权益超市 / 安全管家 / 签到 / 沃阅读 / 云手机 / 商都 / 新疆）不重复执行，避免同一活动被请求两次。
- 鉴权方式：`app/providers/unicom/extras.py` 自定义 `EcsAccount`，直接复用主脚本缓存的 ecs_token，不走 `token_online` 登录链。

## 3. 中国联通 · 短信登录协议

- 协议参考实现（只参考接口与参数顺序，未直接拷贝代码）：
  - `canxin121/china-unicom-rs`：`sendRadomNum.htm` / `radomLogin.htm` / `onLine.htm` 流程、RSA 加密字段、`ecs_token` 轮换
  - `xy1195051907/unicom_login`、`ohhh_QL-Script/unicom_auto_login.py`：腾讯图形验证码 `validateTencentCaptcha` 校验参数
- 本项目实现：`app/providers/unicom/sms_login.py`（纯 HTTP，无浏览器）
  - 发送短信验证码 → 必要时腾讯 TCaptcha（由管理台页面加载官方 `TJCaptcha.js` 挂件完成）→ `radomLogin` → `onLine` 刷新
  - 登录态（`token_online` + Cookie/`ecs_token` + 虚拟设备指纹）保存在 `data/state/unicom.json`，按 `UNICOM_TOKEN_REFRESH_HOURS` 自动轮换

## 4. 中国移动 · 网页渠道签到与短信登录

- 项目：`QC514/cmcc_workspace`（微信/微门户渠道 `wx.10086.cn` 登录与「签到有礼」）
- 地址：https://github.com/QC514/cmcc_workspace
- 参考文件：`activities/checkin_common/client.py`、微信插件登录流程文档
- 本项目实现：`app/providers/mobile/sms_login.py`（独立重写的精简版，纯 HTTP）
  - `qwhdsso` 网页短信登录 5 步 → 保存活动会话 Cookie（`data/state/mobile.json`）
  - 每日签到：`user/info` 校验号码与渠道（2026-12 起官方活动仅支持微信渠道，校验 `channel == "wechat"`；旧 `dlwmh` 渠道换票会返回 `30011` 并被引到 App）→ `info/prizeInfo` → `do/mark` → 再查 `prizeInfo` 核实
  - AES-128-CBC（PKCS7）加解密参数与上游一致；不包含 App 票据登录（2 小时固定过期，无法长期保活）

## 5. 没有引入的脚本

- `Aellyt/kele` 系列（含「云盘个人成长季」「通通农场」等）：文件主体是混淆后的 `CODE_PAYLOADS`，运行时会从
  gitee/github 下载并执行远程代码。放在家庭服务器上长期运行风险过高，因此**没有**纳入本项目。
  主脚本的「联通云盘」「通通乡村（cu-tools）」已覆盖同类活动的大部分收益。

## 6. 本项目自有部分

- `app/main.py`：常驻调度 / 保活 / Web 服务 / `--check` `--once` `--login` `--health`
- `app/core/`：配置、账号名单、调度、pushplus 通知、Web 管理台（`webapp.py` + `webpage.py`）
- `app/providers/base.py`、`app/providers/__init__.py`：运营商插件接口与注册表（新增运营商只需加一个子包并在 `registry()` 注册）
