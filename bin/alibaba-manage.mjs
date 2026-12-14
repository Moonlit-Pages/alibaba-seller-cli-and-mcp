#!/usr/bin/env node
//alibaba-manage：广告之外的卖家中心操作（默认dry-run，仅转移到--yes）。 The工作在engine/manage_write.py中。
import { runManage } from "../lib/manage_write.mjs";

process.exitCode = runManage(process.argv.slice(2));
