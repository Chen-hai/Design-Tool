#!/usr/bin/env python3
# 机票价格监视：按 flight-watch.yml 的航线与日期查询当天最低价，
# 可选推送到飞书群机器人（仓库 Secret: FEISHU_WEBHOOK）。
import csv
import os
import sys
import time
from datetime import datetime, timezone

import yaml

CFG_PATH = "flight-watch.yml"
CSV_PATH = "data/flight-prices.csv"
FENCE = chr(96) * 3


def log(*a):
    print(*a, flush=True)


def load_cfg():
    with open(CFG_PATH, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    origin = str(cfg.get("origin") or "").strip().upper()
    dest = str(cfg.get("destination") or "").strip().upper()
    day = str(cfg.get("date") or "").strip()
    missing = [k for k, v in (("origin", origin), ("destination", dest), ("date", day)) if not v]
    if missing:
        log("[FATAL] flight-watch.yml 里还没填：" + ", ".join(missing))
        sys.exit(2)
    return cfg, origin, dest, day


def call_get_flights(kw):
    from fast_flights import get_flights
    try:
        return get_flights(**kw)
    except TypeError as e:
        log("[WARN] 当前版本不支持该参数，去掉 fetch_mode 重试：" + str(e))
        kw.pop("fetch_mode", None)
        return get_flights(**kw)


def patch_primp():
    try:
        import primp
    except Exception as e:
        log('[INFO] 没装 primp：' + str(e))
        return
    log('[INFO] primp 版本：' + str(getattr(primp, '__version__', '?')))
    orig = primp.Client

    class _Client:
        def __init__(self, *a, **kw):
            kw.pop('impersonate', None)
            self._inner = orig(*a, **kw)

        def __getattr__(self, name):
            return getattr(self._inner, name)

    primp.Client = _Client
    for name, mod in list(sys.modules.items()):
        if name.startswith('fast_flights') and getattr(mod, 'Client', None) is orig:
            setattr(mod, 'Client', _Client)


def query(origin, dest, day, retries=3):
    patch_primp()
    from fast_flights import FlightData, Passengers
    log('[INFO] fast_flights 版本：' + str(getattr(__import__('fast_flights'), '__version__', '?')))

    try:
        pax = Passengers(adults=1)
    except TypeError:
        pax = Passengers(adults=1, children=0, infants=0)

    kw = dict(
        flight_data=[FlightData(date=day, from_airport=origin, to_airport=dest)],
        trip="one-way",
        seat="economy",
        passengers=pax,
        fetch_mode="fallback",
    )
    err = None
    for i in range(1, retries + 1):
        try:
            return call_get_flights(kw)
        except Exception as e:
            err = e
            log("[WARN] 第 " + str(i) + " 次查询失败：" + str(e))
            time.sleep(5)
    log("[ERROR] 查询最终失败：" + str(err))
    return None


def to_money(p):
    if p is None:
        return None
    s = str(p).replace(",", "")
    num = "".join(ch for ch in s if ch.isdigit() or ch == ".")
    try:
        return float(num)
    except Exception:
        return None


def collect(res):
    rows = []
    for f in getattr(res, "flights", []) or []:
        rows.append({
            "name": str(getattr(f, "name", "") or ""),
            "dep": str(getattr(f, "departure", "") or ""),
            "arr": str(getattr(f, "arrival", "") or ""),
            "dur": str(getattr(f, "duration", "") or ""),
            "stops": str(getattr(f, "stops", "") or ""),
            "price_text": str(getattr(f, "price", "") or ""),
            "price": to_money(getattr(f, "price", None)),
        })
    rows.sort(key=lambda r: (r["price"] is None, r["price"] if r["price"] is not None else 0.0))
    return rows


def build_msg(origin, dest, day, rows, note=""):
    head = "✈️ " + day + "  " + origin + " → " + dest
    if not rows:
        return head + "\n\n今天没抓到价格（" + note + "）\n数据源：Google Flights"
    low = rows[0]
    lines = [head, "", "最低价：{0}  {1}→{2}  {3}  {4}".format(
        low["price_text"], low["dep"], low["arr"], low["dur"], low["stops"]).rstrip(), ""]
    for r in rows[1:4]:
        lines.append("· {0}  {1}→{2}  {3}".format(r["price_text"], r["dep"], r["arr"], r["dur"]).rstrip())
    lines += ["", "数据源：Google Flights",
              "抓取时间：" + datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")]
    return "\n".join(lines)


def push_feishu(text):
    url = (os.environ.get("FEISHU_WEBHOOK") or "").strip()
    if not url:
        log("[INFO] 没有配置 FEISHU_WEBHOOK，跳过飞书推送")
        return
    import requests
    try:
        r = requests.post(url, json={"msg_type": "text", "content": {"text": text}}, timeout=20)
        log("[INFO] 飞书推送 HTTP " + str(r.status_code) + " " + r.text[:200])
    except Exception as e:
        log("[WARN] 飞书推送失败：" + str(e))


def write_summary(text):
    p = os.environ.get("GITHUB_STEP_SUMMARY")
    if p:
        with open(p, "a", encoding="utf-8") as f:
            f.write(FENCE + "\n" + text + "\n" + FENCE + "\n")


def save_csv(origin, dest, day, rows):
    os.makedirs(os.path.dirname(CSV_PATH), exist_ok=True)
    new = not os.path.exists(CSV_PATH)
    low = rows[0] if rows else None
    with open(CSV_PATH, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["checked_at_utc", "flight_date", "origin", "destination", "lowest_price", "lowest_raw"])
        w.writerow([
            datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
            day, origin, dest,
            low["price"] if low else "",
            low["price_text"] if low else "",
        ])


def main():
    cfg, origin, dest, day = load_cfg()
    res = query(origin, dest, day)
    rows = collect(res) if res is not None else []
    note = "抓取失败或被限流" if res is None else ("没有可用航班" if not rows else "")
    msg = build_msg(origin, dest, day, rows, note)
    log(msg)
    write_summary(msg)
    push_feishu(msg)
    save_csv(origin, dest, day, rows)
    if not rows:
        sys.exit(1)


if __name__ == "__main__":
    main()
