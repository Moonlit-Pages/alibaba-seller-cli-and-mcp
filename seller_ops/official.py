"""Official order API placeholder. No network calls are implemented."""

STATUS = "unverified"
API_REFERENCES = {
    "order_create": "47611",
    "order_permission": "53541",
    "rfq_quotation": "32101",
}


def dry_run_request():
    # TODO: verify official documentation before defining fields or implementing calls.
    return {"status": STATUS, "request": {}, "network": False}
