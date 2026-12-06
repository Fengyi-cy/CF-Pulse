#!/usr/bin/env python3
"""
CF-Pulse 本地 Web 启动器与专业控制面板
多线程原生 Web 服务器，支持 IPv4/IPv6、多端口切换、高低频探测、多格式复制导出
"""

import os
import sys
import json
import time
import signal
import random
import csv
import io
import ssl
import socket
import ipaddress
import subprocess
import threading
import tempfile
import urllib.request
import concurrent.futures
import re
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

PORT = 8989
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

def get_cfst_env():
    """动态探测 CloudflareSpeedTest 核心目录与执行路径，支持自包含与外部回退（兼容 macOS 与 Android）"""
    internal_dir = os.path.abspath(os.path.join(BASE_DIR, "..", "CloudflareSpeedTest"))
    candidates = [
        # 1. 当前脚本同级目录（适用于 Android Termux 模式，cfst 与 server.py 同目录）
        BASE_DIR,
        # 2. App 内置独立资源目录（适用于 macOS 模式）
        internal_dir,
        # 3. 外部候选目录
        os.path.join(BASE_DIR, "CloudflareSpeedTest"),
        os.path.expanduser("~/Desktop/CloudflareSpeedTest"),
        os.path.expanduser("~/CloudflareSpeedTest"),
        os.path.expanduser("~"),
    ]

    cfst_dir = None
    cfst_bin = None
    for d in candidates:
        if os.path.isdir(d):
            for bin_name in ["cfst", "CloudflareSpeedTest", "CloudflareST", "CloudflareST_linux_arm64"]:
                bp = os.path.join(d, bin_name)
                if os.path.isfile(bp) and os.access(bp, os.X_OK):
                    cfst_dir = d
                    cfst_bin = bp
                    break
        if cfst_dir and cfst_bin:
            break

    if not cfst_dir:
        cfst_dir = internal_dir
    if not cfst_bin:
        cfst_bin = os.path.join(cfst_dir, "CloudflareSpeedTest")

    # 寻找 ip.txt 与 ipv6.txt
    ip_txt = os.path.join(cfst_dir, "ip.txt")
    if not os.path.exists(ip_txt):
        for d in candidates:
            alt_ip = os.path.join(d, "ip.txt")
            if os.path.exists(alt_ip):
                ip_txt = alt_ip
                break

    ipv6_txt = os.path.join(cfst_dir, "ipv6.txt")
    if not os.path.exists(ipv6_txt):
        for d in candidates:
            alt_ipv6 = os.path.join(d, "ipv6.txt")
            if os.path.exists(alt_ipv6):
                ipv6_txt = alt_ipv6
                break

    return cfst_dir, cfst_bin, ip_txt, ipv6_txt

CFST_DIR, CFST_BIN, IP_TXT, IPV6_TXT = get_cfst_env()

TEMP_DIR = tempfile.gettempdir()
SAMPLED_IP_TXT = os.path.join(TEMP_DIR, "cfst_temp_sampled_ip.txt")
RESULT_CSV = os.path.join(TEMP_DIR, "cfst_temp_result.csv")

# Cloudflare 官方 IPv4 网段（用于识别并剔除冒牌 ProxyIP）
CF_OFFICIAL_CIDRS = [
    "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22",
    "141.101.64.0/18", "108.162.192.0/18", "190.93.240.0/20", "188.114.96.0/20",
    "197.234.240.0/22", "198.41.128.0/17", "162.158.0.0/15", "104.16.0.0/13",
    "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22"
]
CF_OFFICIAL_NETS = [ipaddress.ip_network(c) for c in CF_OFFICIAL_CIDRS]

def is_cf_official_ip(ip_str):
    try:
        ip_obj = ipaddress.ip_address(ip_str.strip())
        if ip_obj.version != 4:
            return False
        return any(ip_obj in net for net in CF_OFFICIAL_NETS)
    except Exception:
        return False

# 机房三字码 / 地区标识 <-> 国家码映射（用于精准按国直拉非 CF 第三方反代 IP）
COLO_TO_COUNTRY = {
    "NRT": "JP", "HND": "JP", "KIX": "JP", "FUK": "JP", "OKA": "JP",
    "HKG": "HK",
    "SIN": "SG",
    "ICN": "KR", "PUS": "KR",
    "TPE": "TW", "KHH": "TW",
    "SJC": "US", "LAX": "US", "SFO": "US", "SEA": "US", "ORD": "US",
    "DFW": "US", "IAD": "US", "JFK": "US", "EWR": "US", "MIA": "US",
    "ATL": "US", "DEN": "US", "PHX": "US", "BOS": "US", "LAS": "US",
    "YYZ": "CA", "YVR": "CA", "YUL": "CA",
    "FRA": "DE", "DUS": "DE", "MUC": "DE", "TXL": "DE", "HAM": "DE",
    "LHR": "GB", "MAN": "GB",
    "AMS": "NL",
    "CDG": "FR", "MRS": "FR",
    "ZRH": "CH", "ARN": "SE", "HEL": "FI", "WAW": "PL", "SYD": "AU", "MEL": "AU"
}

COUNTRY_TO_COLOS = {}
for _colo, _cc in COLO_TO_COUNTRY.items():
    COUNTRY_TO_COLOS.setdefault(_cc, set()).add(_colo)

def parse_region_targets(region_str):
    """把前端传来的地区/机房字符串解析为 (target_countries_list, target_colos_set)"""
    if not region_str or region_str.strip().upper() == "ALL":
        return [], set()
    countries = []
    colos = set()
    for token in re.split(r"[,;\s/]+", region_str.strip().upper()):
        if not token or token == "ALL":
            continue
        if len(token) == 2 and token.isalpha():
            if token not in countries:
                countries.append(token)
            colos.update(COUNTRY_TO_COLOS.get(token, set()))
        elif len(token) == 3 and token.isalpha():
            colos.add(token)
            cc = COLO_TO_COUNTRY.get(token)
            if cc and cc not in countries:
                countries.append(cc)
    return countries, colos

def _is_proxy_alive(proxy_url):
    """0.25s 快速探测代理端口是否真正在监听，防止关掉代理后撞死端口"""
    try:
        u = urlparse(proxy_url)
        host = u.hostname or "127.0.0.1"
        port = u.port or 80
        with socket.create_connection((host, port), timeout=0.25):
            return True
    except Exception:
        return False

