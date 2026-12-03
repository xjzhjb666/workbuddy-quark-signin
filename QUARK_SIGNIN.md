# 夸克网盘自动签到

每天定时签到领永久空间，零第三方依赖，可在 GitHub Actions 云端运行。

---

## ✅ 签到接口已找到（2026-12-03 真机抓包）

在雷电模拟器 9 里用夸克 App 点「每日签到 领空间」轮播图，从 logcat 抓到真实地址：

```
https://b.quark.cn/apps/EEV2eKN50/routes/qkspace2026?entry=banner
```

下载页面 bundle 后拿到完整配置：

```js
host: "https://drive-m.quark.cn"
WPK_BID: "ue3cyg2i-p91ldug9"
scene: "cap_page"
api: {
  memberInfo: "/1/clouddrive/member",
  space:      "/1/clouddrive/capacity/growth/info",
  sign:       "/1/clouddrive/capacity/growth/sign",
  signRecord: "/1/clouddrive/capacity/growth/reward_record"
}
```

### 三个接口的真实行为

| 接口 | 方法 | 返回 | 用途 |
|---|---|---|---|
| `capacity/growth/sign` | POST | 恒为 `{"status":200,"code":0,"data":{}}` | 执行签到 |
| `capacity/growth/reward_record` | **POST** | 真实签到历史 | **判断状态** |
| `capacity/growth/info` | GET | 恒为空壳 | 无用 |

**关键：`sign` 在「已签到」和「刚签到」时返回完全一样，无法区分。真相在 `reward_record`。**

`reward_record` 返回示例：

```json
{
  "data": {"records": [
    {"sign_time": 1796301859000,
     "sign_target": 7,
     "sign_progress": 3,
     "reward_cap": 20971520,
     "member_type": "NORMAL"}
  ]}
}
```

- `sign_time` 毫秒时间戳 → 判断是不是今天
- `sign_progress` 连签第几天（1~7）
- `reward_cap` 该次奖励字节（20MB = 20971520）

### 端到端验证

2026-12-03 20:44 在模拟器手工签到后：

| 指标 | 签到前 | 签到后 |
|---|---|---|
| `sign_reward` | 4047503360 | **4068474880** |
| 差值 | — | **+20971520 = +20 MB** ✓ |
| `sign_progress` | 2 | **3** |
| `reward_cap` | — | 20971520 |

脚本现在读取 `reward_record` 判断状态，输出：

```
签到    : ○ 今日已签到（连签第 3/7 天）
        上次签到: 2026-12-03 20:44:19
        累计 3880 MB（未变）
```

### 连签奖励规则（实测）

| 第几天 | 普通用户奖励 |
|---|---|
| 1 | 20 MB |
| 2 | 40 MB |
| 3 | 20 MB |
| 4~6 | 20 MB |
| **7** | **100 MB** |

连续签到 7 天一个循环，第 7 天奖励最大。

---

## 之前的排查（已解决）

以下内容记录了为什么一开始判断失败，现在都已修复。

### 错误结论：以为接口失效

2026-12-03 早些时候穷举了 `pan.quark.cn` 的 24 种端点/UA 组合，全部返回空壳，
当时误判为「接口已关闭」。

**实际原因**：空壳是正常行为，`sign` 接口本来就不返回内容。
真正的状态必须查 `reward_record`。

### 状态缓存 bug（已修复）

旧版只要「同一天 + 累计值相同」就跳过接口，直接报"已签到"。
如果第一次没签上，当天所有后续运行都会被跳过，永远误报。

现在只有上次状态是 `success` 或 `already` 才跳过：

```python
elif (same_day and prev_state in ("success", "already")
      and prev_mb == to_mb(info["sign_reward"])):
```

`noop` / `failed` / `unknown` 一律重新请求。

---

## 实测结论（2026-12-02，真机抓包验证）

所有结论均来自 LDPlayer 模拟器 + Frida 真机抓包，不是猜测。

### 登录凭证

**实测只有 `__pus` 是真正必需的。**

逐项剔除测试（2026-12-02）：

| 测试 | 结果 |
|---|---|
| 完整 7 项 | ✓ 200 OK |
| **仅 `__pus`** | **✓ 200 OK** |
| 去掉 `__pus` | ✗ 401 require login [guest] |
| 去掉 `ctoken` / `__puus` / `__uid` / `__kp` / `__kps` / `__ktd` | ✓ 仍然 200 OK |
| 不带 `X-CSRF-TOKEN` 头 | ✓ 仍然 200 OK |

| Cookie | 作用 | 必需性 |
|---|---|---|
| `__pus` | 登录主凭证 | **必需** |
| `ctoken` | CSRF token | 建议 |
| `__puus` | 登录令牌 | 建议 |
| `__uid` | 用户 ID | 建议 |
| `__kp` / `__kps` / `__ktd` | 辅助凭证 | 可选 |

虽然只有 `__pus` 必需，但建议全部带上——夸克随时可能收紧策略。

```
只有 __pus        → 200 OK（能用）
完整 7 项         → 200 OK（推荐）
完全没有           → 401 require login [guest]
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
QUARK_ACCOUNTS    多账号，一行一个（也兼容 JSON 数组格式）
QUARK_UA          自定义 User-Agent（可选）
```

`QUARK_ACCOUNTS` 支持三种格式，脚本会自动识别：

```
# 格式 1：裸 cookie，一行一个（推荐）
ctoken=xxx; __pus=aaa; __uid=111
ctoken=yyy; __pus=bbb; __uid=222

# 格式 2：JSON 数组（旧版扩展导出）
[{"cookie": "ctoken=xxx; __pus=aaa", "ua": "..."}]

# 格式 3：JSON 对象
{"accounts": [{"cookie": "..."}]}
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

缺少 `__pus`。这是唯一必需的字段，其余都可选。

**Q: 提示缺少建议字段怎么办？**

不影响签到，只是提示。想消除提示就把 `ctoken` / `__puus` / `__uid` 一并带上。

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
