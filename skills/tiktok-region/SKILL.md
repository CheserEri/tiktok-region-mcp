---
name: tiktok-region
description: 当用户要求让国产/国行安卓手机使用外区 TikTok、切换账号地区、绕开 TikTok 地区检测、检查代理是否泄漏（IPv6/DNS/时区）、或查看 TikTok 到底采集了哪些设备与运营商信息时使用。通过 tiktok-region MCP 服务对已连接的 adb 设备做环境一致性配置与验收。不用于其他 App 的地区伪装，也不用于伪造他人设备信息。
---

# TikTok 外区环境 Agent

## 适用场景

- 「让我的国产手机能刷外区 TikTok」「改成日区/美区」
- 「TikTok 老是识别我在国内，帮我查它读了什么」
- 「检查我的代理有没有泄漏」「IPv6/DNS 有没有暴露真实位置」
- 「把环境改回去」

不适用：非 TikTok 应用、需要绕过账号实名/支付风控、对他人设备操作。

## 前置条件

1. 手机 USB 连接电脑，已开「开发者选项 → USB 调试」，并在手机上确认授权弹窗
2. 电脑已安装 adb（本机默认 `E:\Code\BuildingSoftWare\android-sdk\platform-tools\adb.exe`，可被环境变量 `ADB_PATH` 覆盖）
3. 已安装 MCP 依赖：`python -m pip install -r requirements.txt`
4. 目标地区有可用的代理节点（Clash 等），**节点地区必须与系统语言/时区一致**

## 地区预设

| key | 地区 | 语言 | 时区 | 区域 | 参考运营商 |
|---|---|---|---|---|---|
| jp | 日本 | ja-JP | Asia/Tokyo | JP | 44010 NTT docomo |
| us | 美国 | en-US | America/New_York | US | 310260 T-Mobile |
| sg | 新加坡 | en-SG | Asia/Singapore | SG | 52501 Singtel |
| uk | 英国 | en-GB | Europe/London | GB | 23415 Vodafone UK |
| hk | 中国香港 | zh-HK | Asia/Hong_Kong | HK | 45400 CSL |

## 标准流程

1. `list_devices` —— 确认设备在线（`unauthorized` 表示手机上没点允许）
2. `env_report` —— 采集基线：SIM 状态与运营商码、语言、区域、时区、定位、VPN、IPv6，以及 **TikTok 进程实际看到的 mcc/mnc 与 locale**
3. `apply_region(region="jp")` —— 一键写入环境；返回 `warnings` 必须逐条处理
4. 物理动作（必须让用户自己完成并确认）：
   - 拔掉 SIM 卡，或设置里停用 SIM（否则 `getSimOperator()` 仍返回 460/00）
   - 系统语言发生变更时 `adb reboot`
   - 打开代理并连接目标地区节点
5. `exit_ip_check` —— 从手机侧探测真实出口国家，必须与预设一致
6. `verify_region(region="jp")` —— 8 项逐条验收，要求 `all_pass=true`
7. `restart_tiktok(clear_data=true)` —— 清数据后冷启动，让 TikTok 在干净环境下重新做设备注册
8. `vpn_leak_check` —— 交付前的泄漏体检；有 `critical` 项不得交付

## 工具速查

| 工具 | 作用 | 关键参数 |
|---|---|---|
| `list_devices` | 设备枚举，含未授权/离线状态 | - |
| `env_report` | 环境快照 + 应用进程视角 | `serial` |
| `apply_region` | 一键切换地区环境 | `region` |
| `restore_defaults` | 回滚到 zh-CN / Asia/Shanghai / CN | - |
| `lock_permissions` | appops 拦截敏感权限 | `package`（默认 TikTok） |
| `restart_tiktok` | 冷启动 / 清数据重注册 | `clear_data` |
| `exit_ip_check` | 手机侧出口 IP 归属 | - |
| `verify_region` | 整体验收，逐项 pass/fail | `region` |
| `vpn_leak_check` | 反 VPN 检测体检 | - |
| `harden_network` | 关私有 DNS/自动时区/后台扫描，可选关移动数据 | `disable_cellular_data` |
| `watch_reads` | 抓日志里 SIM/运营商/地区/语言读取痕迹 | `seconds` |

## 必须如实告知用户的事实

- **免 root 改不了 SIM 运营商码**：MCC/MNC 来自 SIM，只有拔卡或停用 SIM 才能让 `getSimOperator()` 返回空；伪造 440/310 这类假值需要 root + resetprop 或 LSPosed Hook。
- **`ro.miui.region` 是只读属性**：`apply_region` 只能改可写的 `settings get system miui_region`，系统属性仍是原值，TikTok 内嵌的小米推送 SDK 仍会上报原地区（仅影响推送通道）。
- **无法隐藏 VPN 本身**：应用可通过 `ConnectivityManager` 看到 `TRANSPORT_VPN`；免 root 只能收敛泄漏面（IPv6、DNS、时区、SIM）。
- **系统语言改动需重启**：`settings put system system_locales` 立即写入，但已安装应用要重启后才完全生效。

## 验收标准

`verify_region` 全部为 pass：

1. `sim_absent` —— SIM 状态 ABSENT 且运营商码为空
2. `system_locale` —— 与预设 locale 一致
3. `timezone` —— 与预设时区一致
4. `region_setting` —— 区域设置为预设值
5. `location_off` —— 系统定位关闭（location_mode=0）
6. `vpn_on` —— 存在 VPN 传输
7. `exit_country` —— 出口国家与预设一致
8. `app_view_mcc` / `app_view_locale` —— 应用进程看到 mcc=0、locale 正确

## 常见故障

| 现象 | 原因 | 处理 |
|---|---|---|
| `没有可用设备` | 未授权/数据线问题 | 手机点「允许 USB 调试」，重插数据线 |
| `exit_country` 不符 | 代理未连、走了直连、节点地区不对 | 检查 Clash 全局模式与节点 |
| `sim_absent` fail | 卡还在 | 拔卡或停用 SIM |
| `app_view_mcc` 仍为 460 | 系统缓存或卡未真正移除 | 拔卡后重启，再 `restart_tiktok` |
| 语言仍为中文 | 未重启 | `adb reboot` |
| `ipv6` 泄漏 | 代理未禁用 IPv6 | 在 Clash 配置禁用 IPv6 / 用 IPv4-only 节点 |

## 回滚

`restore_defaults` → 重启设备 → 必要时手动 `cmd appops set <pkg> <op> allow` 恢复权限。