def fetch_url_text(url, timeout=12):
    """智能双路拉取：代理活着走代理，关掉代理后强制无视残留环境变量走纯直连+国内镜像"""
    direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    attempts = []

    live_proxy = get_system_proxy_url()
    if live_proxy and _is_proxy_alive(live_proxy):
        proxy_opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": live_proxy, "https": live_proxy})
        )
        attempts.append((proxy_opener, url))

    # 纯直连绕过所有环境变量（关掉代理软件后也能稳定拉取）
    attempts.append((direct_opener, url))
    if url.startswith("https://raw.githubusercontent.com/"):
        attempts.append((direct_opener, "https://ghfast.top/" + url))
        attempts.append((direct_opener, "https://gh-proxy.com/" + url))
        attempts.append((direct_opener, "https://cdn.jsdelivr.net/gh/" + url[len("https://raw.githubusercontent.com/"):].replace("/main/", "@main/", 1)))

    last_err = None
    for opener, target_url in attempts:
        try:
            req = urllib.request.Request(target_url, headers={"User-Agent": "CF-Pulse/3.0"})
            with opener.open(req, timeout=timeout) as res:
                text = res.read().decode("utf-8", errors="ignore")
                if text and len(text) > 10:
                    return text
        except Exception as e:
            last_err = e
    raise last_err if last_err else RuntimeError("fetch failed")

