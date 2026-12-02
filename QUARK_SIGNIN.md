# 夸克网盘自动签到

每天定时签到领永久空间，零第三方依赖，可在 GitHub Actions 云端运行。

## 实测结论（2026-12-02，真机抓包验证）

所有结论均来自 LDPlayer 模拟器 + Frida 真机抓包，不是猜测。

### 登录凭证

必须四项齐全，缺一不可：

| Cookie | 作用 | 必需 |
|---|---|---|
| `ctoken` | CSRF token，同时用于 `X-CSRF-TOKEN` 请求头 | ✅ |
| `__pus` | 登录主凭证 | ✅ |
| `__puus` | 登录令牌（有有效期，会过期） | ✅ |
| `__uid` | 用户 ID | ✅ |
| `__kp` / `__kps` / `__ktd` | 辅助凭证 | 建议 |

实测对照：

```
只有 ctoken          → 401 require login [guest]
四项齐全             → 200 OK
```

### 接口

全部在 `pan.quark.cn`，参数 `pr=ucpro&fr=pc`：

| 方法 | 路径 | 作用 |
|---|---|---|
| GET | `/account/info` | 读昵称与头像 |
| GET | `/1/clouddrive/member?pr=ucpro&fr=pc` | 读账号信息与签到累计 |
| POST | `/1/clouddrive/capacity/growth/sign?pr=ucpro&fr=pc` | 执行签到 |

读签到累计空间：

```
data.extend_capacity_composition.sign_reward   # 单位：字节
4047503360 ÷ 1048576 = 3860 MB
```

与 App「已累计获得空间」显示完全一致。

### ⚠️ 假成功的根源

**签到接口无论成功还是"今天已签到"，都返回完全相同的响应：**

```json
{"status":200,"code":0,"message":"","timestamp":...,"data":{},"metadata":{}}
```

实测连续 POST 三次，三次响应一模一样。

所以 **HTTP 200 + code:0 不代表签到成功**。

**唯一可靠的判定方式：对比签到前后 `sign_reward` 是否增加。**

```
签到前 sign_reward = 3860 MB
签到后 sign_reward = 3860 MB  → 今日已签到过
签到后 sign_reward = 3880 MB  → 签到成功，本次 +20 MB
```

脚本就是这么判断的。

### 域名坑

| 域名 | 状态 |
|---|---|
| `pan.quark.cn` | ✅ 可用（`fr=pc`） |
| `drive-m.quark.cn` | ❌ `fr=android` 返回 401；`fr=pc` 返回 200 空壳 |
| `drive-member.quark.cn` | ❌ 同上 |
| `drive-pc.quark.cn` | ❌ 同上 |

只用 `pan.quark.cn`，已实测 200。

### 昵称

```
GET https://pan.quark.cn/account/info
→ {"success":true,"data":{"nickname":"xjzhjb666","avatarUri":"..."}}
```

注意这个接口用的是 `success`/`data` 结构，不是其他接口的 `status`/`code`，判定方式不一样。

脚本会自动读取并显示昵称。取不到时降级显示 `__uid` 脱敏值，不影响签到。

---

## 用法

### 本地运行

```bash
# 只读查看（不签到）
python quark_signin.py --cookie "ctoken=xxx; __pus=xxx; __puus=xxx; __uid=xxx" --no-sign

# 执行签到
python quark_signin.py --cookie "ctoken=xxx; ..."

# 多账号（每行一个或空格分隔）
python quark_signin.py --accounts "ck1" "ck2"

# 输出 JSON
python quark_signin.py --output result.json
```

### 环境变量

```bash
QUARK_COOKIE      单账号 cookie
QUARK_ACCOUNTS    多账号，每行一个
QUARK_UA          自定义 User-Agent（可选）
```

### 参数

| 参数 | 说明 |
|---|---|
| `--cookie` | 单账号 cookie 字符串 |
| `--accounts` | 多账号 cookie |
| `--no-sign` | 只读模式，不执行签到 |
| `--json` | 输出 JSON 到 stdout |
| `--output FILE` | JSON 写入文件 |
| `--state FILE` | 状态文件路径（默认 `.quark_state.json`） |
| `--ua` | User-Agent |

---

## GitHub Actions 配置

### 1. 添加 Secrets

仓库 → Settings → Secrets and variables → Actions → New repository secret

| Secret | 必填 | 说明 |
|---|---|---|
| `QUARK_COOKIE` | ✅ | 单个账号的 cookie |
| `QUARK_ACCOUNTS` | 可选 | 多账号，每行一个 |
| `QUARK_UA` | 可选 | 自定义 UA |
| `WECHAT_SENDKEY` | 可选 | Server酱 SendKey |
| `WECHAT_WEBHOOK` | 可选 | 企业微信机器人 Webhook |

### 2. 定时

默认每天 UTC 00:15（北京时间 08:15）运行。

改时间在 `.github/workflows/quark_signin.yml`：

```yaml
schedule:
  - cron: '15 0 * * *'   # 分 时 日 月 周，UTC 时间
```

### 3. 手动触发

Actions → 夸克网盘自动签到 → Run workflow

可选 `readonly: true` 只查看不签到。

