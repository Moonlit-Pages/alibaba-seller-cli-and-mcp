**English** | [简体中文](README.zh-CN.md)

# Alibaba Seller CLI + MCP

**56 Seller Center screens. One command line.**

A local-first toolkit for Alibaba.com sellers — a CLI for humans, MCP for AI agents.

**Open source · v0.4.0 · MIT** · 169 seller APIs · 9 work areas · dry-run by default

![Six things that slow sellers down — and how Alibaba Seller CLI + MCP solves them](docs/assets/alibaba-seller-cli-benefits-en.jpg)

## Six things that slow sellers down — all solved

- **Data buried across 56 Seller Center screens** → **One command, bulk exports.** Inquiries, ads, products and store metrics in JSON / CSV.
- **Listing forms, refilled by hand every time** → **Schema-driven draft listings.** Category checks, draft creation and read-back verification, with live publishing kept gated.
- **Too risky to hand your account to an AI** → **MCP guardrails, not blind clicks.** Dry-run by default, confirm gates and automatic backups.
- **Slow replies, leads slipping away** → **OneTalk, end to end.** Read → draft → confirm → send → mark-read.
- **Hero images stuck in a design queue** → **Deterministic local rendering.** Pillow renders main images and detail pages locally, with no image model.
- **Cloud data and credentials you can't control** → **Local-first by design.** Local SQLite, a loopback-only dashboard and environment-gated writes.

## What's inside

| Component | What it does |
|---|---|
| `alibaba-data` | Seller analytics: inquiries, ads, keywords, products, store traffic, orders, reviews, funds and logistics. Structured JSON / CSV output, including offline runs from saved dumps. |
| `alibaba-inquiry` | OneTalk operations: conversations, buyer context, replies, cards, files, product cards, templates and read state. |
| `alibaba-ops` | The nine-area Seller Ops CLI registry: setup, flow, sales, deal, notify, ads, cert, report and listing. |
| `alibaba-manage` | Non-advertising Seller Center management with previews, automatic backups and read-back checks. |
| `alibaba-ads` | Advertising inspection and management. Writes use preview, explicit confirmation, backup and read-back checks. |
| `alibaba-readonly-mcp` | A read-only stdio MCP server exposing three tools: `weekly`, `ads_report` and `inquiry_list`. |
| `accio/gateway-server/mcp_server.py` | The Seller Ops MCP server, sharing its typed tool registry with the `alibaba-ops` CLI. |
| `workspace/` and `skills/` | A local, loopback-only dashboard and agent skills for onboarding, weekly reports, ads and inquiries. |

## Quick start

**Requirements:** Node.js 22 or newer and Python 3.9 or newer. Alibaba.com Seller Center access is required for live commands.

```sh
git clone https://github.com/Moonlit-Pages/alibaba-seller-cli-and-mcp.git
cd alibaba-seller-cli-and-mcp
npm link
python3 -m pip install -r requirements.txt
alibaba-data --help
```

Account configuration lives outside the repository, by default at `~/.aliops-ops/seller-report/accounts.json`. See the account setup and login guide in the [command reference](docs/REFERENCE.md). For a Chrome or Edge profile that is already signed in:

```sh
alibaba-data login --account mystore --browser chrome
alibaba-data session status --account mystore
```

Then try a few read-only commands:

```sh
alibaba-data inquiries list --account mystore --days 7 --limit 5
alibaba-data analytics products --account mystore --weeks 4
alibaba-data ads quality --account mystore --days 30
alibaba-data keywords recommend --account mystore --days 30 --product "vitamin c"
alibaba-data bundle list
```

All examples use `mystore` as an account alias. On Windows, use `py -3` instead of `python3`.

## Use it with AI agents

- Run `alibaba-readonly-mcp` over stdio for the read-only `weekly`, `ads_report` and `inquiry_list` tools.
- Connect the full Seller Ops MCP server to your MCP client with Python and `accio/gateway-server/mcp_server.py`. The shared registry, setup instructions and tool examples are in [Seller Ops](docs/SELLER_OPS.md).
- Install one of the bundled [agent skills](skills/) — such as `alibaba-ad-analysis`, `seller-weekly-report` or `seller-inquiry` — to give an assistant a reviewed workflow.

## Guardrails, by design

- **Preview before write.** Mutating commands start with a plan. Seller Center writes require an explicit confirmation flag; OneTalk sends also require `ALIBABA_SELLER_ALLOW_SEND=owner-approved` together with `--send --confirm-token <token>`.
- **Back up and verify.** Seller Center mutations back up the current value first and read it back afterward.
- **Explicit confirmation for ad writes.** Advertising writes are enabled, including manual campaign creation. They default to a dry-run plan, require `--yes` to send, and — for campaign creation — also require `--start-billing`; backups and read-back checks still apply.
- **Missing data is not zero.** Missing metrics stay blank with a reason, and schema-driven listing creates drafts only — it does not publish live.
- **Keep secrets local.** Credentials and cookies stay outside the repository; dashboard access is loopback-only.

## Documentation

- [Command reference](docs/REFERENCE.md) — commands, options, data definitions and response caveats.
- [Seller Ops](docs/SELLER_OPS.md) — domain CLI, MCP tools and local listing workflows.
- [Coverage](docs/COVERAGE.md) — which Seller Center screens and APIs are covered, and the known gaps.
- [OneTalk API notes](docs/ONETALK-API.md) — how the OneTalk read and reply flows are implemented.
- [Agent skills](skills/) — installable workflows for AI assistants.
- [Test notes](test/README.md) and [third-party notices](THIRD_PARTY_NOTICES.md).

## Development

```sh
npm test
python3 -m unittest discover -s test -p 'test_*.py'
```

Both suites run offline against fixtures. Python tests use the standard library; runtime extras for rendering and Seller Ops are listed in `requirements.txt`.

## License

MIT © 2026 Moonlit Pages. See [LICENSE](LICENSE).