class TaskManager:
    def __init__(self):
        self.lock = threading.RLock()
        self.process = None
        self.is_running = False
        self.logs = []
        self.results = []
        self.start_time = 0
        self.end_time = 0
        self.current_port = 443

    def add_log(self, text):
        with self.lock:
            self.logs.append(text)
            if len(self.logs) > 600:
                self.logs.pop(0)

    def get_status(self):
        with self.lock:
            return {
                "is_running": self.is_running,
                "start_time": self.start_time,
                "end_time": self.end_time,
                "log_count": len(self.logs),
                "result_count": len(self.results),
                "results": self.results,
                "port": self.current_port
            }

    def stop(self):
        with self.lock:
            if self.process and self.is_running:
                try:
                    self.process.terminate()
                    time.sleep(0.3)
                    if self.process.poll() is None:
                        self.process.kill()
                except Exception:
                    pass
                self.is_running = False
                self.end_time = time.time()
                self.add_log("\n[系统提示] 测速任务已被手动停止。")

    def run_test(self, params):
        with self.lock:
            if self.is_running:
                return False, "已有测速任务正在运行中"
            self.is_running = True
            self.logs = []
            self.results = []
            self.start_time = time.time()
            self.end_time = 0
            self.current_port = int(params.get("port", 443))

        thread = threading.Thread(target=self._worker, args=(params,))
        thread.daemon = True
        thread.start()
        return True, "测速任务已启动"

    def _worker(self, params):
        cfst_dir, cfst_bin, ip_txt, ipv6_txt = get_cfst_env()
        try:
            if not os.path.isfile(cfst_bin):
                self.add_log(f"\n[错误] 未找到测速核心程序: {cfst_bin}，请检查 CloudflareSpeedTest 是否已编译。")
                return

            ip_version = params.get("ip_version", "ipv4")
            sample_count = int(params.get("sample_count", 150))
            source_mode = params.get("source_mode", "official").strip()
            residential_only = bool(params.get("residential_only", False))
            if residential_only:
                source_mode = "proxy_pool"
            region = params.get("region", "SJC,LAX,SFO,SEA").strip()
            port = int(params.get("port", 443))
            use_custom_file = False
            ip_type_map = {}

            sys_proxy = get_system_proxy_url()
            if sys_proxy and _is_proxy_alive(sys_proxy):
                self.add_log(f"[⚠️ 提示] 检测到本机正开启系统代理 ({sys_proxy})，测速结果可能被代理污染，建议测速时直连或放行白名单。")

            # 1. 抽样处理（支持 CF 官方网段 vs 非 CF 第三方地区反代库 / 住宅家宽专属）
            if source_mode == "proxy_pool":
                target_countries, target_colos = parse_region_targets(region)
                mode_tag = "非 CF 住宅家宽库 (RES/MOB)" if residential_only else "非 CF 第三方反代库"
                self.add_log(f"[*] 源模式: {mode_tag} | 目标地区: [{region}] -> 国家 {target_countries or 'ALL'} | 端口: {port}")
                pool = proxy_task_manager.get_candidates_for_region(region, port=port, logger=self.add_log, residential_only=residential_only)
                ips_for_cfst = []
                seen_ip = set()
                for item in pool:
                    ip_val = item["ip"]
                    if ip_val not in seen_ip and ":" not in ip_val:
                        seen_ip.add(ip_val)
                        ips_for_cfst.append(ip_val)
                        ip_type_map[ip_val] = item.get("ip_type", "UNK")
                if not ips_for_cfst:
                    self.add_log("[!] 未拉取到匹配的第三方反代/家宽 IP，请检查网络或切换地区后重试。")
                    return
                if sample_count > 0 and len(ips_for_cfst) > sample_count:
                    random.shuffle(ips_for_cfst)
                    ips_for_cfst = ips_for_cfst[:sample_count]
                with open(SAMPLED_IP_TXT, "w", encoding="utf-8") as f:
                    f.write("\n".join(ips_for_cfst))
                use_custom_file = True
                self.add_log(f"[✓] 已备好 {len(ips_for_cfst)} 个{'住宅/蜂窝家宽' if residential_only else '非 CF 第三方反代'} IP，送入核心引擎测速...")
            elif sample_count > 0:
                proto_name = "IPv6" if ip_version == "ipv6" else "IPv4"
                self.add_log(f"[*] 协议栈: {proto_name} | 正在随机抽取 {sample_count} 个 CF 官方候选 IP 节点...")
                sampled_ips = self._sample_ips(sample_count, ip_version, ip_txt=ip_txt, ipv6_txt=ipv6_txt)
                with open(SAMPLED_IP_TXT, "w", encoding="utf-8") as f:
                    f.write("\n".join(sampled_ips))
                use_custom_file = True
                self.add_log(f"[✓] 抽取就绪，本轮将精准探测这 {len(sampled_ips)} 个节点。")
            else:
                self.add_log("[*] 模式：全量扫描模式 (将遍历全量网段库，耗时较长)...")

            # 2. 组装命令参数
            cmd = [cfst_bin]
            
            # 指定 IP 文件
            if use_custom_file:
                cmd.extend(["-f", SAMPLED_IP_TXT])
            else:
                if ip_version == "ipv6":
                    cmd.extend(["-f", ipv6_txt])
                else:
                    cmd.extend(["-f", ip_txt])

            # 临时输出结果文件 (读后即焚)
            cmd.extend(["-o", RESULT_CSV])

            # 端口
            cmd.extend(["-tp", str(port)])
            self.add_log(f"[*] 测速端口: {port}")

            # 并发线程数
            threads = int(params.get("threads", 200))
            cmd.extend(["-n", str(threads)])

            # 单 IP Ping 探测次数
            ping_count = int(params.get("ping_count", 4))
            cmd.extend(["-t", str(ping_count)])

            # 地区匹配（官方库使用 -cfcolo 强过滤；非 CF 反代库已按物理国家预筛，开启 -httping 读取实际机房即可）
            if source_mode == "proxy_pool":
                cmd.append("-httping")
                self.add_log(f"[*] 第三方反代模式: 已按地区 [{region}] 预筛，启用 HTTPing 校验真实机房与延迟")
            elif region and region.upper() != "ALL":
                cmd.append("-httping")
                cmd.extend(["-cfcolo", region])
                self.add_log(f"[*] 机房过滤: HTTPing 匹配 [{region}]")
            else:
                if params.get("httping", False):
                    cmd.append("-httping")

            # 测速模式
            mode = params.get("mode", "latency_only")
            if mode == "latency_only":
                cmd.append("-dd")
                self.add_log("[*] 优选模式: 仅测延迟与丢包率 (极速跳过大文件下载)")
            else:
                download_time = int(params.get("download_time", 10))
                cmd.extend(["-dt", str(download_time)])
                
                min_speed = float(params.get("min_speed", 0))
                if min_speed > 0:
                    cmd.extend(["-sl", str(min_speed)])
                
                custom_url = params.get("custom_url", "").strip()
                if custom_url:
                    cmd.extend(["-url", custom_url])
                    self.add_log(f"[*] 自定义测速源: {custom_url}")
                
                self.add_log(f"[*] 优选模式: 全面优选 (测延迟 + 真实带宽下载，限时 {download_time}s)")

            # 输出/挑选节点数量
            limit = int(params.get("limit_count", 10))
            cmd.extend(["-p", str(limit)])
            if mode != "latency_only":
                cmd.extend(["-dn", str(limit)])

            # 延迟上限 (留空或 0 则不限制)
            max_delay = int(params.get("max_delay", 0))
            if max_delay > 0:
                cmd.extend(["-tl", str(max_delay)])
                self.add_log(f"[*] 延迟过滤上限: {max_delay} ms")
            
            max_loss = params.get("max_loss", "")
            if max_loss != "" and float(max_loss) < 1.0:
                cmd.extend(["-tlr", str(max_loss)])

            # 清理旧临时文件
            if os.path.exists(RESULT_CSV):
                try:
                    os.remove(RESULT_CSV)
                except Exception:
                    pass

            self.add_log(f"[*] 执行命令: {' '.join(cmd)}\n")

            # 启动子进程
            env = os.environ.copy()
            ca_candidates = [
                env.get("SSL_CERT_FILE", ""),
                os.path.join(os.environ.get("PREFIX", "/data/data/com.termux/files/usr"), "etc", "tls", "cert.pem"),
                "/data/data/com.termux/files/usr/etc/tls/cert.pem",
                "/etc/ssl/certs/ca-certificates.crt"
            ]
            for ca in ca_candidates:
                if ca and os.path.exists(ca):
                    env["SSL_CERT_FILE"] = ca
                    os.environ["SSL_CERT_FILE"] = ca
                    break

            self.process = subprocess.Popen(
                cmd,
                cwd=cfst_dir,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=env
            )

            for line in iter(self.process.stdout.readline, ''):
                cleaned = line.rstrip()
                if cleaned:
                    self.add_log(cleaned)

            self.process.wait()

            # 解析结果并严格截取前 limit 个
            if os.path.exists(RESULT_CSV):
                parsed = self._parse_csv(RESULT_CSV, limit=limit, port=port)
                for item in parsed:
                    if item["ip"] in ip_type_map:
                        item["ip_type"] = ip_type_map[item["ip"]]
                with self.lock:
                    self.results = parsed
                self.add_log(f"\n[✓] 测速完成！已挑选出排名前 {len(parsed)} 个最佳节点（内存呈现，支持一键多格式复制）。")
                try:
                    os.remove(RESULT_CSV)
                except Exception:
                    pass
            else:
                self.add_log("\n[!] 测速结束，未发现满足全部设定条件的有效 IP（建议将延迟上限留空或放宽地区限制）。")

        except Exception as e:
            self.add_log(f"\n[错误] 运行异常: {str(e)}")
        finally:
            if os.path.exists(RESULT_CSV):
                try:
                    os.remove(RESULT_CSV)
                except Exception:
                    pass
            if os.path.exists(SAMPLED_IP_TXT):
                try:
                    os.remove(SAMPLED_IP_TXT)
                except Exception:
                    pass
            for f in ["result.csv", "sampled_ip.txt"]:
                fp = os.path.join(cfst_dir, f)
                if os.path.exists(fp):
                    try:
                        os.remove(fp)
                    except Exception:
                        pass
            with self.lock:
                self.is_running = False
                self.end_time = time.time()
                self.process = None

    def _sample_ips(self, count, ip_version="ipv4", ip_txt=None, ipv6_txt=None):
        if not ip_txt or not ipv6_txt:
            _, _, default_ip, default_ipv6 = get_cfst_env()
            ip_txt = ip_txt or default_ip
            ipv6_txt = ipv6_txt or default_ipv6

        if ip_version == "ipv6":
            source_file = ipv6_txt if (ipv6_txt and os.path.exists(ipv6_txt)) else None
            cidrs = []
            if source_file:
                with open(source_file, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line and not line.startswith("#"):
                            cidrs.append(line)
            if not cidrs:
                return ["2606:4700::"]
            ips = []
            for _ in range(count):
                c = random.choice(cidrs)
                try:
                    net = ipaddress.ip_network(c)
                    rnd = random.randint(1, 65535)
                    ips.append(str(net.network_address + rnd))
                except Exception:
                    ips.append(c.split("/")[0])
            return list(set(ips))[:count]
        else:
            cidrs = []
            if ip_txt and os.path.exists(ip_txt):
                with open(ip_txt, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line and not line.startswith("#"):
                            cidrs.append(line)
            else:
                cidrs = ["104.16.0.0/12", "172.64.0.0/13", "162.158.0.0/15"]

            all_subnets = []
            for c in cidrs:
                try:
                    net = ipaddress.ip_network(c)
                    if net.prefixlen <= 24:
                        all_subnets.extend(list(net.subnets(new_prefix=24)))
                    else:
                        all_subnets.append(net)
                except Exception:
                    pass

            if not all_subnets:
                return ["104.16.1.1"]

            sample_size = min(count, len(all_subnets))
            sampled_subnets = random.sample(all_subnets, sample_size)
            ips = []
            for s in sampled_subnets:
                host_ip = str(s.network_address + random.randint(1, 254))
                ips.append(host_ip)
            return ips

    def _parse_csv(self, csv_path, limit=0, port=443):
        results = []
        try:
            with open(csv_path, "r", encoding="utf-8-sig") as f:
                reader = csv.reader(f)
                header = next(reader, None)
                for row in reader:
                    if len(row) >= 6:
                        ip_val = row[0].strip()
                        results.append({
                            "ip": ip_val,
                            "port": port,
                            "sent": row[1].strip(),
                            "received": row[2].strip(),
                            "loss": row[3].strip(),
                            "delay": row[4].strip(),
                            "speed": row[5].strip(),
                            "colo": row[6].strip() if len(row) > 6 else "N/A"
                        })
                        if limit > 0 and len(results) >= limit:
                            break
        except Exception as e:
            print(f"Error parsing CSV: {e}")
        return results

task_manager = TaskManager()

class ProxyIPTaskManager:
    def __init__(self):
        self.lock = threading.RLock()
        self.is_running = False
        self.stop_requested = False
        self.logs = []
        self.results = []
        self.start_time = 0
        self.end_time = 0
        self.current_port = 443
        self.cached_sources = []
        self.country_cache = {}
        self._init_builtin_sources()

    def _init_builtin_sources(self):
        # 仅保留非 CF 第三方反代兜底示例（启动探测或点击同步时自动从云端拉取最新全库/分国库）
        self.cached_sources = []

    def add_log(self, text):
        with self.lock:
            self.logs.append(text)
            if len(self.logs) > 600:
                self.logs.pop(0)

    def get_status(self):
        with self.lock:
            return {
                "is_running": self.is_running,
                "start_time": self.start_time,
                "end_time": self.end_time,
                "log_count": len(self.logs),
                "result_count": len(self.results),
                "results": self.results,
                "port": self.current_port
            }

    def stop(self):
        with self.lock:
            if self.is_running:
                self.stop_requested = True
                self.add_log("\n[系统提示] 正在中止 ProxyIP 探测任务...")

    def _parse_xiaobei_lines(self, raw_text, default_cc="N/A"):
        items = []
        for line in raw_text.splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            remark = ""
            if "#" in s:
                addr, remark = s.split("#", 1)
            else:
                addr = s
            addr = addr.strip()
            if addr.startswith("["):
                continue  # 跳过 IPv6，专注 IPv4 兼容性
            if ":" in addr:
                ip_val, p_str = addr.rsplit(":", 1)
                port_val = int(p_str) if p_str.isdigit() else 443
            else:
                ip_val, port_val = addr, 443
            ip_val = ip_val.strip()
            if not ip_val or is_cf_official_ip(ip_val):
                continue
            loc = default_cc
            server_cc = default_cc
            m = re.search(r"([A-Z]{2})←([A-Z]{2}|ALL)", remark)
            if m:
                loc = m.group(1)
                server_cc = m.group(2) if m.group(2) != "ALL" else loc
            ip_type = "UNK"
            if "-RES-" in remark:
                ip_type = "RES"
            elif "-MOB-" in remark:
                ip_type = "MOB"
            elif "-DC-" in remark:
                ip_type = "DC"
            items.append({
                "ip": ip_val,
                "port": port_val,
                "colo": "N/A",
                "loc": loc,
                "server_cc": server_cc,
                "ip_type": ip_type,
                "source": "xiaobei"
            })
        return items

    def fetch_country_pool(self, cc, logger=None):
        """按两位国家码直接拉取 Xiaobei09 大陆可达 IPv4 反代子库（每 2 小时自动更新）"""
        log = logger or self.add_log
        cc = cc.upper()
        cached = self.country_cache.get(cc)
        if cached and (time.time() - cached["ts"] < 1800) and cached["items"]:
            return list(cached["items"])

        collected = []
        seen = set()
        urls = [
            f"https://raw.githubusercontent.com/Xiaobei09/proxyip/main/data/valid/countries/{cc}/cn4.txt",
            f"https://raw.githubusercontent.com/Xiaobei09/proxyip/main/data/valid/countries/{cc}/v4.txt",
        ]
        for idx, url in enumerate(urls):
            if idx == 1 and len(collected) >= 60:
                break
            try:
                raw = fetch_url_text(url, timeout=12)
                parsed = self._parse_xiaobei_lines(raw, default_cc=cc)
                for it in parsed:
                    key = f"{it['ip']}:{it['port']}"
                    if key not in seen:
                        seen.add(key)
                        collected.append(it)
            except Exception as e:
                log(f"[提示] 拉取 {cc} 专库({idx+1})跳过: {e}")

        if collected:
            self.country_cache[cc] = {"ts": time.time(), "items": collected}
            log(f"[✓] 已直拉 [{cc}] 专属非 CF 第三方反代库: {len(collected)} 个候选节点")
        return list(collected)

    def fetch_sources(self, logger=None):
        log = logger or self.add_log
        log("[*] 正在同步全球多源非 CF 反代数据库 (Xiaobei09 大陆可达库 + xgonce)...")
        new_items = []

        # 源 1: Xiaobei09 大陆可达高信誉 IPv4 反代池（约 9000+ 条，每 2 小时更新）
        try:
            raw = fetch_url_text("https://raw.githubusercontent.com/Xiaobei09/proxyip/main/data/valid/all_cn4_rep.txt", timeout=15)
            parsed = self._parse_xiaobei_lines(raw)
            new_items.extend(parsed)
            log(f"[✓] 源1 (Xiaobei09 大陆高信誉库): 载入 {len(parsed)} 个非 CF 第三方反代 IP")
        except Exception as e:
            log(f"[提示] 源1 请求跳过: {e}")

        # 源 2: xgonce 全球第三方反代 CSV 兜底
        try:
            raw = fetch_url_text("https://raw.githubusercontent.com/xgonce/Cloudflare_IP/main/result.csv", timeout=12)
            if len(raw) > 100:
                reader = csv.reader(io.StringIO(raw))
                next(reader, None)
                xg_cnt = 0
                for r in reader:
                    if len(r) >= 3:
                        ip_val = r[0].strip()
                        if not ip_val or is_cf_official_ip(ip_val):
                            continue
                        port_val = int(r[2].strip()) if r[2].strip().isdigit() else 443
                        loc_val = r[4].strip().upper() if len(r) > 4 else "N/A"
                        colo_val = r[5].strip().upper() if len(r) > 5 else "N/A"
                        new_items.append({
                            "ip": ip_val, "port": port_val, "colo": colo_val,
                            "loc": loc_val, "server_cc": loc_val, "source": "xgonce"
                        })
                        xg_cnt += 1
                log(f"[✓] 源2 (xgonce 全球反代库): 载入 {xg_cnt} 个非 CF 第三方反代 IP")
        except Exception as e:
            log(f"[提示] 源2 请求跳过: {e}")

        with self.lock:
            if new_items:
                seen = set()
                merged = []
                for it in new_items:
                    key = f"{it['ip']}:{it.get('port', 443)}"
                    if key not in seen:
                        seen.add(key)
                        merged.append(it)
                self.cached_sources = merged
                cnt = len(self.cached_sources)
                log(f"[✓] 多源汇总去重完成，当前全库共有 {cnt} 个纯非 CF 第三方反代候选 IP！")
            else:
                log("[!] 云端源暂时均不可达，请检查网络或手动粘贴自定义反代 IP。")

        return self.cached_sources

    def get_candidates_for_region(self, region, port=443, logger=None, residential_only=False):
        """先按目标地区精准拉取与预过滤，再按家宽类型与端口筛选，彻底告别盲抽"""
        log = logger or self.add_log
        target_countries, target_colos = parse_region_targets(region)
        pool = []
        seen = set()

        # 1. 若指定了明确国家/地区，优先按国直拉专属非 CF 反代库（必出日本/香港/新加坡/韩国！）
        if target_countries:
            for cc in target_countries[:5]:
                for it in self.fetch_country_pool(cc, logger=log):
                    key = f"{it['ip']}:{it['port']}"
                    if key not in seen:
                        seen.add(key)
                        pool.append(it)

        # 2. 合并全网总库中匹配地区的节点（若总库为空且尚未拉够，则同步一次总库）
        if not self.cached_sources and (not target_countries or len(pool) < 40):
            self.fetch_sources(logger=log)

        for it in self.cached_sources:
            if target_countries or target_colos:
                loc_ok = it.get("loc", "").upper() in target_countries or it.get("server_cc", "").upper() in target_countries
                colo_ok = it.get("colo", "").upper() in target_colos
                if not (loc_ok or colo_ok):
                    continue
            key = f"{it['ip']}:{it['port']}"
            if key not in seen:
                seen.add(key)
                pool.append(it)

        # 2.5 住宅/蜂窝家宽专属过滤
        if residential_only:
            res_pool = [c for c in pool if c.get("ip_type") in ("RES", "MOB")]
            log(f"[🏠 家宽模式] 已过滤普通机房，精准锁定 {len(res_pool)} 个住宅/蜂窝家宽候选 IP (原 {len(pool)} 个)")
            pool = res_pool

        # 3. 按端口筛选（port == 0 表示不限端口，保留节点原生端口）
        if port and int(port) > 0:
            exact = [c for c in pool if int(c.get("port", 443)) == int(port)]
            if exact:
                return exact
            if pool:
                log(f"[提示] 目标地区在端口 {port} 精确匹配为 0，自动回退使用候选池中的全部 TLS 端口")
        return pool

    def run_test(self, params):
        with self.lock:
            if self.is_running:
                return False, "已有 ProxyIP 探测任务正在运行中"
            self.is_running = True
            self.stop_requested = False
            self.logs = []
            self.results = []
            self.start_time = time.time()
            self.end_time = 0
            self.current_port = int(params.get("port", 443))

        t = threading.Thread(target=self._worker, args=(params,))
        t.daemon = True
        t.start()
        return True, "ProxyIP 探测任务已启动"

    def _measure_speed(self, ip, port, timeout=4.5):
        """通过指定非 CF 反代 IP 实测 Cloudflare 1MB 文件下载速率 (MB/s)"""
        try:
            sock = socket.create_connection((ip, port), timeout=3.0)
            sock.settimeout(timeout)
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            ssock = ctx.wrap_socket(sock, server_hostname="speed.cloudflare.com")
            ssock.settimeout(timeout)
            req = (
                "GET /__down?bytes=1048576 HTTP/1.1\r\n"
                "Host: speed.cloudflare.com\r\n"
                "User-Agent: CF-Pulse/3.0\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii")
            ssock.sendall(req)

            header_buf = b""
            body_bytes = 0
            t_start = None
            while True:
                chunk = ssock.recv(32768)
                if not chunk:
                    break
                if t_start is None:
                    header_buf += chunk
                    idx = header_buf.find(b"\r\n\r\n")
                    if idx != -1:
                        if b"200 " not in header_buf[:idx].split(b"\r\n")[0]:
                            ssock.close()
                            return 0.0
                        t_start = time.time()
                        body_bytes = len(header_buf) - (idx + 4)
                else:
                    body_bytes += len(chunk)
                    if time.time() - t_start > 3.5:
                        break
            ssock.close()
            if t_start and body_bytes > 8192:
                elapsed = max(time.time() - t_start, 0.05)
                return round((body_bytes / 1048576.0) / elapsed, 2)
        except Exception:
            pass
        return 0.0

    def _worker(self, params):
        try:
            target_port = int(params.get("port", 443))
            threads = int(params.get("threads", 40))
            sample_count = int(params.get("sample_count", 60))
            region = params.get("region", "ALL").strip()
            # 兼容前端 custom_ips 与旧版 custom_sources 字段
            custom_sources = (params.get("custom_ips") or params.get("custom_sources") or "").strip()
            limit_count = int(params.get("limit_count", 10))
            do_speed_test = params.get("speed_test", True)
            residential_only = bool(params.get("residential_only", False))

            sys_proxy = get_system_proxy_url()
            if sys_proxy and _is_proxy_alive(sys_proxy):
                self.add_log(f"[⚠️ 提示] 检测到本机正开启系统代理 ({sys_proxy})，当前 TCP/TLS 直连探针不受 HTTP 代理影响，但透明代理仍可能影响延迟。")

            target_countries, target_colos = parse_region_targets(region)

            # 预探测本机真实公网 IP：用于识别并剔除 CF 隐藏自营段（连上后 trace ip=本机IP 的都是假 ProxyIP）
            my_public_ip = ""
            try:
                trace_raw = fetch_url_text("https://speed.cloudflare.com/cdn-cgi/trace", timeout=5)
                for _ln in trace_raw.splitlines():
                    if _ln.startswith("ip="):
                        my_public_ip = _ln.split("=", 1)[1].strip()
                        break
            except Exception:
                pass
            if my_public_ip:
                self.add_log(f"[*] 真伪校验就绪: 已锁定本机公网 IP ({my_public_ip})，将自动剔除所有 CF 隐藏直连/透传假反代")

            candidates = []
            if custom_sources:
                for line in custom_sources.splitlines():
                    item = line.strip()
                    if not item or item.startswith("#"):
                        continue
                    item = item.split("#", 1)[0].strip()
                    if ":" in item and not item.startswith("["):
                        parts = item.rsplit(":", 1)
                        p_val = int(parts[1].strip()) if parts[1].strip().isdigit() else (target_port or 443)
                        candidates.append({"ip": parts[0].strip(), "port": p_val})
                    else:
                        candidates.append({"ip": item, "port": target_port or 443})
            else:
                pool = self.get_candidates_for_region(region, port=target_port, logger=self.add_log, residential_only=residential_only)
                random.shuffle(pool)
                candidates = pool[:sample_count]

            if not candidates:
                self.add_log("\n[!] 目标条件下没有可用候选节点，请尝试点击「同步云端最新反代库」或切换端口为「全部端口」。")
                return

            port_label = "全部端口" if target_port == 0 else str(target_port)
            self.add_log(f"[*] 预筛完成，本轮探测: {len(candidates)} 个纯非 CF 候选节点 | 并发: {threads} | 端口: {port_label} | 地区: {region}")
            self.add_log("[*] 阶段 1/2: 并发执行 Cloudflare TLS 握手与真实归属校验...\n")

            valid_nodes = []
            tested_count = 0

            def probe(cand):
                if self.stop_requested:
                    return None
                ip = cand["ip"]
                if is_cf_official_ip(ip):
                    return None
                port = int(cand.get("port") or (target_port if target_port > 0 else 443))
                try:
                    t0 = time.time()
                    sock = socket.create_connection((ip, port), timeout=3.0)
                    sock.settimeout(3.0)
                    tcp_ms = round((time.time() - t0) * 1000, 1)

                    ctx = ssl.create_default_context()
                    ctx.check_hostname = False
                    ctx.verify_mode = ssl.CERT_NONE

                    t1 = time.time()
                    ssock = ctx.wrap_socket(sock, server_hostname="speed.cloudflare.com")
                    ssock.settimeout(3.0)
                    tls_ms = round((time.time() - t1) * 1000, 1)

                    ssock.sendall(b"GET /cdn-cgi/trace HTTP/1.1\r\nHost: speed.cloudflare.com\r\nUser-Agent: CF-Pulse/3.0\r\nConnection: close\r\n\r\n")
                    resp = ssock.recv(2048).decode("utf-8", errors="ignore")
                    ssock.close()

                    if "200 " not in resp.splitlines()[0] if resp else True:
                        return None

                    colo = ""
                    trace_loc = ""
                    trace_ip = ""
                    for line in resp.splitlines():
                        if line.startswith("colo="):
                            colo = line.split("=", 1)[1].strip().upper()
                        elif line.startswith("loc="):
                            trace_loc = line.split("=", 1)[1].strip().upper()
                        elif line.startswith("ip="):
                            trace_ip = line.split("=", 1)[1].strip()

                    # 真 ProxyIP 照妖镜：若 CF 看到的是本机公网 IP 或中国大陆透传，说明它是 CF 隐藏边缘段，绝不能当 ProxyIP！
                    if my_public_ip and trace_ip and trace_ip == my_public_ip:
                        return None
                    if trace_loc == "CN" and trace_ip != ip:
                        return None

                    if colo and trace_ip:
                        inferred_cc = COLO_TO_COUNTRY.get(colo) or cand.get("loc") or trace_loc or "N/A"
                        return {
                            "ip": ip,
                            "port": port,
                            "colo": colo,
                            "loc": inferred_cc,
                            "ip_type": cand.get("ip_type", "UNK"),
                            "exit_ip": trace_ip,
                            "tcp_delay": tcp_ms,
                            "tls_delay": tls_ms,
                            "total_delay": round(tcp_ms + tls_ms, 1),
                            "speed_mbps": 0.0,
                            "valid": True
                        }
                except Exception:
                    pass
                return None

            with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as executor:
                futures = [executor.submit(probe, c) for c in candidates]
                for fut in concurrent.futures.as_completed(futures):
                    if self.stop_requested:
                        break
                    tested_count += 1
                    res = fut.result()
                    if res:
                        # 严格核验真实返回的机房或国家码是否符合目标地区（自定义手填模式除外）
                        if not custom_sources and (target_countries or target_colos):
                            colo_match = res["colo"] in target_colos
                            cc_match = res["loc"] in target_countries
                            if not (colo_match or cc_match):
                                continue
                        valid_nodes.append(res)
                        self.add_log(f"[✓] 存活非 CF 反代: {res['ip']}:{res['port']} | 机房: {res['colo']} ({res['loc']}) | TCP: {res['tcp_delay']}ms | TLS: {res['tls_delay']}ms")

            if self.stop_requested:
                self.add_log("\n[系统提示] 探测任务已被手动停止。")
                return

            valid_nodes.sort(key=lambda x: x["total_delay"])

            # 阶段 2: 对延迟最快的候选做真实下载速率测速
            if do_speed_test and valid_nodes:
                top_for_speed = valid_nodes[:min(len(valid_nodes), max(limit_count * 2, 12))]
                self.add_log(f"\n[*] 阶段 2/2: 正在对延迟排名前 {len(top_for_speed)} 个存活反代执行真实下载测速 (1MB)...")
                with concurrent.futures.ThreadPoolExecutor(max_workers=6) as sp_exec:
                    fut_map = {sp_exec.submit(self._measure_speed, n["ip"], n["port"]): n for n in top_for_speed}
                    for fut in concurrent.futures.as_completed(fut_map):
                        if self.stop_requested:
                            break
                        node = fut_map[fut]
                        sp = fut.result()
                        node["speed_mbps"] = sp
                        self.add_log(f"    ⚡ {node['ip']}:{node['port']} ({node['colo']}) -> 实测下载: {sp:.2f} MB/s | 延迟: {node['total_delay']}ms")
                top_for_speed.sort(key=lambda x: (0 if x["speed_mbps"] > 0 else 1, -x["speed_mbps"], x["total_delay"]))
                final_results = top_for_speed[:limit_count]
            else:
                final_results = valid_nodes[:limit_count]

            with self.lock:
                self.results = final_results
            self.add_log(f"\n[✓] 探测完毕！从 {tested_count} 个非 CF 候选节点中精选出 {len(final_results)} 个最佳反代节点。")

        except Exception as e:
            self.add_log(f"\n[错误] 运行异常: {str(e)}")
        finally:
            with self.lock:
                self.is_running = False
                self.end_time = time.time()

proxy_task_manager = ProxyIPTaskManager()

def get_system_proxy_url():
    """自动嗅探系统代理或本地代理端口 (Clash/v2ray)，确保体检探针秒级直达"""
    env_p = os.environ.get("http_proxy") or os.environ.get("HTTP_PROXY") or os.environ.get("all_proxy") or os.environ.get("ALL_PROXY")
    if env_p:
        return env_p
    try:
        out = subprocess.check_output(['scutil', '--proxy'], text=True, timeout=1.2)
        http_en = re.search(r'HTTPEnable\s*:\s*1', out)
        http_host = re.search(r'HTTPProxy\s*:\s*(\S+)', out)
        http_port = re.search(r'HTTPPort\s*:\s*(\d+)', out)
        if http_en and http_host and http_port:
            return f"http://{http_host.group(1)}:{http_port.group(1)}"
        socks_en = re.search(r'SOCKSEnable\s*:\s*1', out)
        socks_host = re.search(r'SOCKSProxy\s*:\s*(\S+)', out)
        socks_port = re.search(r'SOCKSPort\s*:\s*(\d+)', out)
        if socks_en and socks_host and socks_port:
            return f"socks5://{socks_host.group(1)}:{socks_port.group(1)}"
    except Exception:
        pass
    for port in [10808, 7890, 7897, 8001]:
        try:
            s = socket.create_connection(("127.0.0.1", port), timeout=0.1)
            s.close()
            return f"http://127.0.0.1:{port}"
        except Exception:
            continue
    return None

def fetch_non_cf_info():
    """多源并发竞速探测 Worker 原生出站 IP，自动走代理，0.2s 极速捕获"""
    proxy_url = get_system_proxy_url()
    proxy_args = ["-x", proxy_url] if proxy_url else []
    endpoints = [
        "http://ip-api.com/json",
        "https://api.ipify.org?format=json",
        "https://ipinfo.io/json",
        "https://api.myip.com"
    ]
    def probe_one(u):
        cmd = ["curl", "-s", "-m", "5"] + proxy_args + [u]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0 and res.stdout.strip().startswith("{"):
            try:
                d = json.loads(res.stdout)
                if "query" in d and "ip" not in d:
                    d["ip"] = d["query"]
                return d
            except Exception:
                pass
        return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        futures = [ex.submit(probe_one, ep) for ep in endpoints]
        for f in concurrent.futures.as_completed(futures):
            try:
                res = f.result()
                if res and res.get("ip"):
                    return res
            except Exception:
                pass
    return {"error": "Failed to fetch non-cf ip"}

def fetch_cf_trace_info():
    """多源并发竞速探测 Cloudflare ProxyIP 出站信息，自动走代理，0.2s 极速捕获"""
    proxy_url = get_system_proxy_url()
    proxy_args = ["-x", proxy_url] if proxy_url else []
    endpoints = [
        "https://www.cloudflare.com/cdn-cgi/trace",
        "https://1.1.1.1/cdn-cgi/trace",
        "https://cloudflare-dns.com/cdn-cgi/trace"
    ]
    def probe_one(u):
        cmd = ["curl", "-s", "-m", "5"] + proxy_args + [u]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0 and "ip=" in res.stdout:
            lines = {}
            for line in res.stdout.splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    lines[k.strip()] = v.strip()
            return lines
        return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
        futures = [ex.submit(probe_one, ep) for ep in endpoints]
        for f in concurrent.futures.as_completed(futures):
            try:
                res = f.result()
                if res and res.get("ip"):
                    return res
            except Exception:
                pass
    return {"error": "Failed to fetch cf_trace"}

def get_ip_intel(ip_str):
    if not ip_str:
        return {"error": "Missing IP"}
    intel = {
        "ip": ip_str,
        "country": "未知",
        "country_code": "",
        "city": "未知",
        "region": "",
        "isp": "未知",
        "asn": "",
        "is_datacenter": False,
        "is_proxy": False,
        "is_vpn": False,
        "is_tor": False,
        "risk_score": 0,
        "risk_level": "极低风险",
        "risk_color": "emerald"
    }
    try:
        res = subprocess.run(["curl", "-s", "-m", "3", f"https://api.ipquery.io/{ip_str}"], capture_output=True, text=True)
        if res.returncode == 0 and res.stdout.strip().startswith("{"):
            d = json.loads(res.stdout)
            loc = d.get("location", {})
            isp = d.get("isp", {})
            risk = d.get("risk", {})
            if loc.get("country"):
                intel["country"] = loc.get("country", "")
                intel["country_code"] = loc.get("country_code", "")
                intel["city"] = loc.get("city", "")
                intel["region"] = loc.get("state", "")
                intel["isp"] = isp.get("isp", "") or isp.get("org", "")
                intel["asn"] = isp.get("asn", "")
                intel["is_datacenter"] = risk.get("is_datacenter", False)
                intel["is_proxy"] = risk.get("is_proxy", False)
                intel["is_vpn"] = risk.get("is_vpn", False)
                intel["is_tor"] = risk.get("is_tor", False)
                intel["risk_score"] = risk.get("risk_score", 0)
    except Exception:
        pass

    if not intel["country"] or intel["country"] == "未知":
        try:
            res = subprocess.run(["curl", "-s", "-m", "3", f"http://ip-api.com/json/{ip_str}?fields=status,country,countryCode,regionName,city,isp,as,mobile,proxy,hosting"], capture_output=True, text=True)
            if res.returncode == 0 and res.stdout.strip().startswith("{"):
                d = json.loads(res.stdout)
                if d.get("status") == "success":
                    intel["country"] = d.get("country", "")
                    intel["country_code"] = d.get("countryCode", "")
                    intel["city"] = d.get("city", "")
                    intel["region"] = d.get("regionName", "")
                    intel["isp"] = d.get("isp", "")
                    intel["asn"] = d.get("as", "")
                    intel["is_datacenter"] = d.get("hosting", False)
                    intel["is_proxy"] = d.get("proxy", False)
                    if d.get("proxy"):
                        intel["risk_score"] = max(intel["risk_score"], 45)
                    if d.get("hosting"):
                        intel["risk_score"] = max(intel["risk_score"], 15)
        except Exception:
            pass

    score = intel["risk_score"]
    if score <= 15:
        intel["risk_level"] = "极低风险 (极度纯净)"
        intel["risk_color"] = "emerald"
    elif score <= 40:
        intel["risk_level"] = "低风险 (正常使用)"
        intel["risk_color"] = "teal"
    elif score <= 70:
        intel["risk_level"] = "中度风险 (机房/代理)"
        intel["risk_color"] = "amber"
    else:
        intel["risk_level"] = "高风险 (黑名单/爬虫)"
        intel["risk_color"] = "rose"

    return intel

class RequestHandler(BaseHTTPRequestHandler):
    def do_HEAD(self):
        url = urlparse(self.path)
        path = url.path
        ctype = "text/html; charset=utf-8"
        if path.endswith(".js"):
            ctype = "application/javascript; charset=utf-8"
        elif path.endswith(".json"):
            ctype = "application/json; charset=utf-8"
        elif path.endswith(".svg"):
            ctype = "image/svg+xml"
        elif path.endswith(".png"):
            ctype = "image/png"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.end_headers()

    def do_GET(self):
        url = urlparse(self.path)
        path = url.path

        if path == "/" or path == "/index.html":
            self._serve_html()
        elif path == "/api/status":
            self._send_json(task_manager.get_status())
        elif path == "/api/logs":
            status = task_manager.get_status()
            self._send_json({"logs": task_manager.logs, "is_running": status["is_running"]})
        elif path == "/api/results":
            self._send_json(task_manager.results)
        elif path == "/api/proxyip/sources":
            self._send_json({"count": len(proxy_task_manager.cached_sources), "sources": proxy_task_manager.cached_sources[:50]})
        elif path == "/api/proxyip/status":
            self._send_json(proxy_task_manager.get_status())
        elif path == "/api/proxyip/logs":
            status = proxy_task_manager.get_status()
            self._send_json({"logs": proxy_task_manager.logs, "is_running": status["is_running"]})
        elif path == "/api/proxyip/results":
            self._send_json(proxy_task_manager.results)
        elif path == "/api/inspect/ip_info":
            q_ip = parse_qs(url.query).get('ip', [None])[0]
            self._send_json(get_ip_intel(q_ip))
        elif path == "/api/inspect/non_cf":
            self._send_json(fetch_non_cf_info())
        elif path == "/api/inspect/cf_trace":
            self._send_json(fetch_cf_trace_info())
        elif path == "/manifest.json":
            self._serve_manifest()
        elif path == "/icon.svg":
            self._serve_icon()
        elif path == "/avatar.png":
            self._serve_avatar()
        elif path == "/tailwind.js":
            self._serve_tailwind()
        else:
            self.send_error(404, "Not Found")

    def do_POST(self):
        url = urlparse(self.path)
        path = url.path
        content_length = int(self.headers.get('Content-Length', 0))
        body = self.rfile.read(content_length).decode('utf-8') if content_length > 0 else ""
        try:
            params = json.loads(body) if body else {}
        except Exception:
            params = {}

        if path == "/api/start":
            success, msg = task_manager.run_test(params)
            self._send_json({"success": success, "message": msg})
        elif path == "/api/stop":
            task_manager.stop()
            self._send_json({"success": True, "message": "已下发停止信号"})
        elif path == "/api/proxyip/fetch_sources":
            items = proxy_task_manager.fetch_sources()
            self._send_json({"success": True, "count": len(items), "message": f"成功拉取 {len(items)} 个候选 ProxyIP"})
        elif path == "/api/proxyip/start":
            success, msg = proxy_task_manager.run_test(params)
            self._send_json({"success": success, "message": msg})
        elif path == "/api/proxyip/stop":
            proxy_task_manager.stop()
            self._send_json({"success": True, "message": "已下发停止信号"})
        else:
            self.send_error(404, "Not Found")

    def _serve_html(self):
        html_file = os.path.join(BASE_DIR, "index.html")
        
        if os.path.exists(html_file):
            with open(html_file, "rb") as f:
                content = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        else:
            self.send_error(404, "index.html not found")

    def _serve_manifest(self):
        manifest = {
            "name": "CF-Pulse 节点优选与体检控制台",
            "short_name": "CF-Pulse",
            "start_url": "/",
            "display": "standalone",
            "background_color": "#0f172a",
            "theme_color": "#f59e0b",
            "icons": [
                {
                    "src": "/icon.svg",
                    "sizes": "192x192 512x512",
                    "type": "image/svg+xml"
                }
            ]
        }
        content = json.dumps(manifest, ensure_ascii=False).encode('utf-8')
        self.send_response(200)
        self.send_header("Content-Type", "application/manifest+json; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(content)

    def _serve_icon(self):
        svg = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">
  <defs>
    <linearGradient id="g" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#f59e0b"/>
      <stop offset="50%" stop-color="#ea580c"/>
      <stop offset="100%" stop-color="#d97706"/>
    </linearGradient>
  </defs>
  <rect width="512" height="512" rx="120" fill="url(#g)"/>
  <text x="50%" y="54%" font-family="-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif" font-weight="900" font-size="240" fill="#ffffff" text-anchor="middle" dominant-baseline="middle">CF</text>
</svg>"""
        content = svg.encode('utf-8')
        self.send_response(200)
        self.send_header("Content-Type", "image/svg+xml")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
    def _serve_avatar(self):
        img_file = os.path.join(BASE_DIR, "avatar.png")
        if os.path.exists(img_file):
            with open(img_file, "rb") as f:
                content = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(content)
        else:
            self.send_error(404, "avatar.png not found")

    def _serve_tailwind(self):
        js_file = os.path.join(BASE_DIR, "tailwind.js")
        if os.path.exists(js_file):
            with open(js_file, "rb") as f:
                content = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(content)
        else:
            self.send_error(404, "tailwind.js not found")

    def _send_json(self, data):
        content = json.dumps(data, ensure_ascii=False).encode('utf-8')
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, format, *args):
        return

def run_server():
    server = ThreadingHTTPServer(("0.0.0.0", PORT), RequestHandler)
    print(f"CF-Pulse WebUI (Threading) 已就绪: http://127.0.0.1:{PORT} (局域网支持: http://0.0.0.0:{PORT})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()

if __name__ == "__main__":
    run_server()
