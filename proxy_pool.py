"""
美国代理池 - 从公开源抓取、测活、返回随机美国代理
"""

import time
import random
import logging
import threading
import os
import json
import math
from dataclasses import dataclass
from typing import Optional, List

from curl_cffi import requests as cffi_requests

logger = logging.getLogger(__name__)

# 代理源（优先美国）
SOURCES_TXT = [
    "https://api.proxyscrape.com/v2/?request=displayproxies&protocol=http&timeout=5000&country=US",
    "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt",
    "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt",
    "https://raw.githubusercontent.com/jetkai/proxy-list/main/online-proxies/txt/proxies-http.txt",
]

SOURCES_JSON = [
    "https://www.proxyscan.io/api/proxy?type=http&format=json&limit=20&country=US",
    "http://pubproxy.com/api/proxy?format=json&type=http&country=US",
]

# 测试连通性
TEST_URL = "https://api.ipify.org?format=json"
TEST_TIMEOUT = 6
MAX_TEST = 300
POOL_REFRESH_INTERVAL = 300
POOL_FILE = "proxy_pool.txt"


@dataclass
class ProxyItem:
    ip: str
    port: int
    ms: int

    @property
    def address(self) -> str:
        return f"{self.ip}:{self.port}"


class ProxyStats:
    """代理统计（自学习）"""
    STATS_FILE = "proxy_stats.json"

    def __init__(self):
        self._stats = {}
        self._lock = threading.Lock()
        self._load()

    def _load(self):
        if not os.path.exists(self.STATS_FILE):
            return
        try:
            with open(self.STATS_FILE, "r") as f:
                data = json.load(f)
                self._stats = data.get("proxies", {})
        except Exception:
            pass

    def _save(self):
        try:
            with open(self.STATS_FILE, "w") as f:
                json.dump({"proxies": self._stats, "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S")}, f, indent=2)
        except Exception:
            pass

    def record(self, proxy_address: str, success: bool):
        with self._lock:
            if proxy_address not in self._stats:
                self._stats[proxy_address] = {"success": 0, "failure": 0}
            if success:
                self._stats[proxy_address]["success"] += 1
            else:
                self._stats[proxy_address]["failure"] += 1
            self._save()
            logger.info(f"[ProxyStats] 记录 {proxy_address} -> {'success' if success else 'failure'}")

    def get_weight(self, proxy_address: str) -> float:
        s = self._stats.get(proxy_address, {"success": 0, "failure": 0})
        total = s["success"] + s["failure"]
        if total == 0:
            return 1.0  # 新代理默认权重1.0
        success_rate = s["success"] / total
        # (success_rate^2) * log(total+1)
        weight = (success_rate ** 2) * math.log(total + 1)
        return max(weight, 0.01)  # 最小权重0.01

    def weighted_choice(self, proxies: List[ProxyItem]) -> Optional[ProxyItem]:
        if not proxies:
            return None
        weights = [self.get_weight(p.address) for p in proxies]
        total = sum(weights)
        if total <= 0:
            return random.choice(proxies)
        r = random.uniform(0, total)
        cumulative = 0
        for i, p in enumerate(proxies):
            cumulative += weights[i]
            if r <= cumulative:
                return p
        return proxies[-1]


