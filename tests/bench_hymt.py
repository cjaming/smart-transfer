"""
bench_hymt.py — HY-MT 本地大模型翻译性能压测脚本
====================================================
测试并发 10 / 100 / 1000 下的吞吐量、延迟分布、成功率

运行方式（两种模式）：
  1. 直连模式（默认，无需后端进程）：
       python tests/bench_hymt.py --mode direct
  2. HTTP 模式（需要后端服务运行中）：
       python tests/bench_hymt.py --mode http --host http://127.0.0.1:5000

注意：
  - 直连模式直接调用 translator.py，使用 http.client，完全绕过系统代理
  - HY-MT 为本地大模型，高并发时建议 --multiplier 1（每并发级别只发并发数量的请求）
"""

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

# ── 把 backend 目录加入 Python 路径 ──────────────────────────
SCRIPT_DIR = Path(__file__).parent
BACKEND_DIR = SCRIPT_DIR.parent / "backend"
sys.path.insert(0, str(BACKEND_DIR))

# ── 测试语料（短/中/长三种长度） ──────────────────────────────
SAMPLE_TEXTS = [
    # 短文本 ~20字
    ("en", "zh", "Hello world. Artificial intelligence is transforming industries."),
    # 中文本 ~60字
    ("en", "zh",
     "Machine translation has become increasingly accurate over the years. "
     "Modern neural network models can now handle complex sentences with multiple clauses "
     "and maintain context across longer passages."),
    # 长文本 ~150字
    ("zh", "en",
     "人工智能技术正在深刻改变各个行业的运作方式。从医疗诊断到金融风控，"
     "从自动驾驶到智能客服，AI的应用场景越来越广泛。大语言模型的出现，"
     "更是将自然语言处理推向了一个新的高度。翻译作为语言处理的重要组成部分，"
     "也在经历着前所未有的变革。专业的机器翻译系统不仅能够处理日常用语，"
     "还能理解专业术语和行业背景，为全球化沟通提供有力支撑。"),
]


@dataclass
class RequestResult:
    success: bool
    latency: float          # 单位：秒
    error: str = ""
    chars: int = 0          # 输入字符数


@dataclass
class BenchResult:
    concurrency: int
    total_requests: int
    duration: float         # 总耗时（秒）
    results: list = field(default_factory=list)

    @property
    def successes(self):
        return [r for r in self.results if r.success]

    @property
    def failures(self):
        return [r for r in self.results if not r.success]

    @property
    def success_rate(self):
        return len(self.successes) / len(self.results) * 100 if self.results else 0

    @property
    def tps(self):
        return len(self.successes) / self.duration if self.duration > 0 else 0

    @property
    def latencies(self):
        return sorted(r.latency for r in self.successes)

    def percentile(self, p):
        lats = self.latencies
        if not lats:
            return 0.0
        idx = int(len(lats) * p / 100)
        return lats[min(idx, len(lats) - 1)]

    def summary(self):
        lats = self.latencies
        return {
            "concurrency": self.concurrency,
            "total": self.total_requests,
            "success": len(self.successes),
            "fail": len(self.failures),
            "success_rate": round(self.success_rate, 2),
            "duration_s": round(self.duration, 2),
            "tps": round(self.tps, 2),
            "latency_min": round(min(lats), 3) if lats else 0,
            "latency_max": round(max(lats), 3) if lats else 0,
            "latency_mean": round(statistics.mean(lats), 3) if lats else 0,
            "latency_p50": round(self.percentile(50), 3),
            "latency_p90": round(self.percentile(90), 3),
            "latency_p99": round(self.percentile(99), 3),
            "errors": list({r.error for r in self.failures}),
        }


# ── 直连模式：在线程池中直接调用 translate() ──────────────────

