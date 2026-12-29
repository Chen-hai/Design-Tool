#!/usr/bin/env python3
# 机票价格监视：通过 SerpApi 的 Google Flights 接口查询指定日期、指定航线的最低价。
# 需要仓库 Secret：SERPAPI_KEY（serpapi.com 免费额度每月 100 次）
# 可选仓库 Secret：FEISHU_WEBHOOK（飞书群机器人），未配置则只写到 Actions 摘要与 CSV。
import csv
import os
import sys
from datetime import datetime, timezone

import requests
import yaml

CFG_PATH = "flight-watch.yml"
CSV_PATH = "data/flight-prices.csv"
API = "https://serpapi.com/search.json"
FENCE = chr(96) * 3
NL = chr(10)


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


def query(origin, dest, day, key):
    params = {
        "engine": "google_flights",
        "departure_id": origin,
        "arrival_id": dest,
        "outbound_date": day,
        "type": "2",
        "currency": "CNY",
        "hl": "zh-cn",
        "gl": "cn",
        "api_key": key,
    }
    r = requests.get(API, params=params, timeout=60)
    log("[INFO] SerpApi HTTP " + str(r.status_code))
    data = r.json()
    if data.get("error"):
        raise RuntimeError("接口返回错误：" + str(data.get("error")))
    return data


def fmt_dur(minutes):
    try:
        m = int(minutes)
    except Exception:
        return str(minutes or "")
    if m >= 60:
        return "{0}小时{1}分".format(m // 60, m % 60)
    return "{0}分钟".format(m)


def collect(data):
    rows = []
    for group in ("best_flights", "other_flights"):
        for it in data.get(group) or []:
            legs = it.get("flights") or []
            if not legs:
                continue
            first = legs[0]
            last = legs[-1]
            stops = "直飞" if len(legs) == 1 else "转{0}次".format(len(legs) - 1)
            price = it.get("price")
            rows.append({
                "price": price,
                "price_text": ("¥" + format(price, ",")) if isinstance(price, (int, float)) else "",
                "airline": str(first.get("airline") or "").strip(),
                "dep": str((first.get("departure_airport") or {}).get("time") or ""),
                "arr": str((last.get("arrival_airport") or {}).get("time") or ""),
                "dur": fmt_dur(it.get("total_duration")),
                "stops": stops,
            })
    rows.sort(key=lambda x: (x["price"] is None, x["price"] or 0))
    return rows


def build_msg(origin, dest, day, rows, note="", link=""):
    head = "✈️ " + day + "  " + origin + " → " + dest
    if not rows:
        body = head + NL + NL + "今天没抓到价格" + ("（" + note + "）" if note else "")
    else:
        low = rows[0]
        out = [head, "", "最低价：{0}  {1}  {2}→{3}  {4}  {5}".format(
            low["price_text"], low["airline"], low["dep"], low["arr"], low["dur"], low["stops"]).rstrip(), ""]
        for x in rows[1:4]:
            out.append("· {0}  {1}  {2}→{3}  {4}".format(
                x["price_text"], x["airline"], x["dep"], x["arr"], x["dur"]).rstrip())
        body = NL.join(out)
    tail = ["", "数据源：Google Flights（SerpApi）",
            "查询时间：" + datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")]
    if link:
        tail.append("查看原页面：" + link)
    return body + NL.join(tail)


def push_feishu(text):
    url = (os.environ.get("FEISHU_WEBHOOK") or "").strip()
    if not url:
        log("[INFO] 没有配置 FEISHU_WEBHOOK，跳过飞书推送")
        return
    try:
        r = requests.post(url, json={"msg_type": "text", "content": {"text": text}}, timeout=20)
        log("[INFO] 飞书推送 HTTP " + str(r.status_code) + " " + r.text[:160])
    except Exception as e:
        log("[WARN] 飞书推送失败：" + str(e))


def write_summary(text):
    p = os.environ.get("GITHUB_STEP_SUMMARY")
    if p:
        with open(p, "a", encoding="utf-8") as f:
            f.write(FENCE + NL + text + NL + FENCE + NL)


def save_csv(origin, dest, day, rows):
    os.makedirs(os.path.dirname(CSV_PATH), exist_ok=True)
    new = not os.path.exists(CSV_PATH)
    low = rows[0] if rows else None
    with open(CSV_PATH, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["checked_at_utc", "flight_date", "origin", "destination", "lowest_price", "airline"])
        w.writerow([
            datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
            day, origin, dest,
            low["price"] if low else "",
            low["airline"] if low else "",
        ])


def main():
    key = (os.environ.get("SERPAPI_KEY") or "").strip()
    if not key:
        log("[SKIP] 还没有配置 SERPAPI_KEY，本次跳过。去 serpapi.com 注册后把 Key 加到仓库 Secrets 即可。")
        write_summary("还没有配置 SERPAPI_KEY，本次跳过（配置后即可正常查询）。")
        return
    cfg, origin, dest, day = load_cfg()
    rows = []
    note = ""
    link = ""
    try:
        data = query(origin, dest, day, key)
        rows = collect(data)
        link = str((data.get("search_metadata") or {}).get("google_flights_url") or "")
        if not rows:
            note = "该日期没有返回航班"
    except Exception as e:
        note = str(e)
        log("[ERROR] 查询失败：" + str(e))
    msg = build_msg(origin, dest, day, rows, note, link)
    log(msg)
    write_summary(msg)
    push_feishu(msg)
    save_csv(origin, dest, day, rows)
    if not rows:
        sys.exit(1)


if __name__ == "__main__":
    main()
