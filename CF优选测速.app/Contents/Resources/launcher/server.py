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
import select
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
    "ZRH": "CH", "ARN": "SE", "HEL": "FI", "WAW": "PL", "SYD": "AU", "MEL": "AU",
    "BNE": "AU", "PER": "AU", "AKL": "NZ",
    "MXP": "IT", "FCO": "IT", "MAD": "ES", "BCN": "ES", "LIS": "PT",
    "DUB": "IE", "VIE": "AT", "PRG": "CZ", "CPH": "DK", "OSL": "NO", "BRU": "BE",
    "BOM": "IN", "DEL": "IN", "MAA": "IN", "BLR": "IN",
    "BKK": "TH", "KUL": "MY", "SGN": "VN", "HAN": "VN", "MNL": "PH", "CGK": "ID",
    "DXB": "AE", "IST": "TR", "GRU": "BR", "GIG": "BR", "EZE": "AR", "SCL": "CL", "MEX": "MX"
}

COUNTRY_TO_COLOS = {}
for _colo, _cc in COLO_TO_COUNTRY.items():
    COUNTRY_TO_COLOS.setdefault(_cc, set()).add(_colo)

# Gemini / Antigravity 明确受限地区与机房（2026-12-03 起已正式开放香港 HK/HKG 与澳门 MO/MFM）
GEMINI_BLOCKED_COLOS = {
    "DME", "LED", "MSQ",
    "PEK", "PVG", "CAN", "SZX", "CTU", "CKG", "SHA", "TSN", "KMG", "HGH", "NKG", "WUH", "XIY"
}
GEMINI_BLOCKED_COUNTRIES = {"CN", "RU", "BY", "KP", "IR", "SY", "CU"}

