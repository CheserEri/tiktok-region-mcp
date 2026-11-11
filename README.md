# tiktok-region-mcp

把「让国产手机跑外区 TikTok」这套环境配置流程，做成 Agent 可直接调用的 **MCP Server + Skill**。

不是 App。全部能力通过 adb 操作已连接的手机，由 Agent 决策、脚本执行、结果回传。

## 能力边界（重要）

| 能力 | 免 root | 需要 root |
|---|---|---|
| 改系统语言 / 时区 / 区域设置 | ✅ | - |
| 关闭定位、WiFi/蓝牙后台扫描 | ✅ | - |
| appops 拦截电话状态/定位/联系人等权限 | ✅ | - |
| 探测真实出口 IP、检 IPv6/DNS 泄漏 | ✅ | - |
| 清 TikTok 数据并在干净环境下重新注册 | ✅ | - |
| 消除 SIM 运营商码（MCC/MNC） | 需拔卡或停用 SIM | 可 resetprop 伪造 |
| 改 `ro.miui.region` 只读属性 | ❌ | ✅ |
| 隐藏 VPN 接口本身 | ❌ | ✅（LSPosed Hook） |

## 安装

```powershell
python -m pip install -r requirements.txt
```

## 接入 Trae / 任意 MCP 客户端

把 [mcp.example.json](mcp.example.json) 的 `mcpServers` 段合并进你的 MCP 配置（Trae 为项目根目录 `.trae/mcp.json` 或用户级 MCP 设置）。`ADB_PATH` 不填时会按 `ANDROID_HOME`、常见安装路径、`PATH` 顺序自动查找。

## 装 Skill

把 `skills/tiktok-region` 整个目录复制到 Trae 的用户 skills 目录：

```powershell
Copy-Item -Recurse -Force "E:\Code\Projects\tiktok-region-mcp\skills\tiktok-region" "$env:USERPROFILE\.trae-cn\skills\"
```

（`~/.trae-cn/skills` 不存在时先创建。）

## 自检

```powershell
python server.py --selftest      # 直接对已连接设备跑一遍快照 + 验收
python server.py                 # stdio 模式，供 MCP 客户端拉起
```

## 工具列表

| 工具 | 说明 |
|---|---|
| `list_devices` | 设备枚举（含 unauthorized / offline） |
| `env_report` | 环境快照 + TikTok 进程视角（mcc/mnc、locale） |
| `apply_region` | 一键切换地区预设（jp/us/sg/uk/hk） |
| `restore_defaults` | 回滚国内默认 |
| `lock_permissions` | appops 拦截敏感权限 |
| `restart_tiktok` | 冷启动 / 清数据重注册 |
| `exit_ip_check` | 手机侧真实出口归属 |
| `verify_region` | 8 项整体验收 |
| `vpn_leak_check` | 反 VPN 检测体检 |
| `harden_network` | 收敛网络泄漏面 |
| `watch_reads` | 抓日志里的 SIM/运营商/地区读取痕迹 |

## 目录结构

```
tiktok-region-mcp/
├── server.py                      # MCP Server（单文件，11 个工具）
├── regions.json                   # 地区预设
├── requirements.txt               # mcp>=2
├── mcp.example.json               # MCP 客户端配置示例
├── skills/
│   └── tiktok-region/SKILL.md     # Agent 技能：触发条件 + SOP + 验收标准
└── README.md
```

## 典型调用顺序

`list_devices` → `env_report` → `apply_region("jp")` →（用户拔卡 / 重启 / 开代理）→ `exit_ip_check` → `verify_region("jp")` → `restart_tiktok(clear_data=true)` → `vpn_leak_check`
