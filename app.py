# --- Update inside analyze_schema(html, url) ---
def analyze_schema(html, url):
    soup = BeautifulSoup(html, 'html.parser')
    nodes, issues, raw_blocks = [], [], []

    for i, script in enumerate(soup.find_all('script', type='application/ld+json'), 1):
        raw = (script.string or script.get_text() or "").strip()
        if not raw:
            issues.append(issue("Error", "JSON-LD", f"block #{i}", "Empty JSON-LD script block"))
            continue
        parsed = clean_and_parse_json(raw)
        if parsed is None:
            issues.append(issue("Error", "JSON-LD", f"block #{i}", "Invalid JSON – block cannot be parsed"))
            continue
        raw_blocks.append({"source": f"JSON-LD #{i}", "payload": parsed})
        collect_nodes(parsed, "JSON-LD", nodes)

    try:
        md = extruct.extract(html, base_url=url, syntaxes=['microdata'])
        for idx, item in enumerate(md.get('microdata', []), 1):
            norm = normalize_microdata(item)
            raw_blocks.append({"source": f"Microdata #{idx}", "payload": norm})
            collect_nodes(norm, "Microdata", nodes)
    except Exception:
        pass

    # ... [keep existing node_rows, dup_issues, products, ratings logic unchanged] ...

    types = sorted({t for n in nodes for t in n["types"]})
    return {
        "types": types,
        "product": f"✅ Yes ({len(products)})" if products else "—",
        "rating": rating_txt,
        "dups": len(dup_issues),
        "errors": sum(1 for i in issues if i["Severity"] == "Error"),
        "warnings": sum(1 for i in issues if i["Severity"] == "Warning"),
        "issues": issues,
        "nodes": node_rows,
        "raw_blocks": raw_blocks,  # <-- Added for per-URL inspection
    }