class ProxyPool:
    def __init__(self, pool_file: str = POOL_FILE):
        self._pool: List[ProxyItem] = []
        self._pool_file = pool_file
        self._lock = threading.Lock()
        self._refreshing = False
        self._refresh_thread: Optional[threading.Thread] = None
        self._stats = ProxyStats()
        self._load_from_file()

    def _load_from_file(self):
        if not os.path.exists(self._pool_file):
            return
        loaded = []
        try:
            with open(self._pool_file, "r") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    parts = line.split()
                    if not parts:
                        continue
                    addr = parts[0]
                    ms = 9999
                    if len(parts) > 1:
                        try:
                            ms = int(parts[1].rstrip("ms"))
                        except ValueError:
                            pass
                    if ":" in addr:
                        ip, port_str = addr.rsplit(":", 1)
                        try:
                            loaded.append(ProxyItem(ip=ip, port=int(port_str), ms=ms))
                        except ValueError:
                            pass
            if loaded:
                self._pool = loaded
                logger.info(f"[ProxyPool] 从文件加载了 {len(loaded)} 条代理")
        except Exception as e:
            logger.warning(f"[ProxyPool] 加载文件失败: {e}")

    def _save_to_file(self):
        try:
            with open(self._pool_file, "w") as f:
                for p in self._pool:
                    f.write(f"{p.address}\t{p.ms}ms\n")
        except Exception as e:
            logger.warning(f"[ProxyPool] 保存文件失败: {e}")

    def _fetch_all(self) -> List[tuple]:
        import requests
        proxies: List[tuple] = []

        for url in SOURCES_TXT:
            try:
                r = requests.get(url, timeout=10)
                if r.status_code == 200:
                    for line in r.text.splitlines():
                        line = line.strip()
                        if line and ":" in line and not line.startswith("#"):
                            proxies.append((line, ""))
            except Exception:
                pass

        for url in SOURCES_JSON:
            try:
                r = requests.get(url, timeout=12)
                if r.status_code != 200:
                    continue
                j = r.json()

                # proxyscan
                if isinstance(j, list) and j and isinstance(j[0], dict):
                    if j[0].get("Ip"):
                        for it in j:
                            ip, port = it.get("Ip"), it.get("Port")
                            cc = it.get("Country", "US") or "US"
                            if ip and port:
                                proxies.append((f"{ip}:{port}", cc))

                # pubproxy
                elif isinstance(j, dict) and "data" in j:
                    for it in j["data"]:
                        ipport = it.get("ipPort")
                        cc = it.get("country", "US") or "US"
                        if ipport:
                            proxies.append((ipport, cc))
            except Exception:
                pass

        return proxies

    def _test_one(self, proxy: str) -> Optional[ProxyItem]:
        try:
            t0 = time.time()
            session = cffi_requests.Session(
                proxies={"http": f"http://{proxy}", "https": f"http://{proxy}"},
                timeout=TEST_TIMEOUT,
                impersonate="chrome",
            )
            try:
                resp = session.get(TEST_URL)
                if resp.status_code == 200:
                    ms = int((time.time() - t0) * 1000)
                    ip, port_str = proxy.rsplit(":", 1)
                    return ProxyItem(ip=ip, port=int(port_str), ms=ms)
            finally:
                session.close()
        except Exception:
            pass
        return None

    def _do_refresh(self):
        if self._refreshing:
            return
        self._refreshing = True
        try:
            logger.info("[ProxyPool] 开始抓取...")
            raw = self._fetch_all()
            logger.info(f"[ProxyPool] 抓取到 {len(raw)} 条候选")

            if not raw:
                logger.warning("[ProxyPool] 未获取到任何代理源")
                return

            raw = raw[:MAX_TEST]
            working: List[ProxyItem] = []
            checked = 0

            MAX_WORKERS = 32
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
                futures = {ex.submit(self._test_one, p): p for p, _ in raw}
                for f in concurrent.futures.as_completed(futures):
                    checked += 1
                    try:
                        result = f.result()
                    except Exception:
                        continue
                    if result:
                        working.append(result)
                        logger.info(f"[ProxyPool] OK {result.address} {result.ms}ms [{len(working)}/{checked}]")
                    elif checked % 50 == 0:
                        logger.info(f"[ProxyPool] 进度 {len(working)}/{checked}")

            working.sort(key=lambda x: x.ms)
            with self._lock:
                self._pool = working
            self._save_to_file()
            logger.info(f"[ProxyPool] 完成，{len(working)} 个可用")

        except Exception as e:
            logger.error(f"[ProxyPool] 刷新异常: {e}")
        finally:
            self._refreshing = False

    def start_background_refresh(self):
        if self._refresh_thread is not None and self._refresh_thread.is_alive():
            return

        def _run():
            self._do_refresh()
            while True:
                time.sleep(POOL_REFRESH_INTERVAL)
                self._do_refresh()

        t = threading.Thread(target=_run, daemon=True)
        t.start()
        self._refresh_thread = t
        logger.info("[ProxyPool] 后台刷新线程已启动")

    def get_random(self) -> Optional[ProxyItem]:
        with self._lock:
            if not self._pool:
                return None
            return self._stats.weighted_choice(self._pool)

    def get_size(self) -> int:
        with self._lock:
            return len(self._pool)

    def record_feedback(self, proxy_address: str, success: bool):
        """记录代理注册结果（用于自学习）"""
        self._stats.record(proxy_address, success)

    def force_refresh(self):
        t = threading.Thread(target=self._do_refresh, daemon=True)
        t.start()


_proxy_pool: Optional[ProxyPool] = None


def get_pool() -> ProxyPool:
    global _proxy_pool
    if _proxy_pool is None:
        _proxy_pool = ProxyPool()
        _proxy_pool.start_background_refresh()
    return _proxy_pool
