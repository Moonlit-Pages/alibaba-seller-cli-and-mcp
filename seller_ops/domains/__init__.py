"""Declarative seller-ops domain registry."""

from . import ads, cert, deal, flow, listing, notify, report, sales, setup

DOMAINS = {
    "setup": setup.TOOLS,
    "flow": flow.TOOLS,
    "sales": sales.TOOLS,
    "deal": deal.TOOLS,
    "notify": notify.TOOLS,
    "ads": ads.TOOLS,
    "cert": cert.TOOLS,
    "report": report.TOOLS,
    "listing": listing.TOOLS,
}
