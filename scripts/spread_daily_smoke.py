#!/usr/bin/env python3
"""价差日 K 数据通道冒烟脚本（SPREAD-01 循迹弹）。

打印四品种（IF/IH/IC/IM）主连最近 5 根日 K，供肉眼核对与新浪/东财对拍。
用法（hub venv）：
    ./tradex/.venv/Scripts/python.exe scripts/spread_daily_smoke.py [根数]
"""
import sys

sys.path.insert(0, "tradex/src")

from tradex.service import futures_spread_service as svc

COUNT = int(sys.argv[1]) if len(sys.argv) > 1 else 5

for pid in ("IF", "IH", "IC", "IM"):
    result = svc.daily_bars(pid, count=COUNT)
    if not result.get("ok"):
        print(f"[{pid}] FAIL: {result.get('reason')}")
        continue
    print(f"[{pid}] {result['name']} 源={result['source']} 共 {len(result['bars'])} 根，最近 {COUNT} 根：")
    print("  date       open      high      low       close     volume")
    for b in result["bars"]:
        print(f"  {b['date']:<10} {b['open']:<9.2f} {b['high']:<9.2f} "
              f"{b['low']:<9.2f} {b['close']:<9.2f} {b['volume']:<.0f}")