def _translate_direct_worker(text: str, src: str, tgt: str) -> RequestResult:
    """在线程中直接调用 translator.translate()，返回 RequestResult"""
    from translator import translate as _translate, TranslateError
    t0 = time.perf_counter()
    try:
        result, _ = _translate(text, src, tgt, return_detected=True)
        latency = time.perf_counter() - t0
        return RequestResult(success=True, latency=latency, chars=len(text))
    except TranslateError as e:
        latency = time.perf_counter() - t0
        return RequestResult(success=False, latency=latency, error=str(e)[:80])
    except Exception as e:
        latency = time.perf_counter() - t0
        return RequestResult(success=False, latency=latency, error=type(e).__name__ + ": " + str(e)[:60])


async def run_bench_direct(concurrency: int, requests_per_level: int) -> BenchResult:
    """直连模式压测：用 ThreadPoolExecutor 实现并发（translator 是同步阻塞调用）"""
    texts = SAMPLE_TEXTS * (requests_per_level // len(SAMPLE_TEXTS) + 1)
    tasks_data = texts[:requests_per_level]

    loop = asyncio.get_event_loop()
    sem = asyncio.Semaphore(concurrency)
    results_out = []

    async def bounded(src, tgt, text):
        async with sem:
            return await loop.run_in_executor(
                executor, _translate_direct_worker, text, src, tgt
            )

    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        t0 = time.perf_counter()
        coros = [bounded(src, tgt, text) for src, tgt, text in tasks_data]
        results_out = await asyncio.gather(*coros)
        duration = time.perf_counter() - t0

    return BenchResult(concurrency=concurrency, total_requests=requests_per_level,
                       duration=duration, results=list(results_out))


# ── HTTP 模式：通过 aiohttp 调用后端 API ──────────────────────

def _ensure_aiohttp():
    try:
        import aiohttp
        return aiohttp
    except ImportError:
        print("正在安装 aiohttp ...")
        import subprocess
        subprocess.check_call([sys.executable, "-m", "pip", "install", "aiohttp"])
        import aiohttp
        return aiohttp


async def translate_one_http(session, url: str, text: str,
                              src: str, tgt: str) -> RequestResult:
    aiohttp = _ensure_aiohttp()
    payload = {"text": text, "src": src, "tgt": tgt}
    t0 = time.perf_counter()
    try:
        async with session.post(url, json=payload,
                                timeout=aiohttp.ClientTimeout(total=120)) as resp:
            data = await resp.json()
            latency = time.perf_counter() - t0
            if resp.status == 200 and "result" in data:
                return RequestResult(success=True, latency=latency, chars=len(text))
            else:
                return RequestResult(success=False, latency=latency,
                                     error=data.get("error", f"HTTP {resp.status}"))
    except asyncio.TimeoutError:
        return RequestResult(success=False, latency=time.perf_counter() - t0, error="Timeout")
    except Exception as e:
        return RequestResult(success=False, latency=time.perf_counter() - t0, error=str(e)[:80])


async def run_bench_http(host: str, concurrency: int, requests_per_level: int) -> BenchResult:
    aiohttp = _ensure_aiohttp()
    url = f"{host}/api/translate/text"
    texts = SAMPLE_TEXTS * (requests_per_level // len(SAMPLE_TEXTS) + 1)
    tasks_data = texts[:requests_per_level]

    sem = asyncio.Semaphore(concurrency)

    async def bounded(src, tgt, text, session):
        async with sem:
            return await translate_one_http(session, url, text, src, tgt)

    connector = aiohttp.TCPConnector(limit=min(concurrency, 500),
                                     limit_per_host=min(concurrency, 500))
    async with aiohttp.ClientSession(connector=connector) as session:
        t0 = time.perf_counter()
        coros = [bounded(src, tgt, text, session) for src, tgt, text in tasks_data]
        results = await asyncio.gather(*coros)
        duration = time.perf_counter() - t0

    return BenchResult(concurrency=concurrency, total_requests=requests_per_level,
                       duration=duration, results=list(results))


def switch_engine(host: str, engine: str):
    import urllib.request
    body = json.dumps({"engine": engine}).encode()
    req = urllib.request.Request(f"{host}/api/engine", data=body,
                                  headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read())


def check_health(host: str) -> dict:
    import urllib.request
    with urllib.request.urlopen(f"{host}/api/health", timeout=5) as resp:
        return json.loads(resp.read())


# ── HTML 报告生成 ─────────────────────────────────────────────
HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>HY-MT 压测报告</title>
<style>
  :root {{
    --primary: #3B5BDB;
    --success: #2F9E44;
    --warn: #E67700;
    --danger: #C92A2A;
    --bg: #F8F9FA;
    --surface: #FFFFFF;
    --border: #DEE2E6;
    --text: #212529;
    --text-muted: #868E96;
  }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui, sans-serif;
         background: var(--bg); color: var(--text); font-size: 14px; }}
  .container {{ max-width: 1100px; margin: 0 auto; padding: 32px 24px; }}
  .header {{ margin-bottom: 32px; }}
  .header h1 {{ font-size: 26px; font-weight: 700; color: var(--text); margin-bottom: 6px; }}
  .header .meta {{ color: var(--text-muted); font-size: 13px; }}
  .badge {{ display: inline-block; padding: 2px 10px; border-radius: 12px;
            font-size: 12px; font-weight: 600; margin-left: 8px; }}
  .badge-blue {{ background: #E7F0FF; color: var(--primary); }}
  .badge-green {{ background: #EBFBEE; color: var(--success); }}
  .badge-red {{ background: #FFF5F5; color: var(--danger); }}
  .cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 16px; margin-bottom: 32px; }}
  .card {{ background: var(--surface); border: 1px solid var(--border); border-radius: 12px;
           padding: 20px; }}
  .card .label {{ font-size: 12px; color: var(--text-muted); font-weight: 600;
                  text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 8px; }}
  .card .value {{ font-size: 28px; font-weight: 700; color: var(--primary); }}
  .card .sub {{ font-size: 12px; color: var(--text-muted); margin-top: 4px; }}
  .section {{ margin-bottom: 32px; }}
  .section h2 {{ font-size: 16px; font-weight: 700; margin-bottom: 14px;
                 padding-bottom: 8px; border-bottom: 2px solid var(--border); }}
  table {{ width: 100%; border-collapse: collapse; background: var(--surface);
           border-radius: 12px; overflow: hidden; border: 1px solid var(--border); }}
  th {{ background: #F1F3F5; padding: 10px 14px; text-align: left; font-size: 12px;
        font-weight: 600; color: var(--text-muted); text-transform: uppercase;
        letter-spacing: 0.05em; }}
  td {{ padding: 12px 14px; border-top: 1px solid var(--border); font-variant-numeric: tabular-nums; }}
  tr:hover td {{ background: #F8F9FA; }}
  .good {{ color: var(--success); font-weight: 600; }}
  .warn {{ color: var(--warn); font-weight: 600; }}
  .bad  {{ color: var(--danger); font-weight: 600; }}
  .chart-wrap {{ background: var(--surface); border: 1px solid var(--border);
                 border-radius: 12px; padding: 24px; margin-bottom: 16px; }}
  .chart-title {{ font-size: 13px; font-weight: 600; color: var(--text-muted);
                  margin-bottom: 16px; text-transform: uppercase; letter-spacing: 0.05em; }}
  .bar-group {{ margin-bottom: 16px; }}
  .bar-label {{ font-size: 12px; color: var(--text-muted); margin-bottom: 4px; display: flex;
                justify-content: space-between; }}
  .bar-track {{ height: 20px; background: var(--bg); border-radius: 6px; overflow: hidden; }}
  .bar-fill {{ height: 100%; border-radius: 6px; display: flex; align-items: center;
               padding: 0 8px; font-size: 11px; font-weight: 600; color: white; }}
  .bar-c10  {{ background: #74C0FC; }}
  .bar-c100 {{ background: #4C6EF5; }}
  .bar-c1000 {{ background: #1971C2; }}
  .errors-box {{ background: #FFF5F5; border: 1px solid #FFC9C9; border-radius: 8px;
                 padding: 12px 16px; font-size: 12px; color: var(--danger); margin-top: 8px; }}
  .mode-badge {{ background: #E8F5E9; color: #2F9E44; padding: 2px 10px; border-radius: 12px;
                 font-size: 12px; font-weight: 600; margin-left: 8px; }}
  footer {{ text-align: center; color: var(--text-muted); font-size: 12px;
            margin-top: 40px; padding-top: 20px; border-top: 1px solid var(--border); }}
</style>
</head>
<body>
<div class="container">
  <div class="header">
    <h1>[BENCH] HY-MT 翻译引擎压测报告
      <span class="badge badge-blue">{engine}</span>
      <span class="mode-badge">{mode}</span>
    </h1>
    <div class="meta">测试时间：{timestamp}  -  目标：{target}</div>
  </div>

  <!-- Summary cards -->
  <div class="cards">
    {summary_cards}
  </div>

  <!-- Latency comparison chart -->
  <div class="section">
    <h2>延迟对比（秒）</h2>
    <div class="chart-wrap">
      <div class="chart-title">P50 / P90 / P99 延迟</div>
      {latency_chart}
    </div>
  </div>

  <!-- TPS chart -->
  <div class="section">
    <h2>吞吐量对比（TPS）</h2>
    <div class="chart-wrap">
      <div class="chart-title">每秒成功翻译次数</div>
      {tps_chart}
    </div>
  </div>

  <!-- Detail table -->
  <div class="section">
    <h2>详细指标</h2>
    <table>
      <thead>
        <tr>
          <th>并发数</th><th>请求总量</th><th>成功</th><th>失败</th><th>成功率</th>
          <th>总耗时(s)</th><th>TPS</th>
          <th>P50(s)</th><th>P90(s)</th><th>P99(s)</th>
          <th>最慢(s)</th>
        </tr>
      </thead>
      <tbody>
        {table_rows}
      </tbody>
    </table>
    {error_boxes}
  </div>

  <footer>由 bench_hymt.py 生成 - 优译项目</footer>
</div>
</body>
</html>"""


def color_class(rate: float) -> str:
    if rate >= 95:
        return "good"
    elif rate >= 80:
        return "warn"
    return "bad"


def generate_report(summaries: list, target: str, engine: str, mode: str, output_path: str):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    best_tps = max(s["tps"] for s in summaries)
    overall_success = statistics.mean(s["success_rate"] for s in summaries)
    valid_p50s = [s["latency_p50"] for s in summaries if s["latency_p50"] > 0]
    best_p50 = min(valid_p50s) if valid_p50s else 0

    cards = f"""
    <div class="card">
      <div class="label">最高吞吐量</div>
      <div class="value">{best_tps:.1f}</div>
      <div class="sub">TPS（每秒成功请求数）</div>
    </div>
    <div class="card">
      <div class="label">平均成功率</div>
      <div class="value">{overall_success:.1f}%</div>
      <div class="sub">全并发级别平均</div>
    </div>
    <div class="card">
      <div class="label">最低 P50 延迟</div>
      <div class="value">{best_p50:.2f}s</div>
      <div class="sub">中位数延迟最小值</div>
    </div>
    <div class="card">
      <div class="label">测试并发级别</div>
      <div class="value">{len(summaries)}</div>
      <div class="sub">{ ' / '.join(str(s['concurrency']) for s in summaries) }</div>
    </div>
    """

    max_lat = max(s["latency_p99"] for s in summaries) or 1
    bar_classes = ["bar-c10", "bar-c100", "bar-c1000"]
    lat_chart = ""
    for i, s in enumerate(summaries):
        bc = bar_classes[i % 3]
        c = s["concurrency"]
        for metric, label in [("latency_p50", "P50"), ("latency_p90", "P90"), ("latency_p99", "P99")]:
            v = s[metric]
            pct = min(v / max_lat * 100, 100)
            lat_chart += f"""
            <div class="bar-group">
              <div class="bar-label"><span>并发{c} - {label}</span><span>{v:.3f}s</span></div>
              <div class="bar-track"><div class="bar-fill {bc}" style="width:{pct:.1f}%">{v:.3f}s</div></div>
            </div>"""

    max_tps = max(s["tps"] for s in summaries) or 1
    tps_chart = ""
    for i, s in enumerate(summaries):
        bc = bar_classes[i % 3]
        c = s["concurrency"]
        v = s["tps"]
        pct = min(v / max_tps * 100, 100)
        tps_chart += f"""
        <div class="bar-group">
          <div class="bar-label"><span>并发 {c}</span><span>{v:.2f} TPS</span></div>
          <div class="bar-track"><div class="bar-fill {bc}" style="width:{pct:.1f}%">{v:.2f} TPS</div></div>
        </div>"""

    rows = ""
    for s in summaries:
        sc = color_class(s["success_rate"])
        rows += f"""<tr>
          <td><strong>C{s['concurrency']}</strong></td>
          <td>{s['total']}</td>
          <td class="good">{s['success']}</td>
          <td class="{'bad' if s['fail'] > 0 else ''}">{s['fail']}</td>
          <td class="{sc}">{s['success_rate']:.1f}%</td>
          <td>{s['duration_s']:.1f}</td>
          <td><strong>{s['tps']:.2f}</strong></td>
          <td>{s['latency_p50']:.3f}</td>
          <td>{s['latency_p90']:.3f}</td>
          <td>{s['latency_p99']:.3f}</td>
          <td>{s['latency_max']:.3f}</td>
        </tr>"""

    error_boxes = ""
    for s in summaries:
        if s["errors"]:
            error_boxes += f"""<div class="errors-box">
              <strong>并发 {s['concurrency']} 错误信息：</strong>
              { ' | '.join(s['errors']) }
            </div>"""

    html = HTML_TEMPLATE.format(
        engine=engine, mode=mode, timestamp=timestamp, target=target,
        summary_cards=cards,
        latency_chart=lat_chart,
        tps_chart=tps_chart,
        table_rows=rows,
        error_boxes=error_boxes,
    )

    Path(output_path).write_text(html, encoding="utf-8")
    print(f"\n[FILE] 报告已生成: {output_path}")


# ── 主入口 ────────────────────────────────────────────────────
async def main():
    parser = argparse.ArgumentParser(description="HY-MT 翻译引擎压测脚本")
    parser.add_argument("--mode", choices=["direct", "http"], default="direct",
                        help="测试模式：direct=直连translator.py（默认），http=通过后端API")
    parser.add_argument("--host", default="http://127.0.0.1:5000",
                        help="HTTP模式下的后端地址")
    parser.add_argument("--engine", default="hy_mt", help="翻译引擎 (hy_mt)")
    parser.add_argument("--levels", default="10,100,1000", help="并发级别，逗号分隔")
    parser.add_argument("--multiplier", type=int, default=1,
                        help="请求数 = 并发数 × multiplier (默认 1，大模型推理慢)")
    parser.add_argument("--output", default="", help="报告输出路径（默认自动命名）")
    args = parser.parse_args()

    levels = [int(x) for x in args.levels.split(",")]

    # ── 直连模式初始化 ────────────────────────────────────────
    if args.mode == "direct":
        # 加载 .env 配置
        env_path = BACKEND_DIR / ".env"
        if env_path.exists():
            try:
                from dotenv import load_dotenv
                load_dotenv(str(env_path), override=True)
            except ImportError:
                pass
        # 强制使用指定引擎，清除代理
        os.environ["TRANSLATE_ENGINE"] = args.engine
        for v in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
            os.environ.pop(v, None)

        target = f"192.168.0.201:19891 (直连模式)"
        print(f"[START] 直连模式 — 直接调用 translator.py")
        print(f"   引擎: {args.engine}")
        print(f"   后端目录: {BACKEND_DIR}")

        # 验证连通性
        import http.client as _hc
        try:
            conn = _hc.HTTPConnection("192.168.0.201", 19891, timeout=3)
            conn.request("GET", "/v1/models",
                         headers={"Host": "192.168.0.201:19891", "Connection": "close"})
            r = conn.getresponse()
            raw = r.read()
            conn.close()
            import json as _j
            models = _j.loads(raw).get("data", [])
            model_id = models[0]["id"] if models else "unknown"
            print(f"   [OK] HY-MT 服务在线，模型: {model_id}")
        except Exception as e:
            print(f"   [FAIL] HY-MT 服务不可达: {e}")
            print("   请确认 192.168.0.201:19891 服务正在运行")
            sys.exit(1)

    # ── HTTP 模式初始化 ───────────────────────────────────────
    else:
        target = args.host
        print(f"[CHECK] 检查后端服务 {args.host} ...")
        try:
            health = check_health(args.host)
            print(f"   [OK] 服务正常，当前引擎: {health.get('engine')}")
        except Exception as e:
            print(f"   [FAIL] 后端服务不可达: {e}")
            print("   请先启动后端: cd backend && python app.py")
            sys.exit(1)

        print(f"\n[CONFIG] 切换到引擎: {args.engine}")
        try:
            result = switch_engine(args.host, args.engine)
            print(f"   [OK] {result.get('message', '已切换')}")
        except Exception as e:
            print(f"   [WARN]  引擎切换失败: {e}，使用当前引擎继续")

        if args.engine == "hy_mt":
            health = check_health(args.host)
            if health.get("hy_mt_status") == "error":
                print(f"   [FAIL] HY-MT 服务不可达: {health.get('hy_mt_error')}")
                sys.exit(1)
            print(f"   [OK] HY-MT 服务在线，模型: {health.get('hy_mt_model', 'unknown')}")

    print()
    summaries = []

    for level in levels:
        n = level * args.multiplier
        print(f"{'='*60}")
        print(f"> 并发 {level} - 总请求 {n} ...")

        if args.mode == "direct":
            bench = await run_bench_direct(level, n)
        else:
            bench = await run_bench_http(args.host, level, n)

        s = bench.summary()
        summaries.append(s)

        print(f"  [OK] 成功: {s['success']}/{s['total']} ({s['success_rate']:.1f}%)")
        print(f"  [TIME]  TPS: {s['tps']:.2f}  |  总耗时: {s['duration_s']:.1f}s")
        print(f"  [STATS] P50={s['latency_p50']:.3f}s  P90={s['latency_p90']:.3f}s  P99={s['latency_p99']:.3f}s")
        if s["errors"]:
            print(f"  [WARN]  错误: {', '.join(list(s['errors'])[:3])}")

        # 并发 ≥ 100 时加冷却时间
        if level >= 100 and level != levels[-1]:
            wait = 5
            print(f"  [WAIT] 冷却 {wait}s ...")
            await asyncio.sleep(wait)

    # 生成报告
    output = args.output or f"bench_report_{args.engine}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.html"
    mode_label = "直连模式" if args.mode == "direct" else "HTTP模式"
    generate_report(summaries, target, args.engine, mode_label, output)

    print("\n[DONE] 压测完成！")
    for s in summaries:
        rate_icon = "[OK]" if s["success_rate"] >= 95 else ("[WARN]" if s["success_rate"] >= 80 else "[FAIL]")
        print(f"   {rate_icon} 并发{s['concurrency']:4d} | TPS={s['tps']:6.2f} | "
              f"P50={s['latency_p50']:.3f}s | P99={s['latency_p99']:.3f}s | "
              f"成功率={s['success_rate']:.1f}%")


if __name__ == "__main__":
    asyncio.run(main())
