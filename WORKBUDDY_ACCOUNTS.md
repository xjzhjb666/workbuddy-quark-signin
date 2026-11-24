# WorkBuddy 多账号签到配置说明

本工作流支持**单账号**和**多账号**两种模式，配置在 GitHub 仓库的 **Settings → Secrets and variables → Actions** 中。

## 配置方式

### 方式 A：单账号（原有，继续兼容）

| Secret 名 | 值 |
|-----------|-----|
| `WORKBUDDY_TOKEN` | 你的 accessToken，形如 `eyJ...` 的 JWT 字符串 |

### 方式 B：多账号（新增，推荐）

| Secret 名 | 值 |
|-----------|-----|
| `WORKBUDDY_ACCOUNTS` | JSON 数组字符串，每个元素一个账号 |

**示例：**

```json
[
  {
    "token": "eyJhbGciOiJSUzI1NiIs...账号1的accessToken",
    "uid": "7542d9be-c63c-4a2b-bfc0-0b04748b8a55",
    "domain": "www.workbuddy.cn",
    "location_id": 1
  },
  {
    "token": "eyJhbGciOiJSUzI1NiIs...账号2的accessToken",
    "uid": "另一个uid",
    "domain": "www.workbuddy.cn",
    "location_id": 1
  }
]
```

### 字段说明

| 字段 | 必填 | 说明 |
|------|------|------|
| `token` | ✅ 是 | accessToken，eyJ 开头的 JWT，从已登录 WorkBuddy 客户端的 F12 网络面板获取 |
| `uid` | ❌ 否 | 用户 UID，不填会从 token JWT 的 `sub` 字段自动解析 |
| `domain` | ❌ 否 | X-Domain，不填会从 token 的 `iss` 解析，再兜底 `www.workbuddy.cn` |
| `location_id` | ❌ 否 | 派猫猫旅行的地点 ID，默认 `1`，积分由系统随机，与地点无关 |

## 优先级规则

1. 若 `WORKBUDDY_ACCOUNTS` 非空且解析成功 → 使用**多账号模式**，逐个账号签到 + 派猫。
2. 若 `WORKBUDDY_ACCOUNTS` 为空或解析失败 → 回退到 `WORKBUDDY_TOKEN`，**单账号模式**。
3. 两者都为空 → 报错 `no_token`，签到失败。

## 注意事项

- **不要把真实 token 提交到代码仓库**，只填在 GitHub Secrets 里。
- 每个账号的 token 独立过期，过期后该账号会返回 `401`，其他账号不受影响，继续正常签到。
- **Token 提前过期提醒**：脚本会解析 token 的过期时间。当 `token_days_left <= 7` 时，签到结果会带 `warning` 提示，并在 GitHub Job Summary 与微信推送中显示“token 还剩 X 天”，提前告知你更新。
- 微信推送会按账号分段展示，每个账号一段，一眼看出哪个号成功、哪个号 token 失效。
- 脚本不依赖本机 WorkBuddy 客户端，也不读取任何本地文件，全部凭证在运行时通过环境变量注入。

## 获取 accessToken

在你自己已登录的 WorkBuddy 客户端（或 Web 版）中，打开浏览器 F12 网络面板，找到请求 `https://copilot.tencent.com/...`，从 `Authorization: Bearer eyJ...` 头部或响应体中复制 `accessToken`，粘贴到 GitHub Secret 即可。

---

## 微信推送配置（可选）

签到结果除了写入 GitHub Job Summary，还可以推送到微信或企业微信群。二选一即可，都配了会同时推送。

### 方案 1：Server酱（推送到个人微信）

1. 打开 https://sct.ftqq.com/ 登录，获取你的 **SendKey**
2. GitHub 仓库 **Settings → Secrets and variables → Actions** 新增 Secret：
   | Secret 名 | 值 |
   |-----------|-----|
   | `WECHAT_SENDKEY` | Server酱的 SendKey（如 `SCT12345xxtxxx`） |

### 方案 2：企业微信群机器人（推送到企业微信群）

1. 在企业微信群内添加“群机器人”，复制 Webhook 地址（形如 `https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxx`）
2. GitHub 仓库 **Settings → Secrets and variables → Actions** 新增 Secret：
   | Secret 名 | 值 |
   |-----------|-----|
   | `WECHAT_WEBHOOK` | 企业微信群机器人 Webhook 地址 |

### 推送内容示例

```
WorkBuddy 每日签到 — 2026-11-24 08:10:10
整体状态：partial

【账号 0】
✅ 签到成功 +100 积分（累计 400，连续 5 天）
🐾 派猫旅行：领取成功

【账号 1】
❌ 签到失败：WORKBUDDY_TOKEN 已失效（401）
ℹ️ 派猫旅行：traveling
```

### 注意

- 未配置 `WECHAT_SENDKEY` 和 `WECHAT_WEBHOOK` 时，跳过推送，不影响签到本身。
- 推送失败（如 SendKey 错误）只在 Job Summary 中打印错误，不会导致工作流失败。

---

更多细节见脚本源码：`workbuddy_points.py`（`--accounts` 参数与 `WORKBUDDY_ACCOUNTS` 环境变量）
