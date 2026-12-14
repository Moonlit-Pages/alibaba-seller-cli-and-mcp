import { existsSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";

export const FEATURE_HELP = {
  "auth status": "OAuth令牌状态、到期剩余时间以及是否可以刷新（仅显示令牌的前4个字符）",
  "auth refresh": "使用保存的刷新令牌更新 OAuth 令牌（无需浏览器登录）",
  "auth check-consent": "通过将所需范围与保存的同意范围进行比较，检查是否需要重新同意。",
  "logistics coverage": "按运输模板读取国家/地区和承运商覆盖范围",
  "logistics ems": "阅读 EMS 运输模板",
  "minisite pages": "读取迷你站点页面列表和发布状态",
};

const tokenPath = (account, configPath) => account.openApiTokenFile || path.join(path.dirname(configPath), `${account.name}-openapi-token.json`);
const safeToken = (value) => value ? `${String(value).slice(0, 4)}…` : "无";
const secondsLeft = (expiresAt, now) => expiresAt ? Math.floor((Date.parse(expiresAt) - now) / 1000) : null;

// 最小移植：存储代币/refresh-token授予合约，例如aliops core/alibaba-openapi.mjs。
export async function authCommand(action, { account, configPath, log, now = Date.now(), oauthRequest }) {
  const file = tokenPath(account, configPath);
  if (!existsSync(file)) throw new Error(`无 OAuth 代币存储： ${file}`);
  let token = JSON.parse(readFileSync(file, "utf8"));
  if (action === "refresh") {
    if (!token.refresh_token) throw new Error("无法刷新：未存储刷新令牌");
    const request = oauthRequest || (async (body) => {
      const response = await fetch(account.openApiTokenEndpoint || "https://oauth.alibaba.com/token", {
        method: "POST", headers: { "content-type": "application/x-www-form-urlencoded" }, body: new URLSearchParams(body),
      });
      if (!response.ok) throw new Error(`OAuth刷新失败：HTTP${response.status}`);
      return response.json();
    });
    const received = await request({ grant_type: "refresh_token", refresh_token: token.refresh_token,
      client_id: account.openApiClientId, client_secret: account.openApiClientSecret });
    const expiresAt = new Date(now + Number(received.expires_in || 0) * 1000).toISOString();
    token = { ...token, ...received, expires_at: expiresAt, refresh_token: received.refresh_token || token.refresh_token };
    writeFileSync(file, JSON.stringify(token, null, 2) + "\n", { mode: 0o600 });
  }
  const required = account.openApiScopes || [];
  const granted = new Set(String(token.scope || "").split(/[ ,]+/).filter(Boolean));
  const missing = required.filter((scope) => !granted.has(scope));
  const left = secondsLeft(token.expires_at, now);
  const result = { access_token: safeToken(token.access_token), expires_at: token.expires_at || null,
    seconds_remaining: left, expired: left != null ? left <= 0 : null, refresh_available: !!token.refresh_token,
    consent_required: missing.length > 0, missing_scopes: missing };
  log(JSON.stringify(result, null, 2));
  return result.consent_required && action === "check-consent" ? 3 : 0;
}

export function featureReadCommand(command, data, log) {
  const rows = Array.isArray(data) ? data : data.rows || [];
  const selected = command === "logistics ems"
    ? rows.filter((row) => (row.carriers || []).some((carrier) => /EMS/i.test(String(carrier)))) : rows;
  log(JSON.stringify(selected, null, 2));
  return 0;
}
