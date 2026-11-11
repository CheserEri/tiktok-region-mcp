#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TikTok 区域环境 Agent —— MCP Server

把「国产手机跑外区 TikTok」所需的环境一致性配置与反 VPN 检测能力
封装成 MCP 工具，通过 adb 操作已连接的安卓设备。

能力边界（务必如实告知用户）：
  - 免 root 只能「消除」中国信号（拔卡 + 改语言/时区/区域 + 拦权限），
    不能凭空伪造 SIM 运营商码；
  - 系统只读属性 ro.miui.region 无 root 改不了；
  - 无法隐藏 VPN 存在本身，只能做泄漏面收敛与一致性校验。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from mcp.server.mcpserver import MCPServer

BASE = Path(__file__).resolve().parent
TIKTOK = "com.zhiliaoapp.musically"
REGIONS: dict = json.loads((BASE / "regions.json").read_text(encoding="utf-8"))

# 需要在 TikTok 上拦截的敏感操作（返回空/拒绝，不返回真实值）
SENSITIVE_OPS = [
    "READ_PHONE_STATE",
    "READ_PHONE_NUMBERS",
    "FINE_LOCATION",
    "COARSE_LOCATION",
    "READ_CONTACTS",
    "READ_SMS",
    "RECEIVE_SMS",
    "GET_ACCOUNTS",
    "NEARBY_WIFI_DEVICES",
    "ACCESS_MEDIA_LOCATION",
    "READ_CALL_LOG",
    "CAMERA",
    "RECORD_AUDIO",
]

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


# --------------------------------------------------------------------------
# adb 基础设施
# --------------------------------------------------------------------------

