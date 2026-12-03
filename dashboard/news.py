"""Economic calendar: high-impact lockout windows and countdown (§6.6)."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

ET = "America/New_York"


def load_calendar(path: str | Path, impacts=("high",)) -> pd.DataFrame:
    df = pd.read_csv(path)
    df["ts"] = pd.to_datetime(df["ts"], utc=True).dt.tz_convert(ET)
    df = df[df["impact"].str.lower().isin(impacts)]
    return df.sort_values("ts").reset_index(drop=True)[["ts", "name", "impact"]]


def lockout(now: pd.Timestamp, events: pd.DataFrame, before_min: float = 5, after_min: float = 5,
            alert_min: float = 2) -> dict:
    """Locked when ev - before <= now <= ev + after (both ends inclusive)."""
    b, a = pd.Timedelta(minutes=before_min), pd.Timedelta(minutes=after_min)
    out = {"locked": False, "current": None, "next": None, "next_name": None, "countdown_s": None,
           "alert_due": False}
    if events is None or events.empty:
        return out
    ts = events["ts"]
    cur = events[(ts - b <= now) & (now <= ts + a)]
    if len(cur):
        out["locked"] = True
        out["current"] = f"{cur['name'].iloc[0]} {cur['ts'].iloc[0]:%H:%M}"
    nxt = events[ts > now]
    if len(nxt):
        t = nxt["ts"].iloc[0]
        out["next"], out["next_name"] = t, nxt["name"].iloc[0]
        out["countdown_s"] = (t - now).total_seconds()
        lock_start = t - b
        out["alert_due"] = lock_start - pd.Timedelta(minutes=alert_min) <= now < lock_start
    return out


def from_cfg(cfg: dict, now: pd.Timestamp, events: pd.DataFrame) -> dict:
    n = cfg.get("news", {})
    return lockout(now, events, n.get("lockout_before_min", 5), n.get("lockout_after_min", 5),
                   n.get("alert_before_min", 2))