# CFPilot 数据面参数（仅从环境变量或本机 ~/.cf-pulse-cfpilot.json 读取，严禁硬编码私人凭据）
def _load_cfpilot_probe_config():
    host = os.environ.get("CFPILOT_HOST", "").strip()
    path = os.environ.get("CFPILOT_PATH", "").strip()
    uuid_str = os.environ.get("CFPILOT_UUID", "").strip()
    if host and path and uuid_str:
        return host, path, uuid_str
    cfg_path = os.path.expanduser("~/.cf-pulse-cfpilot.json")
    if os.path.isfile(cfg_path):
        try:
            with open(cfg_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            host = host or str(data.get("host", "")).strip()
            path = path or str(data.get("path", "")).strip()
            uuid_str = uuid_str or str(data.get("uuid", "")).strip()
        except Exception:
            pass
    return host, path, uuid_str


def is_gemini_region_allowed(colo, loc):
    c = (colo or "").strip().upper()
    l = (loc or "").strip().upper()
    if c in GEMINI_BLOCKED_COLOS or l in GEMINI_BLOCKED_COUNTRIES:
        return False
    return True


def _ws_send_frame(ssock, payload):
    """发送标准客户端掩码 WebSocket 二进制帧"""
    mask = os.urandom(4)
    length = len(payload)
    header = bytearray([0x82])
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header.extend(length.to_bytes(2, "big"))
    else:
        header.append(0x80 | 127)
        header.extend(length.to_bytes(8, "big"))
    header.extend(mask)
    masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
    ssock.sendall(bytes(header) + masked)


def _ws_recv_exact(ssock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = ssock.recv(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def _ws_recv_frame(ssock):
    h = _ws_recv_exact(ssock, 2)
    if not h:
        return None
    opcode = h[0] & 0x0F
    length = h[1] & 0x7F
    if length == 126:
        ext = _ws_recv_exact(ssock, 2)
        if not ext:
            return None
        length = int.from_bytes(ext, "big")
    elif length == 127:
        ext = _ws_recv_exact(ssock, 8)
        if not ext:
            return None
        length = int.from_bytes(ext, "big")
    if h[1] & 0x80:
        mask = _ws_recv_exact(ssock, 4)
        data = _ws_recv_exact(ssock, length) if length else b""
        if data is None or mask is None:
            return None
        data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
    else:
        data = _ws_recv_exact(ssock, length) if length else b""
        if data is None:
            return None
    if opcode == 0x8:
        return None
    return data


def probe_gemini_via_cfpilot(target_host_or_ip, port=443,
                             cf_host="",
                             ws_path="",
                             uuid_str="",
                             timeout=4.5):
    """通过 CFPilot 数据面走真实 VLESS-WS 隧道访问 gemini.google.com，实测该入口 IP/域名是否真能用 Gemini。
    若本机未配置 CFPilot 凭据，则回退为地区放行模式。返回 (ok: bool, region_tag: str)"""
    if not (cf_host and ws_path and uuid_str):
        cf_host, ws_path, uuid_str = _load_cfpilot_probe_config()
    if not (cf_host and ws_path and uuid_str):
        return True, "REGION_OK"
    try:
        import base64
        sock = socket.create_connection((target_host_or_ip, int(port)), timeout=timeout)
        sock.settimeout(timeout)
        outer_ctx = ssl.create_default_context()
        outer_ctx.check_hostname = False
        outer_ctx.verify_mode = ssl.CERT_NONE
        ws_sock = outer_ctx.wrap_socket(sock, server_hostname=cf_host)
        ws_sock.settimeout(timeout)

        ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {ws_path} HTTP/1.1\r\n"
            f"Host: {cf_host}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {ws_key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        ws_sock.sendall(req.encode("ascii"))
        hdr_buf = b""
        while b"\r\n\r\n" not in hdr_buf and len(hdr_buf) < 4096:
            c = ws_sock.recv(1024)
            if not c:
                ws_sock.close()
                return False, "WS_FAIL"
            hdr_buf += c
        if b"101 " not in hdr_buf.split(b"\r\n", 1)[0]:
            ws_sock.close()
            return False, "WS_101_FAIL"

        # 构造 VLESS 头部（目标 gemini.google.com:443）
        uuid_bytes = bytes.fromhex(uuid_str.replace("-", ""))
        dest = b"gemini.google.com"
        vless_hdr = b"\x00" + uuid_bytes + b"\x00\x01\x01\xbb\x02" + bytes([len(dest)]) + dest

        # 内层内存 TLS 握手（SSLObject + MemoryBIO）穿透 VLESS 隧道直连 gemini.google.com
        in_bio = ssl.MemoryBIO()
        out_bio = ssl.MemoryBIO()
        inner_ctx = ssl.create_default_context()
        inner_ctx.check_hostname = False
        inner_ctx.verify_mode = ssl.CERT_NONE
        inner_tls = inner_ctx.wrap_bio(in_bio, out_bio, server_hostname="gemini.google.com")

        sent_vless_hdr = False
        got_vless_resp_hdr = False

        def flush_out():
            nonlocal sent_vless_hdr
            out_data = out_bio.read()
            if out_data:
                if not sent_vless_hdr:
                    sent_vless_hdr = True
                    _ws_send_frame(ws_sock, vless_hdr + out_data)
                else:
                    _ws_send_frame(ws_sock, out_data)

        def feed_in():
            nonlocal got_vless_resp_hdr
            frame = _ws_recv_frame(ws_sock)
            if frame is None:
                return False
            if not got_vless_resp_hdr:
                got_vless_resp_hdr = True
                if len(frame) < 2:
                    return False
                addon_len = frame[1]
                frame = frame[2 + addon_len:]
            if frame:
                in_bio.write(frame)
            return True

        # 执行内层 TLS 握手
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                inner_tls.do_handshake()
                flush_out()
                break
            except ssl.SSLWantReadError:
                flush_out()
                if not feed_in():
                    ws_sock.close()
                    return False, "TLS_EOF"
            except Exception:
                ws_sock.close()
                return False, "TLS_ERR"
        else:
            ws_sock.close()
            return False, "TLS_TIMEOUT"

        # 发送 Gemini 页面探测请求
        inner_tls.write(
            b"GET / HTTP/1.1\r\n"
            b"Host: gemini.google.com\r\n"
            b"User-Agent: Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36\r\n"
            b"Accept-Language: en-US,en;q=0.9\r\n"
            b"Connection: close\r\n\r\n"
        )
        flush_out()

        resp_chunks = bytearray()
        while time.time() < deadline and len(resp_chunks) < 90000:
            try:
                chunk = inner_tls.read(8192)
                if not chunk:
                    break
                resp_chunks.extend(chunk)
                # 拿到足够头部和特征标记即可提前结束
                if len(resp_chunks) >= 65536 or b"45631641" in resp_chunks:
                    break
            except ssl.SSLWantReadError:
                if not feed_in():
                    break
            except Exception:
                break

        try:
            ws_sock.close()
        except Exception:
            pass

        text = resp_chunks.decode("utf-8", errors="ignore")
        if not text:
            return False, "EMPTY"
        first_line = text.split("\r\n", 1)[0]
        if "403 " in first_line or "429 " in first_line or "451 " in first_line:
            return False, "BLOCKED"
        low = text.lower()
        if "/sorry/" in low or "not available in your country" in low or "country-not-available" in low:
            return False, "GEO_BLOCK"
        if "200 " in first_line or "302 " in first_line:
            m = re.search(r',2,1,200,"([A-Z]{3})"', text)
            if m:
                rc = m.group(1)
                if rc in ("CHN", "RUS", "BLR", "PRK", "IRN", "SYR", "CUB"):
                    return False, rc
                return True, rc
            if "45631641" in text or "gemini.google.com" in low:
                return True, "OK"
        return False, "UNAVAILABLE"
    except Exception:
        return False, "ERR"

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

def detect_my_public_ips():
    """同时探测本机真实 IPv4 / IPv6（及活跃代理出口 IP），构建防漏网照妖镜集合"""
    ips = set()
    # 1. 强制 IPv4 直连探测 Cloudflare 1.1.1.1 拿真实 IPv4
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(3.0)
        sock.connect(("1.1.1.1", 443))
        ctx = ssl.create_default_context()
        ssock = ctx.wrap_socket(sock, server_hostname="1.1.1.1")
        ssock.settimeout(3.0)
        ssock.sendall(b"GET /cdn-cgi/trace HTTP/1.1\r\nHost: 1.1.1.1\r\nConnection: close\r\n\r\n")
        raw = ssock.recv(2048).decode("utf-8", errors="ignore")
        ssock.close()
        for ln in raw.splitlines():
            if ln.startswith("ip="):
                v = ln.split("=", 1)[1].strip()
                if v:
                    ips.add(v)
    except Exception:
        pass

    # 2. 默认双栈/代理探测（补齐 IPv6 或透明代理/系统代理出口 IP）
    try:
        raw = fetch_url_text("https://speed.cloudflare.com/cdn-cgi/trace", timeout=4)
        for ln in raw.splitlines():
            if ln.startswith("ip="):
                v = ln.split("=", 1)[1].strip()
                if v:
                    ips.add(v)
    except Exception:
        pass
    return ips

def probe_single_non_cf_ip(ip, port, my_public_ips, timeout=3.0):
    """单点探测并严格鉴伪：仅放行真正能反代 CF 且绝非 CF 隐藏边缘/透传段的第三方 IP"""
    if not ip or is_cf_official_ip(ip):
        return None
    try:
        t0 = time.time()
        sock = socket.create_connection((ip, port), timeout=timeout)
        sock.settimeout(timeout)
        tcp_ms = round((time.time() - t0) * 1000, 1)

        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

        t1 = time.time()
        ssock = ctx.wrap_socket(sock, server_hostname="speed.cloudflare.com")
        ssock.settimeout(timeout)
        tls_ms = round((time.time() - t1) * 1000, 1)

        ssock.sendall(b"GET /cdn-cgi/trace HTTP/1.1\r\nHost: speed.cloudflare.com\r\nUser-Agent: CF-Pulse/3.0\r\nConnection: close\r\n\r\n")
        resp = ssock.recv(2048).decode("utf-8", errors="ignore")
        ssock.close()

        lines = resp.splitlines()
        if not lines or "200 " not in lines[0]:
            return None

        colo = ""
        trace_loc = ""
        trace_ip = ""
        for line in lines:
            if line.startswith("colo="):
                colo = line.split("=", 1)[1].strip().upper()
            elif line.startswith("loc="):
                trace_loc = line.split("=", 1)[1].strip().upper()
            elif line.startswith("ip="):
                trace_ip = line.split("=", 1)[1].strip()

        if not colo or not trace_ip:
            return None

        # 照妖镜核心铁律：
        # 1) trace_ip 命中本机 IPv4/IPv6 或代理出口 IP -> CF 隐藏边缘段直连透传，一票否决
        if trace_ip in my_public_ips:
            return None
        # 2) trace_ip 是 CF 官方段 -> 非第三方反代，一票否决
        if is_cf_official_ip(trace_ip):
            return None
        # 3) 返回 loc=CN 且来源 IP 不是目标机器本身 -> 透传了国内宽带 IP，一票否决
        if trace_loc == "CN" and trace_ip != ip:
            return None

        return {
            "ip": ip,
            "port": port,
            "colo": colo,
            "trace_loc": trace_loc,
            "exit_ip": trace_ip,
            "tcp_delay": tcp_ms,
            "tls_delay": tls_ms,
            "total_delay": round(tcp_ms + tls_ms, 1),
        }
    except Exception:
        return None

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
            region = params.get("region", "SJC,LAX,SFO,SEA").strip()
            port = int(params.get("port", 443))
            use_custom_file = False

            sys_proxy = get_system_proxy_url()
            if sys_proxy and _is_proxy_alive(sys_proxy):
                self.add_log(f"[⚠️ 提示] 检测到本机正开启系统代理 ({sys_proxy})，测速结果可能被代理污染，建议测速时直连或放行白名单。")

            # 1. 抽样处理（支持 CF 官方网段 vs 非 CF 第三方地区反代库）
            if source_mode == "proxy_pool":
                target_countries, target_colos = parse_region_targets(region)
                self.add_log(f"[*] 源模式: 非 CF 第三方反代库 | 目标地区: [{region}] -> 国家 {target_countries or 'ALL'} | 端口: {port}")
                pool = proxy_task_manager.get_candidates_for_region(region, port=port, logger=self.add_log)
                raw_candidates = []
                seen_ip = set()
                for item in pool:
                    ip_val = item["ip"]
                    if ip_val not in seen_ip and ":" not in ip_val and not is_cf_official_ip(ip_val):
                        seen_ip.add(ip_val)
                        raw_candidates.append(item)
                if not raw_candidates:
                    self.add_log("[!] 未拉取到匹配的第三方反代 IP，请检查网络或切换地区后重试。")
                    return

                # 预抽取候选（适当放大 1.5 倍以抵消照妖镜淘汰的隐藏 CF 段和死节点）
                if sample_count > 0:
                    random.shuffle(raw_candidates)
                    probe_batch = raw_candidates[:min(len(raw_candidates), max(sample_count, int(sample_count * 1.5)))]
                else:
                    probe_batch = raw_candidates[:300]

                my_public_ips = detect_my_public_ips()
                self.add_log(f"[*] 真非 CF 照妖镜预洗: 正在并发核验 {len(probe_batch)} 个候选，剔除 CF 隐藏边缘段与假反代 (本机出口: {', '.join(sorted(my_public_ips)) or '自动'})...")

                ips_for_cfst = []
                fake_cf_dropped = 0
                with concurrent.futures.ThreadPoolExecutor(max_workers=40) as vexec:
                    futs = {vexec.submit(probe_single_non_cf_ip, it["ip"], port, my_public_ips, 2.8): it for it in probe_batch}
                    for fut in concurrent.futures.as_completed(futs):
                        res = fut.result()
                        if res:
                            ips_for_cfst.append(res["ip"])
                        else:
                            fake_cf_dropped += 1

                if not ips_for_cfst:
                    self.add_log(f"[!] 照妖镜预洗完毕：全部 {len(probe_batch)} 个候选均为死节点或 CF 隐藏段，请放大采样数或切换地区/端口重试。")
                    return

                if sample_count > 0 and len(ips_for_cfst) > sample_count:
                    ips_for_cfst = ips_for_cfst[:sample_count]

                with open(SAMPLED_IP_TXT, "w", encoding="utf-8") as f:
                    f.write("\n".join(ips_for_cfst))
                use_custom_file = True
                self.add_log(f"[✓] 照妖镜预洗完成！已剔除 {fake_cf_dropped} 个死链/隐藏 CF 段，保留 {len(ips_for_cfst)} 个 100% 真非 CF 节点送入测速引擎...")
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
                    # 屏蔽 CloudflareSpeedTest 自带的写入 result.csv 提示（实际内存解析后即焚，零文档留存）
                    if "完整测速结果已写入" in cleaned or "result.csv" in cleaned:
                        continue
                    self.add_log(cleaned)

            self.process.wait()

            # 解析结果并严格截取前 limit 个
            if os.path.exists(RESULT_CSV):
                gemini_only = bool(params.get("gemini_only", False))
                fetch_limit = max(limit * 3, 25) if gemini_only else limit
                parsed = self._parse_csv(RESULT_CSV, limit=fetch_limit, port=port)

                if gemini_only and parsed:
                    self.add_log(f"[✨ Gemini 过滤] 正在剔除受限机房并通过 CFPilot 实测 {len(parsed)} 个候选节点是否真能打开 Gemini...")
                    # 先按受限机房初筛
                    pre_filtered = [it for it in parsed if is_gemini_region_allowed(it.get("colo"), "")]
                    verified = []
                    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as gexec:
                        fmap = {gexec.submit(probe_gemini_via_cfpilot, it["ip"], port): it for it in pre_filtered}
                        for fut in concurrent.futures.as_completed(fmap):
                            it = fmap[fut]
                            ok, tag = fut.result()
                            if ok:
                                it["gemini"] = tag
                                verified.append(it)
                            else:
                                self.add_log(f"    ✗ 剔除 Gemini 不可用节点: {it['ip']} ({it.get('colo','')}) -> {tag}")
                    # 按原延迟排序并截取 limit
                    verified.sort(key=lambda x: (float(x.get("delay") or 9999), -float(x.get("speed") or 0)))
                    parsed = verified[:limit]
                    self.add_log(f"[✓] Gemini 实测过滤完成！保留 {len(parsed)} 个实测可直通 Gemini 的节点。")
                else:
                    parsed = parsed[:limit]

                with self.lock:
                    self.results = parsed
                self.add_log(f"\n[✓] 测速完成！已挑选出排名前 {len(parsed)} 个最佳节点（纯内存呈现、零文件留存，支持一键复制）。")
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

    BUILTIN_PROXY_DOMAINS = [
        # CMLiussss.net 全区 + 全云厂维护系列
        ("ProxyIP.US.CMLiussss.net", "US"),
        ("ProxyIP.SG.CMLiussss.net", "SG"),
        ("ProxyIP.JP.CMLiussss.net", "JP"),
        ("ProxyIP.HK.CMLiussss.net", "HK"),
        ("ProxyIP.KR.CMLiussss.net", "KR"),
        ("ProxyIP.TW.CMLiussss.net", "TW"),
        ("ProxyIP.DE.CMLiussss.net", "DE"),
        ("ProxyIP.GB.CMLiussss.net", "GB"),
        ("ProxyIP.NL.CMLiussss.net", "NL"),
        ("ProxyIP.FR.CMLiussss.net", "FR"),
        ("ProxyIP.CA.CMLiussss.net", "CA"),
        ("ProxyIP.AU.CMLiussss.net", "AU"),
        ("ProxyIP.IN.CMLiussss.net", "IN"),
        ("ProxyIP.SE.CMLiussss.net", "SE"),
        ("ProxyIP.FI.CMLiussss.net", "FI"),
        ("ProxyIP.PL.CMLiussss.net", "PL"),
        ("ProxyIP.CH.CMLiussss.net", "CH"),
        ("ProxyIP.IT.CMLiussss.net", "IT"),
        ("ProxyIP.ES.CMLiussss.net", "ES"),
        ("ProxyIP.IE.CMLiussss.net", "IE"),
        ("ProxyIP.AT.CMLiussss.net", "AT"),
        ("ProxyIP.CZ.CMLiussss.net", "CZ"),
        ("ProxyIP.DK.CMLiussss.net", "DK"),
        ("ProxyIP.NO.CMLiussss.net", "NO"),
        ("ProxyIP.BE.CMLiussss.net", "BE"),
        ("ProxyIP.BR.CMLiussss.net", "BR"),
        ("ProxyIP.NZ.CMLiussss.net", "NZ"),
        ("ProxyIP.TH.CMLiussss.net", "TH"),
        ("ProxyIP.MY.CMLiussss.net", "MY"),
        ("ProxyIP.VN.CMLiussss.net", "VN"),
        ("ProxyIP.AE.CMLiussss.net", "AE"),
        ("ProxyIP.TR.CMLiussss.net", "TR"),
        ("ProxyIP.LV.CMLiussss.net", "LV"),
        ("ProxyIP.Oracle.CMLiussss.net", "N/A"),
        ("ProxyIP.DigitalOcean.CMLiussss.net", "N/A"),
        ("ProxyIP.Vultr.CMLiussss.net", "N/A"),
        ("ProxyIP.Alibaba.CMLiussss.net", "N/A"),
        ("ProxyIP.Tencent.CMLiussss.net", "N/A"),
        ("ProxyIP.Multacom.CMLiussss.net", "US"),
        ("ProxyIP.CMLiussss.net", "N/A"),
        # fxxk.dedyn.io 全区 + 全云厂系列
        ("proxyip.us.fxxk.dedyn.io", "US"),
        ("proxyip.sg.fxxk.dedyn.io", "SG"),
        ("proxyip.jp.fxxk.dedyn.io", "JP"),
        ("proxyip.hk.fxxk.dedyn.io", "HK"),
        ("proxyip.kr.fxxk.dedyn.io", "KR"),
        ("proxyip.tw.fxxk.dedyn.io", "TW"),
        ("proxyip.de.fxxk.dedyn.io", "DE"),
        ("proxyip.gb.fxxk.dedyn.io", "GB"),
        ("proxyip.nl.fxxk.dedyn.io", "NL"),
        ("proxyip.fr.fxxk.dedyn.io", "FR"),
        ("proxyip.ca.fxxk.dedyn.io", "CA"),
        ("proxyip.au.fxxk.dedyn.io", "AU"),
        ("proxyip.se.fxxk.dedyn.io", "SE"),
        ("proxyip.fi.fxxk.dedyn.io", "FI"),
        ("proxyip.pl.fxxk.dedyn.io", "PL"),
        ("proxyip.ch.fxxk.dedyn.io", "CH"),
        ("proxyip.it.fxxk.dedyn.io", "IT"),
        ("proxyip.es.fxxk.dedyn.io", "ES"),
        ("proxyip.in.fxxk.dedyn.io", "IN"),
        ("proxyip.br.fxxk.dedyn.io", "BR"),
        ("proxyip.aliyun.fxxk.dedyn.io", "N/A"),
        ("proxyip.oracle.fxxk.dedyn.io", "N/A"),
        ("proxyip.digitalocean.fxxk.dedyn.io", "N/A"),
        ("proxyip.vultr.fxxk.dedyn.io", "N/A"),
        ("proxyip.multacom.fxxk.dedyn.io", "US"),
        ("proxyip.fxxk.dedyn.io", "US"),
        # 其他社区高频高可用反代域名
        ("bpb.yousef.isegaro.com", "N/A"),
        ("proxyip.090227.xyz", "N/A"),
    ]

    def _parse_proxy_lines(self, raw_text, default_cc="N/A", source_name="bestcf"):
        """兼容解析 bestcf(天诚/S5公益) / cmliu baipiao / CFPilot relay-ips 等多种纯文本反代格式"""
        items = []
        cn_name_to_cc = {
            "新加坡": "SG", "坡县": "SG", "狮城": "SG", "印加坡": "SG",
            "日本": "JP", "东京": "JP", "大阪": "JP",
            "香港": "HK", "韩国": "KR", "首尔": "KR",
            "台湾": "TW", "台北": "TW", "美国": "US", "洛杉矶": "US", "圣何塞": "US",
            "德国": "DE", "法兰克福": "DE", "英国": "GB", "伦敦": "GB",
            "荷兰": "NL", "法国": "FR", "加拿大": "CA", "澳大利亚": "AU",
        }
        for line in raw_text.splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            remark = ""
            if "#" in s:
                addr, remark = s.split("#", 1)
            else:
                addr = s
            addr = addr.strip().split()[0]
            if addr.startswith("["):
                continue
            if ":" in addr:
                ip_val, p_str = addr.rsplit(":", 1)
                port_val = int(p_str) if p_str.isdigit() else 443
            else:
                ip_val, port_val = addr, 443
            ip_val = ip_val.strip()
            if not _is_valid_ip_str(ip_val) or is_cf_official_ip(ip_val):
                continue
            loc = default_cc.upper() if default_cc else "N/A"
            if loc == "N/A" and remark:
                # 1) 匹配 #SG / | SG | / -SG 等独立两位国家码
                m_cc = re.search(r"(?:^|[\s|\-_#(])([A-Z]{2})(?:$|[\s|\-_#)\d])", remark.upper())
                if m_cc and m_cc.group(1) in (
                    "SG", "JP", "HK", "KR", "TW", "US", "CA", "DE", "GB", "NL", "FR", "AU", "CH", "SE", "FI", "PL", "IN"
                ):
                    loc = m_cc.group(1)
                else:
                    for kw, cc_val in cn_name_to_cc.items():
                        if kw in remark:
                            loc = cc_val
                            break
            ip_type = "UNK"
            if "-RES-" in remark or "家宽" in remark or "住宅" in remark:
                ip_type = "RES"
            elif "-MOB-" in remark or "蜂窝" in remark:
                ip_type = "MOB"
            elif "-DC-" in remark:
                ip_type = "DC"
            items.append({
                "ip": ip_val,
                "port": port_val,
                "colo": "N/A",
                "loc": loc,
                "server_cc": loc,
                "ip_type": ip_type,
                "source": source_name
            })
        return items

    def fetch_country_pool(self, cc, logger=None):
        """按两位国家码直接拉取活跃分国反代库（bestcf 天诚1/天诚2/S5公益，含镜像兜底）"""
        log = logger or self.add_log
        cc = cc.upper()
        cc_low = cc.lower()
        cached = self.country_cache.get(cc)
        if cached and (time.time() - cached["ts"] < 1800) and cached["items"]:
            return list(cached["items"])

        collected = []
        seen = set()
        # 每个源配 raw.githubusercontent + bestcf.pages.dev 双镜像
        source_groups = [
            ("tc2", [
                f"https://raw.githubusercontent.com/free-nodes/bestcf/main/tiancheng2/{cc_low}.txt",
                f"https://bestcf.pages.dev/tiancheng2/{cc_low}.txt",
            ]),
            ("tc1", [
                f"https://raw.githubusercontent.com/free-nodes/bestcf/main/tiancheng/{cc_low}.txt",
                f"https://bestcf.pages.dev/tiancheng/{cc_low}.txt",
            ]),
            ("s5gy", [
                f"https://raw.githubusercontent.com/free-nodes/bestcf/main/s5gy/{cc_low}.txt",
                f"https://bestcf.pages.dev/s5gy/{cc_low}.txt",
            ]),
            ("cfnew-ipdb", [
                f"https://raw.githubusercontent.com/byJoey/cfnew-ipdb/main/country/{cc}.txt",
            ]),
        ]
        for tag, urls in source_groups:
            for url in urls:
                try:
                    raw = fetch_url_text(url, timeout=10)
                    parsed = self._parse_proxy_lines(raw, default_cc=cc, source_name=f"bestcf-{tag}")
                    if parsed:
                        for it in parsed:
                            key = f"{it['ip']}:{it['port']}"
                            if key not in seen:
                                seen.add(key)
                                collected.append(it)
                        break  # 主镜像成功即不请求备镜像
                except Exception:
                    continue

        if collected:
            self.country_cache[cc] = {"ts": time.time(), "items": collected}
            log(f"[✓] 已直拉 [{cc}] 专属非 CF 第三方反代库: {len(collected)} 个候选节点")
        return list(collected)

    def fetch_sources(self, logger=None):
        log = logger or self.add_log
        log("[*] 正在同步全球多源非 CF 反代数据库 (cmliu 全球国标库 + xgonce + CFPilot 官方双通池)...")
        new_items = []

        # 源 1: cmliu ACL4SSR baipiao.txt（4000+ 带国家码标签反代 IP，涵盖 SG/JP/HK/KR/TW/US/EU）
        try:
            raw = fetch_url_text("https://raw.githubusercontent.com/cmliu/ACL4SSR/main/baipiao.txt", timeout=15)
            parsed = self._parse_proxy_lines(raw, default_cc="N/A", source_name="cmliu")
            new_items.extend(parsed)
            log(f"[✓] 源1 (cmliu 全球国标反代库): 载入 {len(parsed)} 个非 CF 反代 IP")
        except Exception as e:
            log(f"[提示] 源1 请求跳过: {e}")

        # 源 2: xgonce 全球第三方反代 CSV
        try:
            raw = fetch_url_text("https://raw.githubusercontent.com/xgonce/Cloudflare_IP/main/result.csv", timeout=12)
            if len(raw) > 100:
                reader = csv.reader(io.StringIO(raw))
                next(reader, None)
                xg_cnt = 0
                for r in reader:
                    if len(r) >= 3:
                        ip_val = r[0].strip()
                        if not _is_valid_ip_str(ip_val) or is_cf_official_ip(ip_val):
                            continue
                        port_val = int(r[2].strip()) if r[2].strip().isdigit() else 443
                        loc_val = r[4].strip().upper() if len(r) > 4 else "N/A"
                        colo_val = r[5].strip().upper() if len(r) > 5 else "N/A"
                        new_items.append({
                            "ip": ip_val, "port": port_val, "colo": colo_val,
                            "loc": loc_val, "server_cc": loc_val, "ip_type": "UNK", "source": "xgonce"
                        })
                        xg_cnt += 1
                log(f"[✓] 源2 (xgonce 全球反代库): 载入 {xg_cnt} 个非 CF 第三方反代 IP")
        except Exception as e:
            log(f"[提示] 源2 请求跳过: {e}")

        # 源 3: CFPilot 官方每日实测双通反代清单（CF 通用 + X + YouTube 实测）
        try:
            raw = fetch_url_text("https://raw.githubusercontent.com/xmwengxing/CFPilot/main/data/relay-ips.txt", timeout=10)
            parsed = self._parse_proxy_lines(raw, default_cc="N/A", source_name="cfpilot-relay")
            new_items.extend(parsed)
            log(f"[✓] 源3 (CFPilot 官方双通反代池): 载入 {len(parsed)} 个高可用反代 IP")
        except Exception as e:
            log(f"[提示] 源3 请求跳过: {e}")

        # 源 4: wanwushequ/cfyxip 实时 CM 优选反代库（每小时更新）
        try:
            raw = fetch_url_text("https://raw.githubusercontent.com/wanwushequ/cfyxip/main/cmliu/all.txt", timeout=10)
            parsed = self._parse_proxy_lines(raw, default_cc="N/A", source_name="wanwu-cm")
            new_items.extend(parsed)
            log(f"[✓] 源4 (wanwushequ 实时反代库): 载入 {len(parsed)} 个非 CF 反代 IP")
        except Exception as e:
            log(f"[提示] 源4 请求跳过: {e}")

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
        """先按目标地区精准拉取与预过滤，再按端口筛选，彻底告别盲抽"""
        log = logger or self.add_log
        target_countries, target_colos = parse_region_targets(region)
        pool = []
        seen = set()

        # 1. 若指定了明确国家/地区，优先按国直拉专属非 CF 反代库（新加坡/日本/香港/韩国/台湾必出！）
        if target_countries:
            for cc in target_countries[:5]:
                for it in self.fetch_country_pool(cc, logger=log):
                    key = f"{it['ip']}:{it['port']}"
                    if key not in seen:
                        seen.add(key)
                        pool.append(it)

        # 2. 合并全网总库中匹配地区的节点（总库为空时自动同步一次，大幅补足各国 443 候选）
        if not self.cached_sources and (not target_countries or len(pool) < 80):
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

        # 3. 按端口筛选（port == 0 表示不限端口；精确匹配偏少时补充其他 TLS 端口）
        if port and int(port) > 0:
            exact = [c for c in pool if int(c.get("port", 443)) == int(port)]
            if len(exact) >= 15:
                return exact
            if exact:
                others = [c for c in pool if int(c.get("port", 443)) != int(port)]
                log(f"[提示] 目标地区端口 {port} 有 {len(exact)} 个候选，已优先排前并补充其余端口候选")
                return exact + others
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
            gemini_only = bool(params.get("gemini_only", False))

            sys_proxy = get_system_proxy_url()
            if sys_proxy and _is_proxy_alive(sys_proxy):
                self.add_log(f"[⚠️ 提示] 检测到本机正开启系统代理 ({sys_proxy})，当前 TCP/TLS 直连探针不受 HTTP 代理影响，但透明代理仍可能影响延迟。")

            target_countries, target_colos = parse_region_targets(region)

            # 双栈预探测本机真实 IPv4 + IPv6（及代理出口）：彻底识别并剔除所有 CF 隐藏边缘段
            my_public_ips = detect_my_public_ips()
            if my_public_ips:
                self.add_log(f"[*] 双栈真伪照妖镜就绪: 已锁定本机出口 ({', '.join(sorted(my_public_ips))})，自动剔除所有 CF 隐藏直连/透传假反代")

            candidates = []
            source_type = (params.get("source_type") or ("custom" if custom_sources else "cloud")).strip()
            if custom_sources:
                for line in custom_sources.splitlines():
                    item = line.strip()
                    if not item or item.startswith("#"):
                        continue
                    item = item.split("#", 1)[0].strip()
                    if ":" in item and not item.startswith("["):
                        parts = item.rsplit(":", 1)
                        host_val = parts[0].strip()
                        p_val = int(parts[1].strip()) if parts[1].strip().isdigit() else (target_port or 443)
                    else:
                        host_val = item
                        p_val = target_port or 443
                    if _is_valid_ip_str(host_val):
                        candidates.append({"ip": host_val, "port": p_val})
                    elif "." in host_val:
                        candidates.append({"domain": host_val, "ip": "", "port": p_val})
            elif source_type == "domains":
                self.add_log(f"[*] ProxyIP 域名优选模式: 正在校验 {len(self.BUILTIN_PROXY_DOMAINS)} 个社区活跃反代域名（自动解析最新 IP + 照妖镜验真）...")
                for dom, cc_hint in self.BUILTIN_PROXY_DOMAINS:
                    if target_countries and cc_hint != "N/A" and cc_hint not in target_countries:
                        continue
                    candidates.append({"domain": dom, "ip": "", "port": target_port or 443, "loc": cc_hint})
                if not candidates:
                    # 目标地区无明确标注时测全量社区域名，按实测结果筛选
                    for dom, cc_hint in self.BUILTIN_PROXY_DOMAINS:
                        candidates.append({"domain": dom, "ip": "", "port": target_port or 443, "loc": cc_hint})
            else:
                pool = self.get_candidates_for_region(region, port=target_port, logger=self.add_log)
                random.shuffle(pool)
                if residential_only:
                    # 上游库里真家宽占比低，自动适度放大采样池以提高命中率
                    effective_sample = min(len(pool), max(sample_count, 180))
                    if effective_sample > sample_count:
                        self.add_log(f"[🏠 家宽模式] 已自动扩大探测池至 {effective_sample} 个候选，测活后将实时核验住宅/蜂窝宽带属性...")
                    candidates = pool[:effective_sample]
                else:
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
                domain = cand.get("domain", "").strip()
                ip = cand.get("ip", "").strip()
                port = int(cand.get("port") or (target_port if target_port > 0 else 443))
                res = None
                if domain and not ip:
                    ips = _resolve_ipv4_list(domain, max_ips=6)
                    if not ips:
                        return None
                    for cand_ip in ips:
                        if self.stop_requested:
                            return None
                        r = probe_single_non_cf_ip(cand_ip, port, my_public_ips, timeout=3.5)
                        if r:
                            ip = cand_ip
                            res = r
                            break
                    if not res:
                        return None
                else:
                    if not ip:
                        return None
                    res = probe_single_non_cf_ip(ip, port, my_public_ips, timeout=3.5)
                    if not res:
                        return None
                cand_cc = (cand.get("loc") or "").upper()
                colo_cc = COLO_TO_COUNTRY.get(res["colo"], "")
                # 保留反代服务器本身的物理国家归属，不被 CF 边缘任播机房覆盖（修复新加坡/日韩台被误杀为 US）
                phys_cc = cand_cc if (cand_cc and cand_cc != "N/A") else (colo_cc or res["trace_loc"] or "N/A")
                return {
                    "domain": domain,
                    "ip": ip,
                    "port": port,
                    "colo": res["colo"],
                    "loc": phys_cc,
                    "colo_cc": colo_cc,
                    "ip_type": cand.get("ip_type", "UNK"),
                    "exit_ip": res["exit_ip"],
                    "tcp_delay": res["tcp_delay"],
                    "tls_delay": res["tls_delay"],
                    "total_delay": res["total_delay"],
                    "speed_mbps": 0.0,
                    "valid": True
                }

            with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as executor:
                futures = [executor.submit(probe, c) for c in candidates]
                for fut in concurrent.futures.as_completed(futures):
                    if self.stop_requested:
                        break
                    tested_count += 1
                    res = fut.result()
                    if res:
                        # 核验目标地区：匹配机房、物理国家或边缘国家任一即放行（不再误杀亚洲反代）
                        if not custom_sources and (target_countries or target_colos):
                            colo_match = res["colo"] in target_colos
                            cc_match = (res["loc"] in target_countries) or (res.get("colo_cc") in target_countries)
                            if not (colo_match or cc_match):
                                continue
                        # Gemini 受限区过滤（剔除 HKG/MFM/CN/RU 等）
                        if gemini_only and not is_gemini_region_allowed(res["colo"], res["loc"]):
                            continue
                        valid_nodes.append(res)
                        disp = f"{res['domain']} -> {res['ip']}" if res.get("domain") else res["ip"]
                        self.add_log(f"[✓] 存活非 CF 反代: {disp} (:{res['port']}) | 归属: {res['loc']} | 机房: {res['colo']} | TCP: {res['tcp_delay']}ms | TLS: {res['tls_delay']}ms")

            if self.stop_requested:
                self.add_log("\n[系统提示] 探测任务已被手动停止。")
                return

            valid_nodes.sort(key=lambda x: x["total_delay"])

            # 阶段 1.5: 家宽模式实时 IP 归属验真（剔除机房/云厂，只留真住宅/蜂窝）
            if residential_only and valid_nodes:
                self.add_log(f"\n[*] 家宽实时验真: 正在核验 {len(valid_nodes)} 个存活节点的真实运营商与机房属性...")
                intel_map = classify_ips_residential([n["ip"] for n in valid_nodes], logger=self.add_log)
                res_nodes = []
                dc_dropped = 0
                for n in valid_nodes:
                    info = intel_map.get(n["ip"], {})
                    n["ip_type"] = info.get("ip_type", "UNK")
                    n["isp"] = info.get("isp", "")
                    if info.get("country_code") and n.get("loc") in ("", "N/A"):
                        n["loc"] = info["country_code"]
                    if n["ip_type"] in ("RES", "MOB"):
                        res_nodes.append(n)
                        tag = "📱 蜂窝" if n["ip_type"] == "MOB" else "🏠 住宅"
                        self.add_log(f"    [✓] {tag}家宽确认: {n['ip']}:{n['port']} | {n['loc']} | {n['isp'] or '未知运营商'} | 延迟: {n['total_delay']}ms")
                    else:
                        dc_dropped += 1
                if not res_nodes:
                    self.add_log(f"\n[!] 家宽验真完成：本轮 {len(valid_nodes)} 个存活节点均为机房/云厂 IP（已全部剔除）。")
                    self.add_log("[提示] 建议将「采样数量」调大（如 200+）或切换地区后重试，不再混入机房 IP 凑数。")
                    with self.lock:
                        self.results = []
                    return
                self.add_log(f"[✓] 家宽验真完成！剔除 {dc_dropped} 个机房/云厂 IP，锁定 {len(res_nodes)} 个真实住宅/蜂窝家宽节点。")
                valid_nodes = res_nodes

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


class DomainTaskManager:
    """优选域名测速引擎：全量合并多源优选域名 + 指定地区自动附带固定地区反代域名，实测 TLS 延迟、真实机房、速度与 Gemini 解锁"""
    BUILTIN_DOMAINS = [
        "skk.moe", "www.visa.com.tw", "www.visakorea.com",
        "icook.tw", "cloudflare.182682.xyz", "cdn.cloudflare.182682.xyz",
        "node.cf.090227.xyz", "cf.090227.xyz", "www.visa.com.hk",
        "www.visa.com.sg", "www.visa.co.jp", "converse.co.jp",
        "edion.co.jp", "diesel.co.jp", "www.mizuno.com", "shop.glico.com",
        "bestcf.top", "store.ubi.com", "japan.com", "singapore.com",
        "time.is", "www.shopify.com", "www.udemy.com", "www.wto.org",
        "www.digitalocean.com"
    ]
    CLOUD_SOURCES = [
        "https://raw.githubusercontent.com/cmliu/CF-Pages-BestCF/main/cf_domains.txt",
        "https://raw.githubusercontent.com/wanwushequ/cfyxip/main/domain/Domain-AI-VPS789.txt",
        "https://raw.githubusercontent.com/wanwushequ/cfyxip/main/domain/Domain-TOP.txt",
        "https://raw.githubusercontent.com/wanwushequ/cfyxip/main/domain/Domain-Asia.txt",
        "https://raw.githubusercontent.com/wanwushequ/cfyxip/main/domain/all.txt",
        "https://raw.githubusercontent.com/LancelotRar/best-cf-domains/main/best-cf-domain.txt",
        "https://raw.githubusercontent.com/wanwushequ/cfyxip/main/domain/fiatnorm/all.txt",
        "https://raw.githubusercontent.com/wanwushequ/cfyxip/main/domain/ircf/all.txt",
        "https://raw.githubusercontent.com/wanwushequ/cfyxip/main/domain/qms/all.txt",
        "https://raw.githubusercontent.com/wanwushequ/cfyxip/main/domain/senflare/all.txt",
        "https://raw.githubusercontent.com/wanwushequ/cfyxip/main/domain/wuya/all.txt",
        "https://raw.githubusercontent.com/wanwushequ/cfyxip/main/domain/ygkkk/all.txt",
        "https://bestcf.pages.dev/domain/all.txt",
    ]
    REGION_HINTS = {
        "JP": (".jp", "japan", "tokyo", "osaka"),
        "SG": (".sg", "singapore"),
        "HK": (".hk", "hongkong"),
        "KR": (".kr", "korea", "seoul"),
        "TW": (".tw", "taiwan", "icook"),
        "DE": (".de", "germany"),
        "GB": (".uk", ".co.uk"),
        "FR": (".fr", "france"),
        "NL": (".nl",),
        "AU": (".au",),
        "CA": (".ca",),
        "IN": (".in",),
    }

    def __init__(self):
        self.lock = threading.Lock()
        self.is_running = False
        self.stop_requested = False
        self.logs = []
        self.results = []
        self.start_time = 0
        self.end_time = 0
        self._cloud_cache = {"ts": 0, "domains": []}

    def add_log(self, msg):
        with self.lock:
            self.logs.append(msg)
            if len(self.logs) > 2000:
                self.logs = self.logs[-1500:]

    def get_status(self):
        with self.lock:
            return {
                "is_running": self.is_running,
                "logs_count": len(self.logs),
                "results_count": len(self.results),
                "start_time": self.start_time,
                "end_time": self.end_time
            }

    def stop(self):
        with self.lock:
            if self.is_running:
                self.stop_requested = True

    def _fetch_cloud_domains(self):
        now = time.time()
        if self._cloud_cache["domains"] and (now - self._cloud_cache["ts"] < 1800):
            return list(self._cloud_cache["domains"])

        def _fetch_one(url):
            out = []
            try:
                raw = fetch_url_text(url, timeout=8)
                for line in raw.splitlines():
                    s = line.strip()
                    if not s or s.startswith("#"):
                        continue
                    s = s.split("#", 1)[0].strip().split(":", 1)[0].strip().lower()
                    if s and "." in s and " " not in s and not _is_valid_ip_str(s) and len(s) < 120:
                        out.append(s)
            except Exception:
                pass
            return out

        domains = []
        seen = set()
        for d in self.BUILTIN_DOMAINS:
            dl = d.lower()
            if dl not in seen:
                seen.add(dl)
                domains.append(dl)

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            for chunk in ex.map(_fetch_one, self.CLOUD_SOURCES):
                for s in chunk:
                    if s not in seen:
                        seen.add(s)
                        domains.append(s)

        self._cloud_cache = {"ts": now, "domains": domains}
        return list(domains)

    def _probe_single_ip(self, domain, ip, port=443, timeout=2.5, server_cc="", source_kind="cf"):
        try:
            t0 = time.time()
            sock = socket.create_connection((ip, int(port)), timeout=timeout)
            sock.settimeout(timeout)
            tcp_ms = round((time.time() - t0) * 1000, 1)

            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            t1 = time.time()
            ssock = ctx.wrap_socket(sock, server_hostname="speed.cloudflare.com")
            ssock.settimeout(timeout)
            tls_ms = round((time.time() - t1) * 1000, 1)

            ssock.sendall(b"GET /cdn-cgi/trace HTTP/1.1\r\nHost: speed.cloudflare.com\r\nConnection: close\r\n\r\n")
            resp = ssock.recv(2048).decode("utf-8", errors="ignore")
            ssock.close()
            lines = resp.splitlines()
            if not lines or "200 " not in lines[0]:
                return None
            colo = ""
            loc = ""
            for ln in lines:
                if ln.startswith("colo="):
                    colo = ln.split("=", 1)[1].strip().upper()
                elif ln.startswith("loc="):
                    loc = ln.split("=", 1)[1].strip().upper()
            if not colo:
                return None
            colo_cc = COLO_TO_COUNTRY.get(colo) or loc or "N/A"
            phys_cc = (server_cc.upper() if server_cc and server_cc.upper() != "N/A" else colo_cc)
            return {
                "domain": domain,
                "ip": ip,
                "port": int(port),
                "colo": colo,
                "loc": phys_cc,
                "colo_cc": colo_cc,
                "source_kind": source_kind,
                "tcp_delay": tcp_ms,
                "tls_delay": tls_ms,
                "total_delay": round(tcp_ms + tls_ms, 1),
                "speed_mbps": 0.0,
                "gemini": ""
            }
        except Exception:
            return None

    def _probe_domain(self, domain, port=443, timeout=2.5, server_cc="", source_kind="cf", max_ips=1):
        ips = _resolve_ipv4_list(domain, max_ips=max_ips)
        if not ips:
            return None
        best = None
        for ip in ips:
            if self.stop_requested:
                break
            r = self._probe_single_ip(domain, ip, port=port, timeout=timeout, server_cc=server_cc, source_kind=source_kind)
            if r:
                if best is None or r["total_delay"] < best["total_delay"]:
                    best = r
                # 反代指定域名找到首个低延迟可用 IP 即返，减少耗时
                if source_kind == "pinned" and r["total_delay"] < 1200:
                    break
        return best

    def run_test(self, params):
        with self.lock:
            if self.is_running:
                return False, "已有优选域名测速任务正在运行中"
            self.is_running = True
            self.stop_requested = False
            self.logs = []
            self.results = []
            self.start_time = time.time()
            self.end_time = 0

        t = threading.Thread(target=self._worker, args=(params,), daemon=True)
        t.start()
        return True, "优选域名测速已启动"

    def _worker(self, params):
        try:
            port = int(params.get("port", 443))
            region = (params.get("region") or "ALL").strip()
            limit_count = int(params.get("limit_count", 15))
            do_speed = bool(params.get("speed_test", True))
            gemini_only = bool(params.get("gemini_only", True))
            custom_raw = (params.get("custom_domains") or "").strip()

            target_countries, target_colos = parse_region_targets(region)
            has_region = bool(target_countries or target_colos)

            probe_jobs = []
            if custom_raw:
                seen = set()
                for ln in custom_raw.splitlines():
                    d = ln.strip().split("#", 1)[0].strip().split(":", 1)[0].strip().lower()
                    if d and "." in d and d not in seen:
                        seen.add(d)
                        probe_jobs.append((d, "", "cf", 2, 3.0))
                self.add_log(f"[*] 使用自定义域名列表: 共 {len(probe_jobs)} 个候选域名")
            else:
                self.add_log("[*] 正在并发拉取多源优选域名库 (CF-Pages-BestCF + bestcf/cfyxip 全部子库 + 内置精选)...")
                all_cf = self._fetch_cloud_domains()
                pinned_jobs = []
                if has_region:
                    for dom, cc_hint in ProxyIPTaskManager.BUILTIN_PROXY_DOMAINS:
                        if cc_hint != "N/A" and cc_hint in target_countries:
                            pinned_jobs.append((dom, cc_hint, "pinned", 6, 3.5))
                # 若指定地区，优先把域名含目标国后缀/关键词的排前面，并给最多 2 个 IP 探测机会
                hints = tuple(kw for cc in target_countries for kw in self.REGION_HINTS.get(cc, ()))
                builtin_set = {d.lower() for d in self.BUILTIN_DOMAINS}
                priority_cf, other_cf = [], []
                for d in all_cf:
                    if d in builtin_set or (hints and any(kw in d for kw in hints)):
                        priority_cf.append(d)
                    else:
                        other_cf.append(d)
                random.shuffle(other_cf)
                max_cf = 420 if has_region else 360
                selected_cf = (priority_cf + other_cf)[:max_cf]
                probe_jobs.extend(pinned_jobs)
                for d in selected_cf:
                    m_ips = 2 if (hints and any(kw in d for kw in hints)) else 1
                    probe_jobs.append((d, "", "cf", m_ips, 2.5))
                self.add_log(
                    f"[✓] 在线库去重共 {len(all_cf)} 个域名 | 本轮探测: "
                    f"反代指定域名 {len(pinned_jobs)} 个 + CF 优选域名 {len(selected_cf)} 个 "
                    f"| 目标地区: {region} | Gemini 过滤: {'开' if gemini_only else '关'}"
                )

            if not probe_jobs:
                self.add_log("[!] 没有可用的候选域名。")
                return

            valid_map = {}
            cf_matched = 0
            pinned_matched = 0
            self.add_log("[*] 阶段 1/2: 并发解析域名（反代指定域名多 IP 容错）、测量 TLS 延迟与真实机房...")
            with concurrent.futures.ThreadPoolExecutor(max_workers=32) as ex:
                futs = [
                    ex.submit(self._probe_domain, d, port, to, cc, kind, m_ips)
                    for (d, cc, kind, m_ips, to) in probe_jobs
                ]
                for fut in concurrent.futures.as_completed(futs):
                    if self.stop_requested:
                        break
                    r = fut.result()
                    if not r:
                        continue
                    if has_region:
                        if r["source_kind"] == "pinned":
                            if r["loc"] not in target_countries and r["colo"] not in target_colos:
                                continue
                        else:
                            if r["colo"] not in target_colos and r["loc"] not in target_countries:
                                continue
                    if gemini_only and not is_gemini_region_allowed(r["colo"], r["loc"]):
                        self.add_log(f"    ✗ 剔除受限区域名: {r['domain']} ({r['colo']})")
                        continue
                    dk = r["domain"].lower()
                    prev = valid_map.get(dk)
                    if prev is None or r["total_delay"] < prev["total_delay"]:
                        valid_map[dk] = r
                    tag_txt = "反代指定" if r["source_kind"] == "pinned" else "CF边缘"
                    if r["source_kind"] == "pinned":
                        pinned_matched += 1
                    else:
                        cf_matched += 1
                    self.add_log(f"[✓] [{tag_txt}] {r['domain']} -> {r['ip']} | 机房: {r['colo']} ({r['loc']}) | 延迟: {r['total_delay']}ms")

            valid = list(valid_map.values())
            if has_region and not custom_raw and cf_matched == 0:
                self.add_log("[提示] 普通 CF 域名按你当前网络就近分配机房，本轮未分到目标地区机房；上方「反代指定」域名可稳定直达目标地区。")

            if self.stop_requested:
                self.add_log("\n[系统提示] 任务已手动停止。")
                return

            valid.sort(key=lambda x: x["total_delay"])

            if gemini_only and valid:
                top_g = valid[:min(len(valid), max(limit_count * 2, 16))]
                self.add_log(f"\n[*] 正在通过 CFPilot 实测前 {len(top_g)} 个域名是否真正解锁 Gemini...")
                g_passed = []
                with concurrent.futures.ThreadPoolExecutor(max_workers=8) as gex:
                    fmap = {gex.submit(probe_gemini_via_cfpilot, item["ip"], port): item for item in top_g}
                    for fut in concurrent.futures.as_completed(fmap):
                        item = fmap[fut]
                        ok, tag = fut.result()
                        if ok:
                            item["gemini"] = tag
                            g_passed.append(item)
                        else:
                            self.add_log(f"    ✗ Gemini 实测不可用已剔除: {item['domain']} ({item['colo']}) -> {tag}")
                g_passed.sort(key=lambda x: x["total_delay"])
                valid = g_passed

            if do_speed and valid:
                top_sp = valid[:min(len(valid), max(limit_count, 10))]
                self.add_log(f"\n[*] 阶段 2/2: 对前 {len(top_sp)} 个优选域名执行 1MB 真实下载测速...")
                with concurrent.futures.ThreadPoolExecutor(max_workers=5) as spex:
                    fmap = {spex.submit(proxy_task_manager._measure_speed, item["ip"], port): item for item in top_sp}
                    for fut in concurrent.futures.as_completed(fmap):
                        item = fmap[fut]
                        item["speed_mbps"] = fut.result()
                        self.add_log(f"    ⚡ {item['domain']} ({item['colo']}) -> {item['speed_mbps']:.2f} MB/s | {item['total_delay']}ms")
                top_sp.sort(key=lambda x: (0 if x["speed_mbps"] > 0 else 1, -x["speed_mbps"], x["total_delay"]))
                final_res = top_sp[:limit_count]
            else:
                final_res = valid[:limit_count]

            with self.lock:
                self.results = final_res
            self.add_log(f"\n[✓] 优选域名完成！精选出 {len(final_res)} 个优质域名（纯内存展示，一键复制即可贴入 CFPilot 自定义域名库）。")
        except Exception as e:
            self.add_log(f"\n[错误] 优选域名异常: {e}")
        finally:
            with self.lock:
                self.is_running = False
                self.end_time = time.time()


domain_task_manager = DomainTaskManager()

def get_system_proxy_url():
    """自动嗅探系统代理或常见本地代理端口 (Throne/Clash/v2ray)，仅返回真正存活的代理"""
    env_p = os.environ.get("http_proxy") or os.environ.get("HTTP_PROXY") or os.environ.get("all_proxy") or os.environ.get("ALL_PROXY")
    if env_p and _is_proxy_alive(env_p):
        return env_p
    try:
        out = subprocess.check_output(['scutil', '--proxy'], text=True, timeout=1.2)
        http_en = re.search(r'HTTPEnable\s*:\s*1', out)
        http_host = re.search(r'HTTPProxy\s*:\s*(\S+)', out)
        http_port = re.search(r'HTTPPort\s*:\s*(\d+)', out)
        if http_en and http_host and http_port:
            cand = f"http://{http_host.group(1)}:{http_port.group(1)}"
            if _is_proxy_alive(cand):
                return cand
        socks_en = re.search(r'SOCKSEnable\s*:\s*1', out)
        socks_host = re.search(r'SOCKSProxy\s*:\s*(\S+)', out)
        socks_port = re.search(r'SOCKSPort\s*:\s*(\d+)', out)
        if socks_en and socks_host and socks_port:
            cand = f"socks5://{socks_host.group(1)}:{socks_port.group(1)}"
            if _is_proxy_alive(cand):
                return cand
    except Exception:
        pass
    for port in [2080, 10808, 10809, 7890, 7897, 20170, 20171, 8001]:
        try:
            s = socket.create_connection(("127.0.0.1", port), timeout=0.12)
            s.close()
            return f"http://127.0.0.1:{port}"
        except Exception:
            continue
    return None

def _is_valid_ip_str(val):
    try:
        ipaddress.ip_address(val.strip())
        return True
    except Exception:
        return False

def _resolve_ipv4_list(domain, max_ips=6):
    """解析域名并去重返回最多 max_ips 个 IPv4，避免单 IP 超时误杀整个多 IP 反代域名"""
    try:
        infos = socket.getaddrinfo(domain, 443, socket.AF_INET, socket.SOCK_STREAM)
        ips = list({ai[4][0] for ai in infos if ai and ai[4]})
        random.shuffle(ips)
        return ips[:max_ips]
    except Exception:
        return []

def fetch_non_cf_info():
    """多源并发竞速探测【纯非 CF 网站出站 IP】，自动校验响应头严格排除任何套 CF 的测 IP 站"""
    proxy_url = get_system_proxy_url()
    proxy_args = ["-x", proxy_url] if proxy_url else ["--noproxy", "*"]
    # 全部经过实测：100% 非 Cloudflare 托管（AWS / Google Cloud / 自有独立机房）
    endpoints = [
        ("checkip.amazonaws.com", "https://checkip.amazonaws.com", "text"),
        ("ipinfo.io", "https://ipinfo.io/json", "json"),
        ("ip-api.com", "http://ip-api.com/json?fields=status,query,country,countryCode,regionName,city,timezone,isp,org,as,mobile,proxy,hosting", "json"),
        ("ifconfig.me", "https://ifconfig.me/ip", "text"),
    ]

    def probe_one(item):
        name, u, fmt = item
        t0 = time.time()
        cmd = ["curl", "-sS", "-i", "-4", "-m", "5"] + proxy_args + [u]
        res = subprocess.run(cmd, capture_output=True, text=True)
        elapsed_ms = round((time.time() - t0) * 1000)
        if res.returncode != 0:
            return None
        normalized = res.stdout.replace("\r\n", "\n")
        if "\n\n" not in normalized:
            return None
        # 分离最后一个 HTTP 响应头与正文（兼容代理 CONNECT 200 头）
        parts = normalized.split("\n\n")
        if len(parts) < 2:
            return None
        headers_raw = parts[-2].lower()
        body = parts[-1].strip()
        # 严格防卧底：若任何测 IP 站点套上了 Cloudflare，直接拒收
        if "cf-ray:" in headers_raw or "server: cloudflare" in headers_raw:
            return None

        if fmt == "json" and body.startswith("{"):
            try:
                d = json.loads(body)
                ip_val = (d.get("ip") or d.get("query") or "").strip()
                if _is_valid_ip_str(ip_val):
                    d["ip"] = ip_val
                    d["probe_source"] = name
                    d["latency_ms"] = elapsed_ms
                    d["via_proxy"] = proxy_url or "直连/透明代理"
                    return d
            except Exception:
                return None
        elif fmt == "text":
            ip_val = body.splitlines()[0].strip() if body else ""
            if _is_valid_ip_str(ip_val):
                return {
                    "ip": ip_val,
                    "probe_source": name,
                    "latency_ms": elapsed_ms,
                    "via_proxy": proxy_url or "直连/透明代理"
                }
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
    return {"error": "纯非 CF 测 IP 接口全部超时或不可达"}

def fetch_cf_trace_info():
    """多源并发竞速探测【Cloudflare 网站出站 IP (ProxyIP 出口)】，返回机房/协议/耗时"""
    proxy_url = get_system_proxy_url()
    proxy_args = ["-x", proxy_url] if proxy_url else ["--noproxy", "*"]
    endpoints = [
        ("www.cloudflare.com", "https://www.cloudflare.com/cdn-cgi/trace"),
        ("1.1.1.1", "https://1.1.1.1/cdn-cgi/trace"),
        ("cloudflare-dns.com", "https://cloudflare-dns.com/cdn-cgi/trace")
    ]
    def probe_one(item):
        name, u = item
        t0 = time.time()
        cmd = ["curl", "-sS", "-m", "5"] + proxy_args + [u]
        res = subprocess.run(cmd, capture_output=True, text=True)
        elapsed_ms = round((time.time() - t0) * 1000)
        if res.returncode == 0 and "ip=" in res.stdout:
            lines = {}
            for line in res.stdout.splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    lines[k.strip()] = v.strip()
            if lines.get("ip"):
                lines["probe_source"] = name
                lines["latency_ms"] = elapsed_ms
                lines["via_proxy"] = proxy_url or "直连/透明代理"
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
    return {"error": "Cloudflare 站点出站探测失败（ProxyIP 可能未生效或已失效）"}

_IDC_KEYWORDS = (
    "cloud", "hosting", "datacenter", "data center", "server", "vps", "colocation",
    "amazon", "aws", "google", "oracle", "digitalocean", "vultr", "linode", "akamai",
    "hetzner", "ovh", "alibaba", "aliyun", "tencent", "huawei", "microsoft", "azure",
    "cloudflare", "choopa", "zenlayer", "cogent", "ntt", "gtt", "leaseweb", "contabo",
    "racknerd", "colocrossing", "psychz", "multacom", "buyvm", "frantech", "scaleway",
    "upcloud", "kamatera", "dedipath", "hosthatch", "greencloud", "bandwagon", "it7",
    "quadranet", "softlayer", "ibm", "equinix", "m247", "datapacket", "cdn77", "fastly",
    "limelight", "edgio", "netlab", "sharktech", "dmit", "claw", "ucloud", "kingsoft",
    "baidu", "jdcloud", "gcore", "krypt", "serverius", "tzulo", "privatelayer", "xtom",
    "misaka", "akile", "hytron", "bwh", "hostinger", "ionos", "strato", "kamatera",
    "datacamp", "cdn", "proxy", "vpn", "anonymous", "transit", "backbone", "hurricane electric",
)


def _is_idc_isp_text(isp_text):
    low = (isp_text or "").lower()
    return any(kw in low for kw in _IDC_KEYWORDS)


def classify_ips_residential(ip_list, logger=None):
    """批量实时识别 IP 是住宅家宽 (RES)、蜂窝 (MOB) 还是机房 (DC)：ip-api 批量初筛 + ipquery 复核"""
    unique_ips = []
    seen = set()
    for ip in ip_list:
        if ip and ip not in seen:
            seen.add(ip)
            unique_ips.append(ip)
    if not unique_ips:
        return {}

    proxy_url = get_system_proxy_url()
    proxy_args = ["-x", proxy_url] if proxy_url else ["--noproxy", "*"]
    result = {}
    ipapi_ok = False

    # 1. ip-api.com/batch 批量初筛（每批最多 100 个，1 次 HTTP 请求完成）
    for i in range(0, len(unique_ips), 100):
        chunk = unique_ips[i:i + 100]
        try:
            cmd = [
                "curl", "-sS", "-m", "8", "-X", "POST",
                "-H", "Content-Type: application/json",
                "-d", json.dumps(chunk),
            ] + proxy_args + [
                "http://ip-api.com/batch?fields=query,status,countryCode,isp,org,as,mobile,proxy,hosting"
            ]
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0 and res.stdout.strip().startswith("["):
                rows = json.loads(res.stdout)
                ipapi_ok = True
                for row in rows:
                    ip_val = row.get("query", "")
                    if not ip_val or row.get("status") != "success":
                        continue
                    isp = row.get("isp", "") or row.get("org", "")
                    org = row.get("org", "")
                    asn_str = row.get("as", "")
                    cc = row.get("countryCode", "")
                    combined = f"{isp} {org} {asn_str}"
                    is_dc = bool(row.get("hosting", False)) or is_cf_official_ip(ip_val) or _is_idc_isp_text(combined)
                    is_mob = bool(row.get("mobile", False))
                    if is_dc:
                        ip_type = "DC"
                    elif is_mob:
                        ip_type = "MOB"
                    else:
                        ip_type = "RES"
                    result[ip_val] = {"ip_type": ip_type, "isp": isp, "country_code": cc}
        except Exception:
            continue

    # 2. 对初筛为 RES/MOB 的候选（或 ip-api 失败时的全部 IP）用 ipquery.io 并发复核
    to_verify = [ip for ip in unique_ips if result.get(ip, {}).get("ip_type") in ("RES", "MOB")]
    if not ipapi_ok:
        to_verify = unique_ips[:40]
        if logger:
            logger("[提示] ip-api 批量接口暂不可用，自动切换 ipquery.io 逐个核验...")

    def _verify_one(ip_val):
        try:
            cmd = ["curl", "-sS", "-m", "4"] + proxy_args + [f"https://api.ipquery.io/{ip_val}"]
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0 and res.stdout.strip().startswith("{"):
                return ip_val, json.loads(res.stdout)
        except Exception:
            pass
        return ip_val, None

    if to_verify:
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            for ip_val, data in ex.map(_verify_one, to_verify):
                if not data:
                    continue
                isp_d = data.get("isp", {}) or {}
                risk = data.get("risk", {}) or {}
                loc = data.get("location", {}) or {}
                isp_name = isp_d.get("isp", "") or isp_d.get("org", "")
                org_name = isp_d.get("org", "")
                prev = result.get(ip_val, {"ip_type": "UNK", "isp": "", "country_code": ""})
                final_isp = prev["isp"] or isp_name
                final_cc = prev["country_code"] or loc.get("country_code", "")
                combined = f"{final_isp} {org_name} {isp_d.get('asn', '')}"
                is_dc = bool(risk.get("is_datacenter", False)) or is_cf_official_ip(ip_val) or _is_idc_isp_text(combined)
                is_mob = bool(risk.get("is_mobile", False)) or prev["ip_type"] == "MOB"
                if is_dc:
                    ip_type = "DC"
                elif is_mob:
                    ip_type = "MOB"
                else:
                    ip_type = "RES"
                result[ip_val] = {"ip_type": ip_type, "isp": final_isp, "country_code": final_cc}

    return result


def get_ip_intel(ip_str):
    if not ip_str:
        return {"error": "Missing IP"}
    proxy_url = get_system_proxy_url()
    proxy_args = ["-x", proxy_url] if proxy_url else ["--noproxy", "*"]
    ip_ver = "IPv6" if ":" in ip_str else "IPv4"
    cf_official = is_cf_official_ip(ip_str)

    intel = {
        "ip": ip_str,
        "ip_version": ip_ver,
        "country": "",
        "country_code": "",
        "city": "",
        "region": "",
        "timezone": "",
        "isp": "",
        "org": "",
        "asn": "",
        "is_datacenter": False,
        "is_mobile": False,
        "is_proxy": False,
        "is_vpn": False,
        "is_tor": False,
        "is_cf_official": cf_official,
        "ip_category": "",
        "risk_score": None,
        "risk_level": "暂未获取到风控数据",
        "risk_color": "slate",
        "intel_sources": []
    }

    def query_ipquery():
        try:
            cmd = ["curl", "-sS", "-m", "4"] + proxy_args + [f"https://api.ipquery.io/{ip_str}"]
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0 and res.stdout.strip().startswith("{"):
                return json.loads(res.stdout)
        except Exception:
            pass
        return None

    def query_ipapi():
        try:
            cmd = ["curl", "-sS", "-m", "4"] + proxy_args + [
                f"http://ip-api.com/json/{ip_str}?fields=status,country,countryCode,regionName,city,timezone,isp,org,as,asname,mobile,proxy,hosting"
            ]
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0 and res.stdout.strip().startswith("{"):
                d = json.loads(res.stdout)
                if d.get("status") == "success":
                    return d
        except Exception:
            pass
        return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
        f1 = ex.submit(query_ipquery)
        f2 = ex.submit(query_ipapi)
        d1 = f1.result()
        d2 = f2.result()

    # 融合 ip-api.com（地理/时区/ISP/移动/机房最全）
    if d2:
        intel["intel_sources"].append("ip-api")
        intel["country"] = d2.get("country", "")
        intel["country_code"] = d2.get("countryCode", "")
        intel["region"] = d2.get("regionName", "")
        intel["city"] = d2.get("city", "")
        intel["timezone"] = d2.get("timezone", "")
        intel["isp"] = d2.get("isp", "")
        intel["org"] = d2.get("org", "") or d2.get("asname", "")
        intel["asn"] = d2.get("as", "").split(" ")[0] if d2.get("as") else ""
        intel["is_datacenter"] = bool(d2.get("hosting", False))
        intel["is_mobile"] = bool(d2.get("mobile", False))
        intel["is_proxy"] = bool(d2.get("proxy", False))

    # 融合 ipquery.io（风控欺诈分 / VPN / Tor 最准）
    if d1:
        intel["intel_sources"].append("ipquery")
        loc = d1.get("location", {}) or {}
        isp_d = d1.get("isp", {}) or {}
        risk = d1.get("risk", {}) or {}
        if not intel["country"] and loc.get("country"):
            intel["country"] = loc.get("country", "")
            intel["country_code"] = loc.get("country_code", "")
            intel["region"] = loc.get("state", "")
            intel["city"] = loc.get("city", "")
        if not intel["timezone"] and loc.get("timezone"):
            intel["timezone"] = loc.get("timezone", "")
        if not intel["isp"]:
            intel["isp"] = isp_d.get("isp", "") or isp_d.get("org", "")
        if not intel["org"] and isp_d.get("org"):
            intel["org"] = isp_d.get("org", "")
        if not intel["asn"] and isp_d.get("asn"):
            intel["asn"] = str(isp_d.get("asn"))
        intel["is_datacenter"] = intel["is_datacenter"] or bool(risk.get("is_datacenter", False))
        intel["is_mobile"] = intel["is_mobile"] or bool(risk.get("is_mobile", False))
        intel["is_proxy"] = intel["is_proxy"] or bool(risk.get("is_proxy", False))
        intel["is_vpn"] = bool(risk.get("is_vpn", False))
        intel["is_tor"] = bool(risk.get("is_tor", False))
        if risk.get("risk_score") is not None:
            intel["risk_score"] = int(risk.get("risk_score"))

    # 兜底推算风控分（仅在 ipquery 无返回但 ip-api 有返回时）
    if intel["risk_score"] is None and d2:
        calc = 5
        if intel["is_datacenter"]:
            calc += 20
        if intel["is_proxy"]:
            calc += 35
        if intel["is_vpn"]:
            calc += 25
        if intel["is_tor"]:
            calc += 40
        intel["risk_score"] = min(100, calc)

    # 识别 CF 归属（包括非公开 CIDR 但 ISP 明确为 Cloudflare）
    isp_org_lower = f"{intel['isp']} {intel['org']} {intel['asn']}".lower()
    if "cloudflare" in isp_org_lower or intel["asn"] in ("AS13335", "13335", "AS209242", "209242"):
        intel["is_cf_official"] = True

    if intel["is_cf_official"]:
        intel["ip_category"] = "☁️ Cloudflare 机房"
    elif intel["is_mobile"]:
        intel["ip_category"] = "📱 移动蜂窝宽带 (Mobile)"
    elif intel["is_datacenter"]:
        intel["ip_category"] = "🏢 商业数据中心 (IDC 机房)"
    elif intel["intel_sources"]:
        intel["ip_category"] = "🏠 住宅家庭宽带 (Residential)"
    else:
        intel["ip_category"] = "未知网络类型"

    score = intel["risk_score"]
    if score is not None:
        if score <= 15:
            intel["risk_level"] = "极低风险 (极度纯净)"
            intel["risk_color"] = "emerald"
        elif score <= 40:
            intel["risk_level"] = "低风险 (正常可用)"
            intel["risk_color"] = "teal"
        elif score <= 70:
            intel["risk_level"] = "中度风险 (机房/代理标记)"
            intel["risk_color"] = "amber"
        else:
            intel["risk_level"] = "高风险 (易弹验证码/风控)"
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
        elif path == "/api/lifecycle":
            self._serve_lifecycle()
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
        elif path == "/api/domain/status":
            self._send_json(domain_task_manager.get_status())
        elif path == "/api/domain/logs":
            status = domain_task_manager.get_status()
            self._send_json({"logs": domain_task_manager.logs, "is_running": status["is_running"]})
        elif path == "/api/domain/results":
            self._send_json(domain_task_manager.results)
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
        elif path == "/api/domain/start":
            success, msg = domain_task_manager.run_test(params)
            self._send_json({"success": success, "message": msg})
        elif path == "/api/domain/stop":
            domain_task_manager.stop()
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

    def _serve_lifecycle(self):
        global _ACTIVE_STREAMS, _EVER_CONNECTED, _LAST_EMPTY_TS
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-store")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        try:
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
        except Exception:
            return

        with _LIFECYCLE_LOCK:
            _ACTIVE_STREAMS += 1
            _EVER_CONNECTED = True

        sock = self.connection
        try:
            while not _SHUTTING_DOWN.is_set():
                rlist, _, _ = select.select([sock], [], [], 10.0)
                if rlist:
                    try:
                        data = sock.recv(1, socket.MSG_PEEK)
                    except BlockingIOError:
                        continue
                    except Exception:
                        break
                    if not data:
                        break
                    try:
                        sock.recv(1024)
                    except Exception:
                        break
                else:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
        except Exception:
            pass
        finally:
            with _LIFECYCLE_LOCK:
                _ACTIVE_STREAMS = max(0, _ACTIVE_STREAMS - 1)
                if _ACTIVE_STREAMS == 0:
                    _LAST_EMPTY_TS = time.monotonic()

    def log_message(self, format, *args):
        return


_LIFECYCLE_LOCK = threading.Lock()
_ACTIVE_STREAMS = 0
_EVER_CONNECTED = False
_LAST_EMPTY_TS = 0.0
_SHUTTING_DOWN = threading.Event()


class LocalThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _lifecycle_watchdog(server):
    start_ts = time.monotonic()
    while not _SHUTTING_DOWN.is_set():
        time.sleep(0.5)
        now = time.monotonic()
        should_exit = False
        with _LIFECYCLE_LOCK:
            if _EVER_CONNECTED:
                if _ACTIVE_STREAMS == 0 and _LAST_EMPTY_TS > 0 and (now - _LAST_EMPTY_TS) >= 3.5:
                    should_exit = True
            elif (now - start_ts) >= 60.0:
                should_exit = True
        if should_exit:
            _SHUTTING_DOWN.set()
            for mgr in (task_manager, proxy_task_manager, domain_task_manager):
                try:
                    mgr.stop()
                except Exception:
                    pass
            try:
                server.shutdown()
            except Exception:
                os._exit(0)
            break


def run_server():
    bind_host = os.environ.get("CF_PULSE_HOST", "127.0.0.1")
    server = LocalThreadingHTTPServer((bind_host, PORT), RequestHandler)
    threading.Thread(target=_lifecycle_watchdog, args=(server,), daemon=True).start()
    print(f"CF-Pulse WebUI 已就绪: http://{bind_host}:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        _SHUTTING_DOWN.set()
        server.server_close()

if __name__ == "__main__":
    run_server()
