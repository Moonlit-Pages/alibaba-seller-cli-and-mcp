"""Validate read-only advertising responses without exposing server payloads."""
import math


def response_error(record):
    status = record.get("status")
    if record.get("error") or status is not None and (not isinstance(status, (int, float)) or not 200 <= status < 300):
        return "广告请求失败（HTTP/网络）；需要再次收集"
    payload = record.get("json")
    if not isinstance(payload, dict):
        return "无广告响应JSON；需要再次收集"
    if payload.get("ok") is False or payload.get("success") is False or payload.get("captureError"):
        return "广告 API 响应失败；需要再次收集"
    data = payload.get("data")
    query = data.get("queryResult") if isinstance(data, dict) else None
    if not isinstance(query, dict) or not isinstance(query.get("detailList"), list):
        return "无广告响应queryResult.detailList；无法确认第 0 行"
    total = query.get("totalRows")
    if isinstance(total, bool) or not isinstance(total, (int, float)) or not math.isfinite(total) or total < 0 or int(total) != total:
        return "广告响应 totalRows 无/错误；无法检查总行数"
    return ""
