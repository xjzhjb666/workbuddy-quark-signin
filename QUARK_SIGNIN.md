# 夸克网盘自动签到领永久空间 — 配置说明

本项目通过 GitHub Actions 定时自动签到夸克网盘，领取永久空间奖励。签到结果可推送到个人微信（Server酱）或企业微信群。

> 接口参考：青龙面板脚本 `quark_checkin.py`（夸克网盘签到.zip），网页版也有签到接口，无需手机APP。

---

## 文件结构

```
quark_signin.py              # 签到脚本（Python 标准库，零依赖）
.github/workflows/quark_signin.yml  # GitHub Actions 工作流
QUARK_SIGNIN.md              # 本配置说明文档
```

---

## 第一步：浏览器 F12 抓包获取 Cookie

夸克网盘网页版有签到接口，只需在浏览器里登录后抓包获取 Cookie 即可。

### 抓包步骤
1. 浏览器打开夸克网盘网页版（`pan.quark.cn`），登录你的账号。
2. 按 **F12** 打开开发者工具 → **Network（网络）** 面板。
3. 刷新页面，或点击网盘里的“签到领空间”入口。
4. 在网络面板里找到 `pan.quark.cn` 下的任意请求，查看其请求头（Request Headers）。
5. 找到 `Cookie` 字段，复制完整的 Cookie 值（例如 `PCookie=xxx; ...`）。
6. 将复制的 Cookie 填入 GitHub Secret `QUARK_COOKIE`（见下文）。

> 注：夸克的签到接口可能会变动，如果以后签到失败，重新 F12 抓一次包，更新 Cookie 即可。脚本里的接口 URL 已预填，通常无需修改。

---

## 第二步：配置 GitHub Secrets

进入你的 GitHub 仓库：**Settings → Secrets and variables → Actions**，新增以下 Secret：

### 必填

| Secret 名 | 填什么 | 说明 |
|-----------|--------|------|
| `QUARK_COOKIE` | 浏览器 F12 抓包获取的 Cookie 字符串 | 必须包含登录凭证（如 `PCookie=...`） |

### 选填

| Secret 名 | 填什么 | 说明 |
|-----------|--------|------|
| `QUARK_UA` | 浏览器 User-Agent | 不填则使用脚本内置默认值（Chrome 桌面版） |
| `QUARK_ACCOUNTS` | 多账号 JSON 数组 | 多账号签到时使用，格式见下文 |
| `WECHAT_SENDKEY` | Server酱 Turbo 版 SendKey | 推送到个人微信，获取地址 https://sct.ftqq.com/ |
| `WECHAT_WEBHOOK` | 企业微信群机器人 Webhook 地址 | 推送到企业微信群，如 `https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxx` |

`WECHAT_SENDKEY` 和 `WECHAT_WEBHOOK` 二选一即可，都配了会同时推送。未配置则跳过推送，不影响签到。

---

## 第三步：多账号配置（可选）

如果需要签到多个夸克网盘账号，使用 `QUARK_ACCOUNTS` Secret。

### 格式

```json
[
  {
    "cookie": "PCookie=xxx; ...",
    "ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 ..."
  },
  {
    "cookie": "PCookie=yyy; ...",
    "ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 ..."
  }
]
```

### 字段说明

| 字段 | 必填 | 说明 |
|------|------|------|
| `cookie` | ✅ 是 | 该账号的登录 Cookie（浏览器 F12 抓取） |
| `ua` | ❌ 否 | 该账号的 User-Agent，不填则用脚本默认值 |

### 优先级规则
1. `QUARK_ACCOUNTS` 非空且解析成功 → 多账号模式，逐个签到
2. `QUARK_ACCOUNTS` 为空 → 回退到 `QUARK_COOKIE` 单账号模式
3. 两者都为空 → 报错，签到失败

---

## 第四步：启用 GitHub Actions

1. 将 `quark_signin.py` 和 `.github/workflows/quark_signin.yml` 提交到仓库。
2. 确保仓库的 **Actions** 功能已启用（默认启用）。
3. 在 Actions 页面找到 **夸克网盘自动签到领永久空间** 工作流，点击 **Run workflow** 手动触发一次测试。
4. 运行结束后，查看 **Job Summary** 里的签到结果，以及 Artifact 中的 `result.json` 原始返回。

### 定时计划
工作流默认每天 **UTC 00:15（北京时间 08:15）** 执行一次。如需修改，编辑 `.github/workflows/quark_signin.yml` 里的 `cron` 表达式。

---

## 第五步：查看签到结果

### GitHub Job Summary
每次运行后，Actions 页面的 Job Summary 会显示：
- 账号数量
- 每个账号的签到状态（✅成功 / ❌失败）
- 签到奖励（如空间大小 MB、连续签到天数等）
- 网盘总空间 / 已用空间
- 整体状态

### 微信推送
如果配置了 `WECHAT_SENDKEY` 或 `WECHAT_WEBHOOK`，运行后会收到类似以下内容：

```
夸克网盘签到 — 2026-11-24 08:15:10
整体状态：ok

【账号 0】
✅ 签到成功：签到奖励 1024MB，连续签到 5 天

【账号 1】
❌ 签到失败：Cookie 已失效（401/403）
```

### 原始数据
每次运行会上传 `result.json` 作为 Artifact（保留 30 天），可下载查看完整返回数据，便于调试接口字段。

---

## 常见问题

| 问题 | 可能原因 | 解决方法 |
|------|---------|---------|
| 签到返回 401/403 | Cookie 已过期或失效 | 重新 F12 抓包，更新 `QUARK_COOKIE` |
| 签到返回 403 | 风控或 IP 限制 | 稍后重试，或更换 User-Agent |
| 接口 URL 失效 | 夸克修改了签到接口 | 重新抓包获取新的接口地址，更新脚本 |
| 微信未收到推送 | `WECHAT_SENDKEY`/`WECHAT_WEBHOOK` 未配置或错误 | 检查 Secret 是否正确填写，查看 Job Summary 推送状态 |
| 多账号只有第一个成功 | 后续账号 Cookie 失效 | 分别 F12 抓包获取每个账号的 Cookie |

---

## 注意事项

- **不要把真实 Cookie 提交到代码仓库**，只填在 GitHub Secrets 里。
- 每个账号的 Cookie 独立过期，过期后只影响该账号，其他账号不受影响。
- 脚本不依赖本机夸克客户端，也不读取任何本地文件，全部凭证通过环境变量注入。
- 夸克网盘服务端可能随时调整接口，若签到持续失败，请先重新抓包确认接口地址和 Cookie 是否变化。

---

更多细节见脚本源码：`quark_signin.py`（`--accounts` 参数与 `QUARK_ACCOUNTS` 环境变量）
