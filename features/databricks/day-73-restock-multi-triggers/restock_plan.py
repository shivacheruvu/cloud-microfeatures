"""Task script for the day 73 restock planner. In the cloud run every trigger is paused, so this never runs; it shows
what each trigger's `source` parameter would select."""
import argparse

WINDOWS = {"supplier_drop": "lines on the manifests that just landed", "morning_plan": "the full store-day plan",
           "intraday_topup": "fast movers below their shelf minimum", "manual": "the full store-day plan"}

if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--source", default="manual")
    src = a.parse_args().source
    print(f"restock plan for {WINDOWS.get(src, WINDOWS['manual'])} (source={src})")
