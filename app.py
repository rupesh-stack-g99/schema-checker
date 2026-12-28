import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import pandas as pd
import requests
import streamlit as st

PSI_URL = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"
CRUX_URL = "https://chromeuxreport.googleapis.com/v1/records:queryRecord"

PSI_TIMEOUT = (10, 120)   # connect, read: a Lighthouse run is slow
CRUX_TIMEOUT = (10, 30)
ATTEMPTS = 4
WORKERS = 4

_lock = threading.Lock()
_next_slot = 0.0


def throttle(gap=0.5):
    """Space out request starts (about 120 per minute)."""
    global _next_slot
    with _lock:
        now = time.monotonic()
        wait = max(0.0, _next_slot - now)
        _next_slot = max(now, _next_slot) + gap
    time.sleep(wait)


def call(method, url, key, timeout, **kwargs):
    """Request with retries on timeouts, 429 and 5xx."""
    error = "Unknown error"
    for attempt in range(ATTEMPTS):
        throttle()
        try:
            r = requests.request(
                method, url, timeout=timeout,
                headers={"X-Goog-Api-Key": key}, **kwargs
            )
            if r.status_code in (200, 404):
                return r
            try:
                error = f"HTTP {r.status_code}: {r.json()['error']['message'][:150]}"
            except Exception:
                error = f"HTTP {r.status_code}"
            if r.status_code != 429 and r.status_code < 500:
                break  # bad key or bad URL: retrying will not help
        except requests.Timeout:
            error = "Timed out"
        except requests.RequestException as e:
            error = type(e).__name__
        if attempt < ATTEMPTS - 1:
            time.sleep(2 ** attempt * 2 + random.random())
    raise RuntimeError(error)


def field_data(url, key, device):
    """Real-user Core Web Vitals (75th percentile) from the CrUX API."""
    r = call("POST", CRUX_URL, key, CRUX_TIMEOUT, json={
        "url": url,
        "formFactor": "PHONE" if device == "mobile" else "DESKTOP",
    })
    if r.status_code == 404:
        return {"Field status": "No real-user data"}

    metrics = r.json()["record"]["metrics"]

    def p75(name):
        return metrics.get(name, {}).get("percentiles", {}).get("p75")

    lcp = p75("largest_contentful_paint")
    inp = p75("interaction_to_next_paint")
    cls = p75("cumulative_layout_shift")

    checks = [
        float(value) <= limit
        for value, limit in ((lcp, 2500), (inp, 200), (cls, 0.1))
        if value is not None
    ]
    if lcp is None or cls is None:
        verdict = "Not enough data"
    else:
        verdict = "Passed" if all(checks) else "Failed"

    return {"Field status": verdict, "LCP (ms)": lcp,
            "INP (ms)": inp, "CLS": cls}


def lab_data(url, key, device):
    """Lighthouse lab test from the PageSpeed Insights API."""
    r = call("GET", PSI_URL, key, PSI_TIMEOUT, params={
        "url": url, "strategy": device, "category": "performance",
    })
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")

    result = r.json()["lighthouseResult"]
    audits = result["audits"]
    score = result["categories"]["performance"]["score"]

    def value(name):
        number = audits.get(name, {}).get("numericValue")
        return None if number is None else round(number, 3)

    return {
        "Lab score": None if score is None else round(score * 100),
        "Lab LCP (ms)": value("largest-contentful-paint"),
        "Lab CLS": value("cumulative-layout-shift"),
        "Lab TBT (ms)": value("total-blocking-time"),
    }


def check_page(url, key, device, with_lab):
    row = {"URL": url, "Error": ""}
    errors = []
    try:
        row.update(field_data(url, key, device))
    except Exception as e:
        errors.append(f"Field: {e}")
    if with_lab:
        try:
            row.update(lab_data(url, key, device))
        except Exception as e:
            errors.append(f"Lab: {e}")
    row["Error"] = " | ".join(errors)
    return row


def render_cwv(urls):
    st.divider()
    st.subheader("⚡ Core Web Vitals")

    key = st.text_input("Google API key", type="password")
    device = st.selectbox("Device", ["mobile", "desktop"])
    with_lab = st.checkbox("Also run Lighthouse lab test (slow)")
    limit = st.number_input(
        "Pages to check", min_value=1, max_value=len(urls),
        value=min(25, len(urls))
    )

    # Finished rows are kept, so a second click only does what is left
    store = st.session_state.setdefault("cwv", {})
    selected = urls[:int(limit)]
    ids = {u: (u, device, with_lab) for u in selected}

    if st.button("Check / retry failed"):
        if not key:
            st.error("Enter an API key.")
        else:
            todo = [u for u in selected
                    if ids[u] not in store or store[ids[u]]["Error"]]
            if todo:
                progress = st.progress(0)
                with ThreadPoolExecutor(max_workers=WORKERS) as pool:
                    futures = {
                        pool.submit(check_page, u, key, device, with_lab): u
                        for u in todo
                    }
                    for i, future in enumerate(as_completed(futures), 1):
                        store[ids[futures[future]]] = future.result()
                        progress.progress(i / len(todo))
                progress.empty()

    rows = [store[ids[u]] for u in selected if ids[u] in store]
    if rows:
        table = pd.DataFrame(rows)
        failed = int((table["Error"] != "").sum())
        st.write(f"Checked {len(rows)}, with errors: {failed}")
        st.dataframe(table, hide_index=True, use_container_width=True)
        st.download_button(
            "📥 Download CWV CSV",
            table.to_csv(index=False).encode("utf-8-sig"),
            "cwv_results.csv", "text/csv"
        )