---

## 获取 Cookie

### 方法一：浏览器扩展（推荐）

仓库里的 `quark-cookie-extension.zip`：

1. 解压
2. Chrome/Edge 打开 `chrome://extensions`
3. 开启「开发者模式」
4. 「加载已解压的扩展程序」选择解压目录
5. 登录 [pan.quark.cn](https://pan.quark.cn)
6. 点扩展图标，自动复制 cookie

### 方法二：手动从浏览器复制

1. 登录 [pan.quark.cn](https://pan.quark.cn)
2. F12 → Application → Cookies → `https://pan.quark.cn`
3. 找到 `ctoken`、`__pus`、`__puus`、`__uid`，拼成：

```
ctoken=xxx; __pus=xxx; __puus=xxx; __uid=xxx
```

### ⚠️ Cookie 会过期

`__puus` 有有效期。如果出现 `401 require login [guest]`，说明过期了，需要重新获取。

脚本会明确报告这种情况，不会假装成功。

---

## 输出示例

```
╔════════════════════════════════════════════════════════════╗
║                      夸克网盘自动签到                      ║
║              1 个账号 | 2026-12-02 20:47:40               ║
╚════════════════════════════════════════════════════════════╝
==============================================================
 账号: xjzhjb666  (用户 AATtvn+a...P7Wa)
--------------------------------------------------------------
  状态    : ✓ 已登录
  会员    : 普通用户
  签到累计: 3.77 GB
  总容量  : 13.77 GB
  已使用  : 6.03 GB (43.8%)
  注册    : 2024-08-11 (843 天)
  签到    : ○ 今日已签到（累计未变，已是 3860 MB）

==============================================================
汇总: 成功 0 个 | 已签到 1 个 | 失败 0 个 | 共 +0 MB
==============================================================
```

四种状态：

| 状态 | 含义 |
|---|---|
| ✅ 签到成功 | `sign_reward` 增加了 |
| ○ 今日已签到 | `sign_reward` 没变 |
| ❌ 签到失败 | 401 / 网络错误 / cookie 不全 |
| ⚠️ 状态未知 | 签到提交了但复查失败 |

---

## 签到奖励规则（App 实测）

| 天数 | 基础奖励 | 会员奖励 |
|---|---|---|
| 第 1 天 | 20 MB | 80 MB |
| 第 2 天 | 40 MB | 160 MB |
| 第 3 天 | 20 MB | 80 MB |
| 第 4 天 | 20 MB | 80 MB |
| 第 5 天 | 20 MB | 80 MB |
| 第 6 天 | 20 MB | 80 MB |
| 第 7 天 | 100 MB | 924 MB |

普通用户只能拿基础奖励，会员才能拿加倍奖励。

---

## 常见问题

**Q: 为什么签到返回 200 但空间没增加？**

今天已经签过了。签到接口对"已签到"也返回 200 + `data:{}`，所以必须看 `sign_reward` 变化。

**Q: 401 require login [guest] 怎么办？**

Cookie 过期。重新从浏览器获取，重点检查 `__puus`。

**Q: 提示 Cookie 不完整？**

缺 `ctoken` / `__pus` / `__puus` / `__uid` 中的某一项。四项都要。

**Q: 能用 `drive-m.quark.cn` 吗？**

实测不行。`fr=android` 返回 401，`fr=pc` 返回 200 但 `data:{}` 空壳。只用 `pan.quark.cn`。

**Q: 昵称怎么不显示？**

先确认 cookie 里的 `__pus`、`__puus`、`__uid` 是否完整。昵称来自 `/account/info`，该接口需要完整登录态。取不到时会降级显示 `__uid` 脱敏值，不影响签到。

---

## 技术细节

### 为什么需要 `X-CSRF-TOKEN`

夸克后端对所有 POST 请求校验 CSRF。头值取自 cookie 里的 `ctoken`。

```
不带 X-CSRF-TOKEN → 403 Forbidden (Invalid CORS request)
带   X-CSRF-TOKEN → 200
```

### 请求头

```
Cookie:          ctoken=...; __pus=...; __puus=...; __uid=...
User-Agent:      Quark/7.14.2.872 (Android)
Referer:         https://pan.quark.cn/
Origin:          https://pan.quark.cn
X-CSRF-TOKEN:    <ctoken 的值>
Content-Type:    application/json;charset=UTF-8   (POST)
```

### 数据单位

| 字段 | 单位 | 换算 |
|---|---|---|
| `sign_reward` | 字节 | ÷1048576 = MB |
| `total_capacity` | 字节 | ÷1073741824 = GB |
| `use_capacity` | 字节 | ÷1073741824 = GB |

---

## 文件说明

| 文件 | 说明 |
|---|---|
| `quark_signin.py` | 主脚本，零依赖 |
| `.github/workflows/quark_signin.yml` | GitHub Actions 配置 |
| `quark-cookie-extension.zip` | Chrome/Edge 扩展，一键取 cookie |
| `.quark_state.json` | 状态文件（自动生成，记录每日签到结果） |

## 免责声明

仅供学习研究。使用自动化脚本可能违反服务条款，风险自负。
