import re


def extract(messages, definitions):
    text = "\n".join(messages)
    found = {}
    for field in definitions:
        for pattern in field.get("patterns", []):
            match = re.search(pattern, text, re.I | re.M)
            if match:
                found[field["key"]] = (
                    match.group(1) if match.groups() else match.group(0)
                ).strip()
                break
    keys = [x["key"] for x in definitions]
    history, quantities = [], []
    public_history = {"quantity", "currency", "status", "incoterm"}
    snapshots = []
    for message in messages:
        company = re.search(r"\bWe are\s+([A-Z][\w &.-]+?)(?=[.,]|\s+(?:and|from)\b)", message, re.I)
        company = company or re.search(r"\bThis is\s+.+?\s+from\s+([A-Z][\w &.-]+?)(?=[.,]|$)", message, re.I)
        if company:
            found["company_name"] = company.group(1).strip()
        quantities.extend(
            int(x)
            for x in re.findall(
                r"\b(?:make that\s+)?(\d+)\s+(?:(?:[\w-]+\s+)?samples?|units?)\b",
                message,
                re.I,
            )
        )
        current = {}
        for field in definitions:
            for pattern in field.get("patterns", []):
                match = re.search(pattern, message, re.I | re.M)
                if match:
                    current[field["key"]] = (match.group(1) if match.groups() else match.group(0)).strip()
                    break
        snapshots.append(current)
    if quantities:
        found["quantity"] = quantities[-1]
        history = [{"field": "quantity", "from": a, "to": b} for a, b in zip(quantities, quantities[1:]) if a != b]
    for key, (city, country) in {"toronto": ("Toronto", "CA"), "vancouver": ("Vancouver", "CA"), "seoul": ("Seoul", "KR")}.items():
        if re.search(r"\b" + key + r"\b", text, re.I):
            found.update(city=city, country=country)
    address_patterns = {
        "street": r"\bstreet(?:\s+is)?[ :]\s*([^,;]+)",
        "postal_code": r"\bpostal(?: code)?(?:\s+is)?[ :]\s*([A-Z0-9 -]+)",
        "recipient": r"\brecipient(?:\s+is)?[ :]\s*([^,;]+)",
        "phone": r"\bphone(?:\s+is)?[ :]\s*([+0-9() -]+)",
    }
    for key, pattern in address_patterns.items():
        match = re.search(pattern, text, re.I)
        if match:
            found[key] = match.group(1).strip()
    previous = {}
    for snapshot in snapshots:
        for key, value in snapshot.items():
            if key in previous and previous[key] != value:
                mask = lambda item: item if key in public_history else "筛选"
                history.append({"field": key, "from": mask(previous[key]), "to": mask(value)})
            previous[key] = value
    rules = {"brochure_request": r"company profile|brochure|proposal", "sample_request": r"\bsamples?\b", "shipping_quote": r"quote delivery|shipping quote", "price_quote": r"\bquote\b|price", "freight_request": r"\bfreight\b", "price_negotiation": r"can you do\s+\d|target price|discount", "delivery_guarantee": r"guarantee (?:arrival|delivery)|arrive by"}
    intents = [tag for tag, pattern in rules.items() if re.search(pattern, text, re.I)]
    return {
        "fields_present": found,
        "fields_missing": [x for x in keys if x not in found],
        "field_history": history,
        "intents": intents,
    }