def _find_adb() -> str | None:
    """按 ADB_PATH → ANDROID_HOME → 常见路径 → PATH 的顺序定位 adb。"""
    env = os.environ.get("ADB_PATH")
    if env and Path(env).exists():
        return env
    candidates: list[Path] = []
    for root in (os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT")):
        if root:
            candidates.append(Path(root) / "platform-tools" / "adb.exe")
            candidates.append(Path(root) / "platform-tools" / "adb")
    candidates += [
        Path(r"E:\Code\BuildingSoftWare\android-sdk\platform-tools\adb.exe"),
        Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk" / "platform-tools" / "adb.exe",
        Path(r"C:\platform-tools\adb.exe"),
    ]
    for c in candidates:
        if c.exists():
            return str(c)
    return shutil.which("adb")


ADB = _find_adb()


def _run(args: list[str], timeout: int = 60) -> tuple[int, str, str]:
    if not ADB:
        raise RuntimeError("未找到 adb。请设置环境变量 ADB_PATH，或将 platform-tools 加入 PATH。")
    p = subprocess.run(
        [ADB, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
    )
    return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()


def _scan_devices() -> tuple[list[dict], list[str]]:
    """返回 (已授权设备, 异常状态行)，异常状态用于给出更准确的排障提示。"""
    _, out, _ = _run(["devices", "-l"])
    devices, abnormal = [], []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 2:
            continue
        if parts[1] == "device":
            info: dict = {"serial": parts[0]}
            for token in parts[2:]:
                if ":" in token:
                    k, v = token.split(":", 1)
                    info[k] = v
            devices.append(info)
        else:
            abnormal.append(f"{parts[0]} ({parts[1]})")
    return devices, abnormal


def _serials(wait_seconds: float = 0.0) -> list[dict]:
    """读取设备列表；wait_seconds 用于容忍 adb 服务刚启动时的枚举延迟。"""
    deadline = time.time() + max(0.0, wait_seconds)
    while True:
        devices, _ = _scan_devices()
        if devices or time.time() >= deadline:
            return devices
        time.sleep(1)


def _serial(serial: str | None = None) -> str:
    devices = _serials(wait_seconds=3.0)
    if not devices:
        _, abnormal = _scan_devices()
        if abnormal:
            raise RuntimeError(
                "设备存在但未就绪：" + ", ".join(abnormal)
                + "。请在手机上确认「允许 USB 调试」弹窗，或重新拔插数据线。"
            )
        raise RuntimeError("没有可用设备。请 USB 连接手机，开启「USB 调试」并在手机上点「允许」。")
    available = [d["serial"] for d in devices]
    if serial:
        if serial not in available:
            raise RuntimeError(f"设备 {serial} 不在线，当前在线：{available}")
        return serial
    return available[0]


def _sh(serial: str, cmd: str, timeout: int = 60) -> str:
    _, out, err = _run(["-s", serial, "shell", cmd], timeout=timeout)
    return out if out else err


def _dump(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


# --------------------------------------------------------------------------
# 设备探测
# --------------------------------------------------------------------------

PROBES = {
    "model": "getprop ro.product.model",
    "brand": "getprop ro.product.brand",
    "android": "getprop ro.build.version.release",
    "sdk": "getprop ro.build.version.sdk",
    "sim_state": "getprop gsm.sim.state",
    "sim_numeric": "getprop gsm.sim.operator.numeric",
    "net_numeric": "getprop gsm.operator.numeric",
    "sim_alpha": "getprop gsm.sim.operator.alpha",
    "net_alpha": "getprop gsm.operator.alpha",
    "system_locales": "settings get system system_locales",
    "persist_locale": "getprop persist.sys.locale",
    "ro_locale": "getprop ro.product.locale",
    "miui_region": "settings get system miui_region",
    "ro_miui_region": "getprop ro.miui.region",
    "timezone": "getprop persist.sys.timezone",
    "local_time": "date",
    "location_mode": "settings get secure location_mode",
    "wifi_scan": "settings get global wifi_scan_always_enabled",
    "ble_scan": "settings get global ble_scan_always_enabled",
    "auto_tz": "settings get global auto_time_zone",
    "private_dns": "settings get global private_dns_mode",
    "mobile_data": "settings get global mobile_data",
    "airplane": "settings get global airplane_mode_on",
    "tiktok_version": f"dumpsys package {TIKTOK} | grep -oE 'versionName=[^ ]+' | head -1",
    "tiktok_installed": f"pm list packages {TIKTOK}",
    "app_locales": f"cmd locale get-app-locales {TIKTOK}",
    "vpn_count": "dumpsys connectivity | grep -c 'Transports: VPN'",
    "app_override": (
        r"dumpsys activity activities | sed -n '/" + TIKTOK + r"/,+40p' "
        r"| grep -oE 'mOverrideConfig=\{[^}]*\}' | head -1"
    ),
    "ipv6_global": "ip -6 addr show scope global 2>/dev/null | grep inet6",
    "tun_link": "ip -o link show 2>/dev/null | grep -E 'tun|clash' | head -3",
    "dns": "getprop net.dns1; getprop net.dns2",
    "perm_state": (
        f"dumpsys package {TIKTOK} | grep -E "
        "'READ_PHONE_STATE|ACCESS_FINE_LOCATION|READ_CONTACTS' | grep granted"
    ),
}


def _probe(serial: str) -> dict:
    cmd = "; ".join(f'echo "@@{k}@@"; {v}' for k, v in PROBES.items())
    raw = _sh(serial, cmd, timeout=90)
    result: dict = {}
    current = None
    for line in raw.splitlines():
        m = re.match(r"^@@(\w+)@@$", line.strip())
        if m:
            current = m.group(1)
            result[current] = ""
        elif current is not None:
            line = line.strip()
            if line:
                result[current] = f"{result[current]}\n{line}".strip()
    return result


def _app_view(override: str) -> dict:
    """解析 mOverrideConfig，拿到应用进程实际看到的 mcc/mnc 与 locale。"""
    view: dict = {"mcc": None, "mnc": None, "locale": None}
    if not override:
        return view
    m = re.search(r"\?mcc(\d+)mnc(\d*)", override)
    if m:
        view["mcc"] = m.group(1)
        view["mnc"] = m.group(2)
    loc = re.search(r"\[([A-Za-z]{2,3})[-_]([A-Za-z]{2})\]", override)
    if loc:
        view["locale"] = f"{loc.group(1)}-{loc.group(2)}"
    return view


def _env_report(serial: str | None = None) -> dict:
    sn = _serial(serial)
    p = _probe(sn)
    view = _app_view(p.get("app_override", ""))
    report = {
        "serial": sn,
        "adb": ADB,
        "device": {
            "model": p.get("model"),
            "brand": p.get("brand"),
            "android": p.get("android"),
            "sdk": p.get("sdk"),
        },
        "sim": {
            "state": p.get("sim_state"),
            "sim_operator_numeric": p.get("sim_numeric") or None,
            "network_operator_numeric": p.get("net_numeric") or None,
            "sim_carrier": p.get("sim_alpha") or None,
            "network_carrier": p.get("net_alpha") or None,
        },
        "locale": {
            "system_locales": p.get("system_locales"),
            "persist_sys_locale": p.get("persist_locale"),
            "ro_product_locale": p.get("ro_locale"),
            "tiktok_app_locales": p.get("app_locales"),
        },
        "region": {
            "settings_miui_region": p.get("miui_region"),
            "ro_miui_region": p.get("ro_miui_region"),
        },
        "time": {
            "timezone": p.get("timezone"),
            "local_time": p.get("local_time"),
            "auto_time_zone": p.get("auto_tz"),
        },
        "privacy": {
            "location_mode": p.get("location_mode"),
            "wifi_scan_always": p.get("wifi_scan"),
            "ble_scan_always": p.get("ble_scan"),
            "tiktok_permissions_granted": (p.get("perm_state") or "").splitlines(),
        },
        "tiktok": {
            "installed": bool(p.get("tiktok_installed")),
            "version": (p.get("tiktok_version") or "").replace("versionName=", "") or None,
        },
        "app_process_view": view,
        "network": {
            "vpn_established": (p.get("vpn_count") or "0").strip() not in ("0", ""),
            "vpn_network_count": int((p.get("vpn_count") or "0").strip() or 0),
            "ipv6_global": (p.get("ipv6_global") or "").splitlines(),
            "tun": (p.get("tun_link") or "").splitlines(),
            "dns": (p.get("dns") or "").splitlines(),
            "private_dns_mode": p.get("private_dns"),
        },
    }
    return report


# --------------------------------------------------------------------------
# 操作类
# --------------------------------------------------------------------------

def _apply_region(region: str, serial: str | None = None) -> dict:
    key = (region or "").lower()
    if key not in REGIONS:
        raise RuntimeError(f"未知地区 {region}，可选：{', '.join(REGIONS)}")
    rg = REGIONS[key]
    sn = _serial(serial)

    before = _probe(sn)
    steps: list[dict] = []

    def step(name: str, cmd: str) -> None:
        out = _sh(sn, cmd)
        steps.append({"step": name, "cmd": cmd, "output": out[:200]})

    step("auto_time_zone_off", "settings put global auto_time_zone 0")
    step("set_timezone", f"cmd alarm set-timezone {rg['timezone']}")
    step("set_system_locales", f"settings put system system_locales {rg['locale']}")
    step("set_miui_region", f"settings put system miui_region {rg['miui_region']}")
    step("set_app_locales", f"cmd locale set-app-locales {TIKTOK} --locales {rg['locale']}")
    step("location_off", "settings put secure location_mode 0")
    step("wifi_scan_off", "settings put global wifi_scan_always_enabled 0")
    step("ble_scan_off", "settings put global ble_scan_always_enabled 0")

    for op in SENSITIVE_OPS:
        _sh(sn, f"cmd appops set {TIKTOK} {op} ignore")

    after = _probe(sn)
    locale_changed = (before.get("system_locales") or "") != (after.get("system_locales") or "")

    warnings: list[str] = []
    if (after.get("sim_state") or "").upper().find("READY") >= 0 or after.get("sim_numeric"):
        warnings.append(
            "SIM 仍在线（sim_state 含 READY 或存在运营商码）。免 root 方案必须拔卡或停用 SIM，"
            "否则抖音/TikTok 仍能通过 getSimOperator() 读到 MCC/MNC。"
        )
    if (after.get("vpn_count") or "0").strip() in ("0", ""):
        warnings.append("VPN 未建立（TRANSPORT_VPN 为 0）。请先在 Clash 选目标地区节点并开启。")
    if locale_changed:
        warnings.append("系统语言已改动，需重启设备（adb reboot）才会对已安装应用完全生效。")

    return {
        "region": key,
        "region_name": rg["name"],
        "locale": rg["locale"],
        "timezone": rg["timezone"],
        "miui_region": rg["miui_region"],
        "expected_exit_country": rg["exit_country"],
        "steps": steps,
        "after": {
            "system_locales": after.get("system_locales"),
            "timezone": after.get("timezone"),
            "miui_region": after.get("miui_region"),
            "location_mode": after.get("location_mode"),
            "sim_state": after.get("sim_state"),
            "app_process_view": _app_view(after.get("app_override", "")),
        },
        "warnings": warnings,
        "next": [
            "设备若刚改语言，执行 adb reboot 并等待开机",
            "确认 Clash 已连接目标地区节点后调用 exit_ip_check 校验出口",
            "调用 verify_region 做整体验收，再 restart_tiktok(clear_data=true) 重新首次注册",
        ],
    }


def _restore_defaults(serial: str | None = None) -> dict:
    sn = _serial(serial)
    steps = []
    for name, cmd in [
        ("auto_time_zone_on", "settings put global auto_time_zone 1"),
        ("timezone", "cmd alarm set-timezone Asia/Shanghai"),
        ("system_locales", "settings put system system_locales zh-CN"),
        ("miui_region", "settings put system miui_region CN"),
        ("app_locales_clear", f"cmd locale set-app-locales {TIKTOK} --locales ''"),
        ("location_mode", "settings put secure location_mode 3"),
        ("wifi_scan_on", "settings put global wifi_scan_always_enabled 1"),
        ("ble_scan_on", "settings put global ble_scan_always_enabled 1"),
    ]:
        steps.append({"step": name, "output": _sh(sn, cmd)[:200]})
    return {
        "restored": True,
        "steps": steps,
        "note": "语言与区域回滚需重启设备才完全生效；appops 权限拦截未撤销（如需恢复可手动 cmd appops set 回 allow）。",
    }


def _lock_permissions(package: str | None = None, serial: str | None = None) -> dict:
    sn = _serial(serial)
    pkg = package or TIKTOK
    ops = []
    for op in SENSITIVE_OPS:
        out = _sh(sn, f"cmd appops set {pkg} {op} ignore")
        ops.append({"op": op, "output": out or "ok"})
    granted = _sh(sn, f"dumpsys package {pkg} | grep -E 'granted=true' | grep -Ei 'PHONE|LOCATION|CONTACT|SMS|ACCOUNT|CAMERA|MICROPHONE'")
    return {
        "package": pkg,
        "ops_locked": [o["op"] for o in ops],
        "still_granted": granted.splitlines(),
        "note": "appops ignore 会让这些 API 返回空值/拒绝访问，但不会伪造出假值。",
    }


def _restart_tiktok(clear_data: bool = False, wait_seconds: int = 20, serial: str | None = None) -> dict:
    sn = _serial(serial)
    _sh(sn, f"am force-stop {TIKTOK}")
    cleared = False
    if clear_data:
        cleared = "Success" in _sh(sn, f"pm clear {TIKTOK}")
    _sh(sn, f"monkey -p {TIKTOK} -c android.intent.category.LAUNCHER 1")
    time.sleep(max(5, wait_seconds))
    top = _sh(sn, "dumpsys activity activities | grep -oE 'topResumedActivity=.*' | head -1")
    return {
        "data_cleared": cleared,
        "top_activity": top,
        "hint": "首次启动会请求通知权限，选择「拒绝」可减少一处指纹；之后确认登录页显示目标地区。",
    }


# --------------------------------------------------------------------------
# 校验类
# --------------------------------------------------------------------------

def _exit_ip(serial: str | None = None) -> dict:
    sn = _serial(serial)
    cmd = (
        "(printf 'GET /json HTTP/1.0\\r\\nHost: ip-api.com\\r\\n\\r\\n'; sleep 3) | nc ip-api.com 80"
    )
    last_err = ""
    for _ in range(2):
        raw = _sh(sn, cmd, timeout=30)
        for candidate in reversed(re.findall(r"\{.*?\}", raw, re.S)):
            try:
                data = json.loads(candidate)
            except json.JSONDecodeError:
                continue
            if data.get("country"):
                return {
                    "ok": True,
                    "country": data.get("country"),
                    "country_code": data.get("countryCode"),
                    "region": data.get("regionName"),
                    "city": data.get("city"),
                    "timezone": data.get("timezone"),
                    "isp": data.get("isp"),
                    "ip": data.get("query"),
                }
        last_err = raw[:200]
    return {"ok": False, "error": "出口探测失败（VPN 未连接或节点不通）", "raw": last_err}


def _verify_region(region: str = "jp", serial: str | None = None) -> dict:
    key = (region or "jp").lower()
    rg = REGIONS.get(key)
    if not rg:
        raise RuntimeError(f"未知地区 {region}，可选：{', '.join(REGIONS)}")
    sn = _serial(serial)
    p = _probe(sn)
    view = _app_view(p.get("app_override", ""))
    exit_info = _exit_ip(sn)

    sim_state = (p.get("sim_state") or "").upper()
    checks = []

    def check(name: str, actual, expected: str, ok: bool, hint: str = "") -> None:
        checks.append({"check": name, "actual": actual, "expected": expected, "pass": bool(ok), "hint": hint})

    sim_ok = "ABSENT" in sim_state and not (p.get("sim_numeric") or "").strip()
    check(
        "sim_absent", {"state": p.get("sim_state"), "numeric": p.get("sim_numeric") or ""},
        "SIM ABSENT 且运营商码为空", sim_ok,
        "拔卡或设置里停用 SIM，否则 getSimOperator() 仍返回中国 MCC/MNC",
    )
    check("system_locale", p.get("system_locales"), rg["locale"], (p.get("system_locales") or "") == rg["locale"],
          "改完语言需重启设备才对已装应用生效")
    check("timezone", p.get("timezone"), rg["timezone"], (p.get("timezone") or "") == rg["timezone"])
    check("region_setting", p.get("miui_region"), rg["miui_region"], (p.get("miui_region") or "") == rg["miui_region"],
          "ro.miui.region 为只读属性，免 root 无法修改，此项仅校验可写设置")
    check("location_off", p.get("location_mode"), "0", (p.get("location_mode") or "").strip() == "0")
    check("vpn_on", p.get("vpn_count"), ">0", int((p.get("vpn_count") or "0").strip() or 0) > 0)
    check("exit_country", exit_info.get("country"), rg["exit_country"],
          (exit_info.get("country") or "") == rg["exit_country"],
          "切换 Clash 节点到目标地区，或检查是否走了直连")
    check("app_view_mcc", f"mcc={view['mcc']} mnc={view['mnc']}", "mcc=0 mnc=(空)",
          view["mcc"] in ("0", None),
          "应用进程仍能看到运营商码，说明 SIM 未真正移除")
    expected_loc = rg["locale"].replace("-", "_")
    check("app_view_locale", view["locale"], expected_loc.replace("_", "-"),
          (view["locale"] or "").replace("-", "_") == expected_loc,
          "若为空说明 TikTok 未在前台运行，先启动应用再验收；语言不符则需重启或重装应用")

    passed = sum(1 for c in checks if c["pass"])
    return {
        "region": key,
        "region_name": rg["name"],
        "passed": f"{passed}/{len(checks)}",
        "all_pass": passed == len(checks),
        "checks": checks,
        "exit": exit_info,
        "failed": [c["check"] for c in checks if not c["pass"]],
    }


def _vpn_leak_check(serial: str | None = None) -> dict:
    sn = _serial(serial)
    p = _probe(sn)
    exit_info = _exit_ip(sn)
    ipv6 = [l.strip() for l in (p.get("ipv6_global") or "").splitlines() if l.strip()]
    tun = [l.strip() for l in (p.get("tun_link") or "").splitlines() if l.strip()]
    dns = [l.strip() for l in (p.get("dns") or "").splitlines() if l.strip()]
    vpn_on = int((p.get("vpn_count") or "0").strip() or 0) > 0
    sim_present = "ABSENT" not in (p.get("sim_state") or "").upper()

    issues: list[dict] = []

    def issue(level: str, title: str, detail: str, fix: str) -> None:
        issues.append({"level": level, "title": title, "detail": detail, "fix": fix})

    if not vpn_on:
        issue("critical", "VPN 未生效", "TRANSPORT_VPN 为 0，流量走本机网络", "打开 Clash 并连接目标地区节点")
    if ipv6:
        issue("critical", "IPv6 泄漏", "存在全局 IPv6 地址：" + " | ".join(ipv6[:3]),
              "在 Clash 配置中禁用 IPv6/使用 IPv4-only 节点；IPv6 会绕过 TUN 分流暴露真实出口")
    if sim_present:
        issue("critical", "SIM 仍在线", "gsm.sim.state=" + (p.get("sim_state") or "?"),
              "拔卡或停用 SIM，运营商 MCC/MNC 是 TikTok 判区最强信号之一")
    if (p.get("mobile_data") or "").strip() == "1" and sim_present:
        issue("warning", "移动数据仍开", "蜂窝数据开启，可能产生直连流量", "关闭移动数据，仅用 WiFi")
    if (p.get("private_dns") or "").strip() in ("hostname", "off", ""):
        pass
    if not dns:
        issue("info", "未读取到 DNS", "net.dns 属性为空（正常，Android 10+ 走 DNS-over-TLS/明文解析器）", "无需处理")
    if (p.get("auto_tz") or "").strip() == "1":
        issue("warning", "自动时区开启", "网络校时可能把时区改回本地", "settings put global auto_time_zone 0")
    if exit_info.get("ok") and exit_info.get("timezone"):
        if (p.get("timezone") or "") != exit_info["timezone"]:
            issue("warning", "时区与出口不一致",
                  f"本机 {p.get('timezone')} vs 出口 {exit_info['timezone']}",
                  "把时区改成与节点国家一致的 Olson 时区")
    for line in tun[:3]:
        m = re.search(r"mtu (\d+)", line)
        if m and int(m.group(1)) < 1400:
            issue("info", "TUN MTU 偏低", line, "VPN 特征之一，部分应用会据此判断；无 root 无法改变")

    return {
        "vpn_established": vpn_on,
        "exit": exit_info,
        "ipv6_global_count": len(ipv6),
        "tun": tun,
        "dns": dns,
        "issues": issues,
        "verdict": "pass" if not [i for i in issues if i["level"] == "critical"] else "fail",
        "limits": [
            "免 root 无法隐藏 VPN 接口本身（应用可用 ConnectivityManager 检测 TRANSPORT_VPN）",
            "免 root 无法关闭系统 IPv6 协议栈，只能靠代理端不分配 IPv6 或禁用 IPv6 出站",
        ],
    }


def _harden_network(disable_cellular_data: bool = False, serial: str | None = None) -> dict:
    sn = _serial(serial)
    steps = []
    for name, cmd in [
        ("private_dns_off", "settings put global private_dns_mode off"),
        ("auto_time_zone_off", "settings put global auto_time_zone 0"),
        ("wifi_scan_off", "settings put global wifi_scan_always_enabled 0"),
        ("ble_scan_off", "settings put global ble_scan_always_enabled 0"),
    ]:
        steps.append({"step": name, "output": _sh(sn, cmd)[:120]})
    if disable_cellular_data:
        steps.append({"step": "mobile_data_off", "output": _sh(sn, "settings put global mobile_data 0")[:120]})
    p = _probe(sn)
    return {
        "steps": steps,
        "ipv6_global_still_present": bool((p.get("ipv6_global") or "").strip()),
        "note": "IPv6 无法在免 root 下关闭，需要在 Clash 配置里禁用 IPv6；否则 IPv6 会绕过代理。",
    }


def _watch_reads(seconds: int = 15, clear_first: bool = True, serial: str | None = None) -> dict:
    sn = _serial(serial)
    if clear_first:
        _run(["-s", sn, "logcat", "-c"])
    time.sleep(max(3, min(seconds, 120)))
    _, out, _ = _run(["-s", sn, "logcat", "-d", "-v", "brief"], timeout=90)
    pattern = re.compile(
        r"sim|mcc|mnc|operator|carrier|country|region|locale|telephony|subscriber|imei|imsi",
        re.I,
    )
    hits, seen = [], set()
    for line in out.splitlines():
        if pattern.search(line) and line.strip() not in seen:
            seen.add(line.strip())
            hits.append(line.strip())
    return {
        "matched": len(hits),
        "lines": hits[-80:],
        "note": "这些是系统/应用日志里出现的与 SIM、运营商、地区、语言相关的读取痕迹，可作为取证材料。",
    }


# --------------------------------------------------------------------------
# MCP 工具注册
# --------------------------------------------------------------------------

mcp = MCPServer(
    "tiktok-region",
    version="0.1.0",
    instructions=(
        "国产手机跑外区 TikTok 的环境一致性工具集。典型顺序：list_devices → env_report → "
        "apply_region →（按提示重启/拔卡/开 Clash）→ exit_ip_check → verify_region → restart_tiktok。"
        "所有写入操作只作用于已连接设备；涉及拔卡、重启、登录等物理动作时，必须让用户确认后再继续。"
    ),
)


@mcp.tool()
def list_devices() -> str:
    """列出当前通过 adb 连接的安卓设备（serial / 机型 / 传输方式），并报告未授权或离线的设备。"""
    try:
        devices, abnormal = _scan_devices()
        return _dump({"adb": ADB, "count": len(devices), "devices": devices, "abnormal": abnormal})
    except Exception as e:  # noqa: BLE001
        return _dump({"error": str(e)})


@mcp.tool()
def env_report(serial: str | None = None) -> str:
    """采集设备的风控相关环境快照。

    返回 SIM 状态与运营商码、系统语言、区域设置、时区、定位开关、
    TikTok 权限授予情况、VPN 状态、IPv6 地址，以及 TikTok 进程实际看到的
    mcc/mnc 与 locale（这是判断「TikTok 认为你在哪」的直接证据）。
    """
    try:
        return _dump(_env_report(serial))
    except Exception as e:  # noqa: BLE001
        return _dump({"error": str(e)})


@mcp.tool()
def apply_region(region: str = "jp", serial: str | None = None) -> str:
    """把设备环境整体切换到指定地区预设（jp/us/sg/uk/hk）。

    设置自动时区关闭、系统时区、系统语言、区域设置、应用级语言，
    关闭系统定位与 WiFi/蓝牙后台扫描，并把 TikTok 的敏感权限全部 appops ignore。
    返回执行步骤、生效后状态与警告（例如 SIM 未拔、VPN 未连、需要重启）。
    """
    try:
        return _dump(_apply_region(region, serial))
    except Exception as e:  # noqa: BLE001
        return _dump({"error": str(e)})


@mcp.tool()
def restore_defaults(serial: str | None = None) -> str:
    """把语言/时区/区域/定位恢复为国内默认（zh-CN / Asia/Shanghai / CN / 高精度定位）。"""
    try:
        return _dump(_restore_defaults(serial))
    except Exception as e:  # noqa: BLE001
        return _dump({"error": str(e)})


@mcp.tool()
def lock_permissions(package: str | None = None, serial: str | None = None) -> str:
    """拦截指定应用（默认 TikTok）的电话状态、号码、定位、联系人、短信、账户等敏感权限。

    通过 appops 置为 ignore，让这些 API 返回空值而非真实数据。注意：SIM 运营商码
    （getSimOperator/getNetworkCountryIso）不需要权限，本工具拦不住。
    """
    try:
        return _dump(_lock_permissions(package, serial))
    except Exception as e:  # noqa: BLE001
        return _dump({"error": str(e)})


@mcp.tool()
def restart_tiktok(clear_data: bool = False, wait_seconds: int = 20, serial: str | None = None) -> str:
    """强制停止并重新启动 TikTok；clear_data=True 会清空应用数据，用于在新环境下重新首次注册。

    清数据会丢失当前设备的应用内状态（未登录账号无损失），登录前使用效果最佳。
    """
    try:
        return _dump(_restart_tiktok(clear_data, wait_seconds, serial))
    except Exception as e:  # noqa: BLE001
        return _dump({"error": str(e)})


@mcp.tool()
def exit_ip_check(serial: str | None = None) -> str:
    """从手机侧真实出口探测 IP 归属（国家/城市/时区/ISP），用于确认 VPN 分流是否生效。"""
    try:
        return _dump(_exit_ip(serial))
    except Exception as e:  # noqa: BLE001
        return _dump({"error": str(e)})


@mcp.tool()
def verify_region(region: str = "jp", serial: str | None = None) -> str:
    """按地区预设做整体验收：SIM 是否为空、语言/时区/区域是否一致、出口 IP 是否匹配、
    TikTok 进程看到的 mcc/mnc 与 locale 是否正确。返回逐项 pass/fail 与修复提示。"""
    try:
        return _dump(_verify_region(region, serial))
    except Exception as e:  # noqa: BLE001
        return _dump({"error": str(e)})


@mcp.tool()
def vpn_leak_check(serial: str | None = None) -> str:
    """反 VPN 检测体检：VPN 是否生效、IPv6 是否泄漏、SIM/移动数据是否暴露、
    自动时区是否回弹、出口与本地时区是否一致，并给出可执行的修复建议。"""
    try:
        return _dump(_vpn_leak_check(serial))
    except Exception as e:  # noqa: BLE001
        return _dump({"error": str(e)})


@mcp.tool()
def harden_network(disable_cellular_data: bool = False, serial: str | None = None) -> str:
    """收敛网络泄漏面：关闭私有 DNS、自动时区、WiFi/蓝牙后台扫描，
    可选关闭移动数据。IPv6 需在代理端处理（本工具会检测并提示）。"""
    try:
        return _dump(_harden_network(disable_cellular_data, serial))
    except Exception as e:  # noqa: BLE001
        return _dump({"error": str(e)})


@mcp.tool()
def watch_reads(seconds: int = 15, clear_first: bool = True, serial: str | None = None) -> str:
    """观察一段时间内的日志，筛出 SIM、运营商、地区、语言、IMEI/IMSI 等读取痕迹，
    用于核查 TikTok 到底在采集哪些信息。"""
    try:
        return _dump(_watch_reads(seconds, clear_first, serial))
    except Exception as e:  # noqa: BLE001
        return _dump({"error": str(e)})


# --------------------------------------------------------------------------
# 自检 / 入口
# --------------------------------------------------------------------------

def _selftest() -> None:
    print("== adb ==", ADB)
    print("== devices ==")
    print(_dump({"devices": _serials()}))
    print("== env_report ==")
    print(_dump(_env_report()))
    print("== verify_region(jp) ==")
    print(_dump(_verify_region("jp")))


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
    else:
        mcp.run(transport="stdio")
