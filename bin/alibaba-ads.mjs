#!/usr/bin/env node
//alibaba-ads：广告操纵（默认为dry-run，仅反映为--yes）。 The工作在engine/ads_write.py中。
import { runAds } from "../lib/ads_write.mjs";

process.exitCode = runAds(process.argv.slice(2));
