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
- 微信推送会按账号分段展示，每个账号一段，一眼看出哪个号成功、哪个号 token 失效。
- 脚本不依赖本机 WorkBuddy 客户端，也不读取任何本地文件，全部凭证在运行时通过环境变量注入。

## 获取 accessToken

在你自己已登录的 WorkBuddy 客户端（或 Web 版）中，打开浏览器 F12 网络面板，找到请求 `https://copilot.tencent.com/...`，从 `Authorization: Bearer eyJ...` 头部或响应体中复制 `accessToken`，粘贴到 GitHub Secret 即可。

---

更多细节见脚本源码：`workbuddy_points.py`（`--accounts` 参数与 `WORKBUDDY_ACCOUNTS` 环境变量）
